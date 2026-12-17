import json
import os
import time
from uuid import uuid4

from dotenv import load_dotenv
from sqlalchemy import create_engine, text

from .connectors import SOURCES, digest

load_dotenv()


def sql(conn, statement, **args):
    return conn.execute(text(statement), args)


def database(url=None):
    return create_engine(
        url or os.getenv("DATABASE_URL", "sqlite:///gisparser.db"), pool_pre_ping=True
    )


def initialize(db):
    geo = ""
    if db.dialect.name == "postgresql":
        geo = ", geometry geometry(Point,4326) GENERATED ALWAYS AS (ST_SetSRID(ST_MakePoint(lon,lat),4326)) STORED"
    schema = f"""
    CREATE TABLE IF NOT EXISTS ingestion_jobs(
      id text PRIMARY KEY, spec text NOT NULL, queue text NOT NULL, status text NOT NULL,
      version integer NOT NULL, deadline double precision, ready double precision,
      lease double precision, agent text, error text, stats text);
    CREATE TABLE IF NOT EXISTS outbox(
      job text REFERENCES ingestion_jobs, version integer, published integer DEFAULT 0,
      PRIMARY KEY(job,version));
    CREATE TABLE IF NOT EXISTS job_attempts(
      job text REFERENCES ingestion_jobs, version integer, agent text,
      started double precision, finished double precision, error text, PRIMARY KEY(job,version));
    CREATE TABLE IF NOT EXISTS raw_payloads(
      id text PRIMARY KEY, job text REFERENCES ingestion_jobs, version integer, source_id text,
      url text, retrieved_at double precision, content_hash text, content bytea);
    CREATE TABLE IF NOT EXISTS quarantine(
      payload_id text REFERENCES raw_payloads, original text, reason text);
    CREATE TABLE IF NOT EXISTS tourism_objects(
      source_id text, external_id text, territory_code text, name text, category text,
      lat double precision, lon double precision, attributes text, payload_id text REFERENCES raw_payloads
      {geo}, PRIMARY KEY(source_id,external_id));
    CREATE TABLE IF NOT EXISTS observations(
      source_id text, territory_code text, indicator_code text, period text, dimensions text,
      value text, unit text, payload_id text REFERENCES raw_payloads,
      PRIMARY KEY(source_id,territory_code,indicator_code,period,dimensions));
    CREATE TABLE IF NOT EXISTS text_documents(
      source_id text, source_url text, content_hash text, title text, text text,
      territory_code text, payload_id text REFERENCES raw_payloads,
      PRIMARY KEY(source_id,source_url,content_hash));
    CREATE TABLE IF NOT EXISTS request_permits(id text PRIMARY KEY,host text,expires double precision);
    CREATE TABLE IF NOT EXISTS host_limits(host text PRIMARY KEY,ready double precision);
    INSERT INTO host_limits VALUES ('*',0) ON CONFLICT DO NOTHING
    """
    with db.begin() as c:
        if geo:
            sql(c, "CREATE EXTENSION IF NOT EXISTS postgis")
        for statement in schema.split(";"):
            sql(c, statement)


def enqueue(db, spec):
    job = str(uuid4())
    queue = SOURCES[spec["source"]].queue
    with db.begin() as c:
        sql(
            c,
            """INSERT INTO ingestion_jobs(id,spec,queue,status,version,deadline,ready)
            VALUES (:job,:spec,:queue,'QUEUED',1,:deadline,0)""",
            job=job,
            spec=json.dumps(spec),
            queue=queue,
            deadline=time.time() + 900,
        )
        sql(c, "INSERT INTO outbox(job,version) VALUES (:job,1)", job=job)
    return job


def status(db, job):
    with db.connect() as c:
        return (
            sql(c, "SELECT * FROM ingestion_jobs WHERE id=:job", job=job)
            .mappings()
            .one()
        )


def claim(db, job, version, agent, queues):
    with db.begin() as c:
        now = time.time()
        row = sql(
            c,
            """UPDATE ingestion_jobs SET status='RUNNING',agent=:agent,lease=:lease
          WHERE id=:job AND version=:v AND status='QUEUED' AND deadline>:now
          RETURNING queue,spec""",
            job=job,
            v=version,
            agent=agent,
            lease=now + 30,
            now=now,
        ).first()
        if not row:
            return None
        spec = json.loads(row.spec)
        if row.queue not in queues or SOURCES[spec["source"]].queue != row.queue:
            c.rollback()
            return None
        sql(
            c,
            "INSERT INTO job_attempts(job,version,agent,started) VALUES (:job,:v,:agent,:now)",
            job=job,
            v=version,
            agent=agent,
            now=now,
        )
        return spec


def guard(c, job, v):
    now = time.time()
    return (
        sql(
            c,
            """UPDATE ingestion_jobs SET lease=:until WHERE id=:job AND version=:v
        AND status='RUNNING' AND lease>:now AND deadline>:now""",
            job=job,
            v=v,
            until=now + 30,
            now=now,
        ).rowcount
        == 1
    )


def finish(c, job, v, error=None, delay=None, stats=None):
    now = time.time()
    state = "COMPLETED" if error is None else "FAILED"
    ready = now
    if delay is not None and v < 4:
        ready += max(5 * 2 ** (v - 1), delay)
        if (
            ready
            < sql(
                c, "SELECT deadline FROM ingestion_jobs WHERE id=:j", j=job
            ).scalar_one()
        ):
            state = "RETRY_WAIT"
    sql(
        c,
        """UPDATE ingestion_jobs SET status=:state,ready=:ready,lease=NULL,error=:err,stats=:stats
             WHERE id=:job AND version=:v""",
        job=job,
        v=v,
        state=state,
        ready=ready,
        err=error,
        stats=json.dumps(stats) if stats else None,
    )
    sql(
        c,
        "UPDATE job_attempts SET finished=:now,error=:err WHERE job=:job AND version=:v",
        job=job,
        v=v,
        now=now,
        err=error,
    )


def recover(db):
    with db.begin() as c:
        now = time.time()
        expired = sql(
            c,
            """UPDATE ingestion_jobs SET lease=NULL
            WHERE (status='RUNNING' AND lease<=:now)
            OR (status IN ('RUNNING','QUEUED','RETRY_WAIT') AND deadline<=:now)
            RETURNING id,version,deadline""",
            now=now,
        ).all()
        for job, v, deadline in expired:
            finish(c, job, v, "deadline" if deadline <= now else "lease expired", 0)
        ready = sql(
            c,
            """UPDATE ingestion_jobs SET status='QUEUED',version=version+1,agent=NULL
            WHERE status='RETRY_WAIT' AND ready<=:now RETURNING id,version""",
            now=now,
        ).all()
        for job, v in ready:
            sql(c, "INSERT INTO outbox(job,version) VALUES (:j,:v)", j=job, v=v)


def dispatch(db, publish):
    with db.connect() as c:
        events = sql(
            c,
            """SELECT job,o.version,queue FROM outbox o JOIN ingestion_jobs j
            ON j.id=o.job AND j.version=o.version WHERE published=0 AND status='QUEUED'""",
        ).all()
    for job, v, queue in events:
        publish(job, v, queue)
        with db.begin() as c:
            sql(
                c,
                "UPDATE outbox SET published=1 WHERE job=:j AND version=:v",
                j=job,
                v=v,
            )


def save_raw(db, job, v, source, url, data):
    payload = str(uuid4())
    with db.begin() as c:
        if not guard(c, job, v):
            raise RuntimeError("Аренда утрачена")
        sql(
            c,
            "INSERT INTO raw_payloads VALUES (:id,:j,:v,:src,:url,:ts,:hash,:data)",
            id=payload,
            j=job,
            v=v,
            src=source,
            url=url,
            ts=time.time(),
            hash=digest(data),
            data=data,
        )
    return payload


def complete(db, job, v, source, batches):
    connector = SOURCES[source]
    table, keys = connector.table, connector.keys
    keys = ("source_id",) + keys
    seen = set()
    rejected = duplicates = 0
    with db.begin() as c:
        if not guard(c, job, v):
            return False
        for payload, rows in batches:
            for record, error in rows:
                if error:
                    sql(
                        c,
                        "INSERT INTO quarantine VALUES (:p,:raw,:reason)",
                        p=payload,
                        raw=error[0],
                        reason=error[1],
                    )
                    rejected += 1
                    continue
                record = dict(record, source_id=source, payload_id=payload)
                identity = tuple(record[k] for k in keys)
                if identity in seen:
                    duplicates += 1
                    continue
                seen.add(identity)
                # Имена полей формируют только зарегистрированные нормализаторы.
                columns = ",".join(record)
                params = ",".join(":" + k for k in record)
                updates = ",".join(f"{k}=excluded.{k}" for k in record if k not in keys)
                sql(
                    c,
                    f"""INSERT INTO {table} ({columns}) VALUES ({params})
                    ON CONFLICT ({",".join(keys)}) DO UPDATE SET {updates}""",
                    **record,
                )
        if not guard(c, job, v):
            c.rollback()
            return False
        finish(
            c,
            job,
            v,
            stats={"saved": len(seen), "duplicates": duplicates, "rejected": rejected},
        )
        return True
