import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from email.utils import parsedate_to_datetime
from pathlib import Path
from threading import Event, Thread
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser
from uuid import uuid4

import httpx

from .connectors import process, query
from .storage import claim, complete, finish, guard, save_raw, sql, status

USER_AGENT = "GISParser/0.1"


class TemporaryError(Exception):
    def __init__(self, message, delay=0):
        super().__init__(message)
        self.delay = delay


def retry_after(value):
    if not value:
        return 0
    try:
        return int(value)
    except ValueError:
        try:
            return max(0, parsedate_to_datetime(value).timestamp() - time.time())
        except (ValueError, TypeError, OverflowError):
            return 0


@contextmanager
def permit(db, host, deadline):
    token = str(uuid4())
    while True:
        with db.begin() as c:
            # Одна строка сериализует выдачу разрешений между процессами.
            sql(c, "UPDATE host_limits SET ready=0 WHERE host='*'")
            now = time.time()
            if now >= deadline:
                raise TimeoutError("Срок задания истёк")
            sql(c, "DELETE FROM request_permits WHERE expires<=:now", now=now)
            total, local = sql(
                c,
                "SELECT count(*),count(CASE WHEN host=:h THEN 1 END) FROM request_permits",
                h=host,
            ).one()
            ready = (
                sql(c, "SELECT ready FROM host_limits WHERE host=:h", h=host).scalar()
                or 0
            )
            if total < 16 and local < 2 and ready <= now:
                sql(
                    c,
                    "INSERT INTO request_permits VALUES (:id,:h,:end)",
                    id=token,
                    h=host,
                    end=now + 65,
                )
                sql(
                    c,
                    """INSERT INTO host_limits VALUES (:h,:t) ON CONFLICT(host)
                    DO UPDATE SET ready=excluded.ready""",
                    h=host,
                    t=now + 0.5,
                )
                break
        time.sleep(0.1)
    try:
        yield
    finally:
        with db.begin() as c:
            sql(c, "DELETE FROM request_permits WHERE id=:id", id=token)


def request(db, url, deadline, form=None, robots=False):
    host = urlsplit(url).hostname
    with permit(db, host, deadline):
        started = time.time()
        with httpx.stream(
            "POST" if form else "GET",
            url,
            data=form,
            headers={"User-Agent": USER_AGENT},
            timeout=30,
            follow_redirects=False,
        ) as response:
            code = response.status_code
            if robots and code == 404:
                return b""
            if code == 429 or 500 <= code < 600:
                delay = retry_after(response.headers.get("Retry-After"))
                with db.begin() as c:
                    sql(
                        c,
                        "UPDATE host_limits SET ready=:t WHERE host=:h AND ready<:t",
                        t=time.time() + max(5, delay),
                        h=host,
                    )
                raise TemporaryError(f"HTTP {code}", delay)
            response.raise_for_status()
            content = bytearray()
            for chunk in response.iter_bytes():
                if time.time() > min(deadline, started + 30):
                    raise TemporaryError("HTTP timeout")
                content.extend(chunk)
                if len(content) > 32 * 1024 * 1024:
                    raise ValueError("Ответ больше 32 МиБ")
            return bytes(content)


def fetch(db, spec, url, deadline):
    if not url.startswith(("http://", "https://")):
        return Path(url).read_bytes()
    if spec["source"] == "culture":
        if not spec.get("allow_html"):
            raise ValueError("Требуется подтверждение условий доступа --allow-html")
        parsed = urlsplit(url)
        rules = request(
            db, f"{parsed.scheme}://{parsed.netloc}/robots.txt", deadline, robots=True
        )
        parser = RobotFileParser()
        parser.parse(rules.decode("utf-8-sig").splitlines())
        if (
            not parser.can_fetch(USER_AGENT, url)
            or parser.crawl_delay(USER_AGENT)
            or parser.request_rate(USER_AGENT)
        ):
            raise ValueError("Ограничения robots.txt")
    form = {"data": query(spec["bbox"])} if spec["source"] == "overpass" else None
    return request(db, url, deadline, form)


def heartbeat(db, job, v, stop):
    while not stop.wait(10):
        with db.begin() as c:
            if not guard(c, job, v):
                return


def execute(db, job, v, agent, queues):
    spec = claim(db, job, v, agent, queues)
    if not spec:
        return
    stop = Event()
    thread = Thread(target=heartbeat, args=(db, job, v, stop), daemon=True)
    thread.start()
    try:
        deadline = status(db, job)["deadline"]
        source = spec["source"]

        def load(url):
            data = fetch(db, spec, url, deadline)
            payload = save_raw(db, job, v, source, url, data)
            return payload, list(process(spec, url, data))

        with ThreadPoolExecutor(
            max_workers=min(4, int(os.getenv("THREADS_PER_AGENT", "4")))
        ) as pool:
            batches = list(pool.map(load, spec["inputs"]))
        complete(db, job, v, source, batches)
    except Exception as exc:
        logging.getLogger(__name__).exception("Ошибка задания %s", job)
        delay = None
        if isinstance(exc, (TemporaryError, httpx.TransportError)):
            delay = getattr(exc, "delay", 0)
        with db.begin() as c:
            if guard(c, job, v):
                finish(c, job, v, f"{type(exc).__name__}: {exc}", delay)
    finally:
        stop.set()
        thread.join()
