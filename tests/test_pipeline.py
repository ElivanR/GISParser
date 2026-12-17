import json
import multiprocessing
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from openpyxl import Workbook

from tourism_pipeline import storage as store
from tourism_pipeline.connectors import process
from tourism_pipeline.worker import execute, fetch, retry_after

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
GEO = {
    "source": "overpass",
    "territory": "demo",
    "bbox": [53, 34, 54, 35],
    "inputs": [str(EXAMPLES / "objects.json")],
}


@pytest.fixture
def db(tmp_path):
    engine = store.database(f"sqlite:///{tmp_path / 'test.db'}")
    store.initialize(engine)
    yield engine
    engine.dispose()


@pytest.mark.parametrize(
    ("source", "filename", "table", "saved", "rejected", "duplicates"),
    [
        ("overpass", "objects.json", "tourism_objects", 2, 1, 1),
        ("rosstat", "stat.csv", "observations", 2, 1, 0),
        ("culture", "article.html", "text_documents", 1, 0, 0),
    ],
)
def test_repeat(db, source, filename, table, saved, rejected, duplicates):
    for _ in range(2):
        job = store.enqueue(
            db, {**GEO, "source": source, "inputs": [str(EXAMPLES / filename)]}
        )
        execute(db, job, 1, "agent", ["geo", "html", "file"])
        row = store.status(db, job)
        assert row["status"] == "COMPLETED", row["error"]
        assert json.loads(row["stats"]) == {
            "saved": saved,
            "rejected": rejected,
            "duplicates": duplicates,
        }
    with db.connect() as c:
        assert store.sql(c, f"SELECT count(*) FROM {table}").scalar() == saved
        assert store.sql(c, "SELECT count(*) FROM quarantine").scalar() == 2 * rejected
        assert store.sql(c, "SELECT count(*) FROM raw_payloads").scalar() == 2


def hold_lease(url, job, ready):
    engine = store.database(url)
    assert store.claim(engine, job, 1, "first", ["geo"])
    ready.set()
    time.sleep(60)


def test_recovery(db):
    job = store.enqueue(db, GEO)

    def unavailable(*_):
        raise ConnectionError

    with pytest.raises(ConnectionError):
        store.dispatch(db, unavailable)
    messages = []
    store.dispatch(db, lambda *args: messages.append(args))
    assert messages == [(job, 1, "geo")]
    assert not store.claim(db, job, 1, "html", ["html"])
    ctx = multiprocessing.get_context("spawn")
    ready = ctx.Event()
    agent = ctx.Process(target=hold_lease, args=(str(db.url), job, ready))
    agent.start()
    try:
        assert ready.wait(15)
        assert not store.claim(db, job, 1, "second", ["geo"])
    finally:
        agent.terminate()
        agent.join(10)
    # Ускоряем истечение аренды и паузу до следующей попытки.
    with db.begin() as c:
        store.sql(c, "UPDATE ingestion_jobs SET lease=0")
    store.recover(db)
    assert store.status(db, job)["status"] == "RETRY_WAIT"
    with db.begin() as c:
        store.sql(c, "UPDATE ingestion_jobs SET ready=0")
    store.recover(db)
    assert not store.claim(db, job, 1, "late", ["geo"])
    assert not store.complete(db, job, 1, "overpass", [])
    execute(db, job, 2, "second", ["geo"])
    assert store.status(db, job)["status"] == "COMPLETED"


def test_invalid_response(db, tmp_path):
    path = tmp_path / "error.json"
    path.write_text('{"remark":"timeout","elements":[]}')
    job = store.enqueue(db, {**GEO, "inputs": [str(path)]})
    execute(db, job, 1, "geo", ["geo"])
    assert store.status(db, job)["status"] == "FAILED"
    with db.connect() as c:
        assert (
            store.sql(c, "SELECT content FROM raw_payloads").scalar()
            == path.read_bytes()
        )


def test_table(tmp_path):
    path = tmp_path / "test.xlsx"
    book = Workbook()
    book.active.append(["indicator_code", "territory_code", "period", "unit", "value"])
    book.active.append(["visitors", "demo", 2025, "чел.", "1 234,5"])
    book.save(path)
    [(record, error)] = process(
        {"source": "rosstat", "territory": "demo"}, "", path.read_bytes()
    )
    assert error is None
    assert (record["unit"], record["value"]) == ("people", "1234.5")


def test_http(db, monkeypatch):
    monkeypatch.setenv("THREADS_PER_AGENT", "4")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    lock = threading.Lock()
    active = peak = 0

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            nonlocal active, peak
            assert b"tourism" in self.rfile.read(int(self.headers["Content-Length"]))
            with lock:
                active += 1
                peak = max(active, peak)
            time.sleep(1.3)
            with lock:
                active -= 1
            self.send_response(200)
            self.end_headers()
            self.wfile.write((EXAMPLES / "objects.json").read_bytes())

        def do_GET(self):
            if self.path == "/robots.txt":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"User-agent: *\nDisallow: /hidden")
            else:
                self.send_response(429)
                self.send_header("Retry-After", "35")
                self.end_headers()

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}"
            job = store.enqueue(db, {**GEO, "inputs": [url] * 3})
            execute(db, job, 1, "agent", ["geo"])
            assert store.status(db, job)["status"] == "COMPLETED"
            assert peak == 2
            with pytest.raises(ValueError, match="robots"):
                fetch(
                    db,
                    {"source": "culture", "allow_html": True},
                    url + "/hidden",
                    time.time() + 10,
                )
            job = store.enqueue(db, {"source": "rosstat", "inputs": [url]})
            before = time.time()
            execute(db, job, 1, "file", ["file"])
            row = store.status(db, job)
            assert row["status"] == "RETRY_WAIT"
            assert row["ready"] >= before + 35
            assert retry_after("invalid") == 0
        finally:
            server.shutdown()
            thread.join()


def test_retry_limit(db):
    job = store.enqueue(db, GEO)
    for version in range(1, 5):
        assert store.claim(db, job, version, "geo", ["geo"])
        with db.begin() as c:
            store.finish(c, job, version, "timeout", 0)
            store.sql(c, "UPDATE ingestion_jobs SET ready=0")
        store.recover(db)
    row = store.status(db, job)
    assert row["status"] == "FAILED"
    assert row["error"] == "timeout"
    assert row["version"] == 4


def test_deadline(db):
    job = store.enqueue(db, GEO)
    with db.begin() as c:
        store.sql(c, "UPDATE ingestion_jobs SET deadline=0")
    store.recover(db)
    assert store.status(db, job)["status"] == "FAILED"
    assert not store.claim(db, job, 1, "late", ["geo"])


def test_osm_map():
    nodes = [
        {"type": "node", "id": 1, "lat": 53.1, "lon": 34.1},
        {
            "type": "node",
            "id": 2,
            "lat": 53.5,
            "lon": 34.7,
            "tags": {"tourism": "museum"},
        },
    ]
    ways = [
        {"type": "way", "id": 3, "nodes": [1, 2, 1], "tags": {"tourism": "hotel"}},
        {"type": "way", "id": 4, "nodes": [1, 9], "tags": {"tourism": "hotel"}},
    ]
    body = json.dumps({"bounds": {}, "elements": ways + nodes}).encode()
    records = list(process({**GEO, "source": "osm_map"}, "map.json", body))
    assert len(records) == 3
    assert (records[0][0]["lat"], records[0][0]["lon"]) == (53.3, 34.4)
    assert records[1][1] is not None
    assert records[2][0]["external_id"] == "node/2"
