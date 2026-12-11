"""API additions the web interface needs (SCRUM-27..30) and the sample-data levels (SCRUM-20)."""
import importlib.util
import io
import random
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fakes import FakeCollection, FakeHistory, FakeSearchES, hit, signed_in

from app import create_app
from app.config import Config
from app.services import search as search_mod
from app.services import uploads as uploads_mod

GENERATOR = Path(__file__).resolve().parents[2] / "scripts" / "gen_logs.py"
T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


# ---- GET /api/v1/files: date filter and sort --------------------------------------------------------------
@pytest.fixture
def files(monkeypatch):
    col = FakeCollection()
    monkeypatch.setattr(uploads_mod, "mongo", lambda: {"uploads": col})
    for i, (name, size, status) in enumerate([("b.csv", 30, "indexed"), ("c.txt", 10, "failed"), ("a.jsonl", 20, "indexed")]):
        col.docs.append({"file_id": f"{i:032x}", "original_name": name, "size_bytes": size, "status": status,
                         "rows_total": 100 - i, "created_at": T0 + timedelta(days=i)})
    return signed_in(create_app(type("Cfg", (Config,), {"TESTING": True})).test_client(), monkeypatch)


def names(client, query=""):
    response = client.get(f"/api/v1/files{query}")
    assert response.status_code == 200, response.get_json()
    return [item["original_name"] for item in response.get_json()["items"]]


def test_default_order_is_still_newest_first(files):
    assert names(files) == ["a.jsonl", "c.txt", "b.csv"]


@pytest.mark.parametrize("sort,expected", [
    ("created_at", ["b.csv", "c.txt", "a.jsonl"]), ("size_bytes", ["c.txt", "a.jsonl", "b.csv"]),
    ("-size_bytes", ["b.csv", "a.jsonl", "c.txt"]), ("original_name", ["a.jsonl", "b.csv", "c.txt"]),
    ("-rows_total", ["b.csv", "c.txt", "a.jsonl"]), ("status", ["c.txt", "a.jsonl", "b.csv"]),
])
def test_sorting(files, sort, expected):
    assert names(files, f"?sort={sort}") == expected


def test_date_filter_includes_the_whole_to_day_and_combines_with_status(files):
    assert names(files, "?from=2026-12-02&to=2026-12-02") == ["c.txt"]
    assert names(files, "?from=2026-12-02") == ["a.jsonl", "c.txt"]
    assert names(files, "?to=2026-12-01") == ["b.csv"]
    assert names(files, "?from=2026-12-01&status=indexed") == ["a.jsonl", "b.csv"]
    assert files.get("/api/v1/files?from=2026-12-02").get_json()["total"] == 2


@pytest.mark.parametrize("query,word", [("?sort=sha256", "'sort'"), ("?sort=--size_bytes", "'sort'"), ("?from=hier", "'from'"),
                                        ("?to=32/12", "'to'"), ("?from=2026-12-03&to=2026-12-01", "must not be after")])
def test_bad_filters_are_400(files, query, word):
    response = files.get(f"/api/v1/files{query}")
    assert response.status_code == 400 and word in response.get_json()["detail"]


# ---- GET /api/v1/logs?record= -----------------------------------------------------------------------------
@pytest.fixture
def logs(monkeypatch):
    es, history = FakeSearchES(), FakeHistory()
    es.hits = [hit(1)]
    monkeypatch.setattr(search_mod, "es", lambda: es)
    monkeypatch.setattr(search_mod, "mongo", lambda: {"search_history": history})
    client = create_app(type("Cfg", (Config,), {"TESTING": True, "HISTORY_ASYNC": False})).test_client()
    return signed_in(client, monkeypatch), history


def test_record_false_leaves_no_trace_in_the_history(logs):
    client, history = logs
    assert client.get("/api/v1/logs?record=false").status_code == 200
    assert client.get("/api/v1/logs?record=FALSE&q=x").status_code == 200
    assert history.docs == []
    client.get("/api/v1/logs?record=true")
    client.get("/api/v1/logs")
    assert len(history.docs) == 2


def test_record_must_be_a_boolean(logs):
    response = logs[0].get("/api/v1/logs?record=oui")
    assert response.status_code == 400 and "'record'" in response.get_json()["detail"]


# ---- sample data levels -----------------------------------------------------------------------------------
@pytest.mark.skipif(not GENERATOR.is_file(), reason="repository root not mounted")
def test_generator_produces_every_level_deterministically():
    spec = importlib.util.spec_from_file_location("gen_logs", GENERATOR)
    gen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gen)

    def build():
        random.seed(42)
        return gen.build(2000, T0)

    events = build()
    levels = {level: sum(e["level"] == level for e in events) for level in ("INFO", "WARN", "ERROR", "CRITICAL")}
    assert all(levels.values()), levels
    assert levels["CRITICAL"] == 1 and levels["INFO"] > levels["ERROR"]
    assert all("SQL" in e["msg"] for e in events if e["level"] == "CRITICAL")
    assert sum(e["msg"] == "Account locked after repeated failures" for e in events) == 3
    assert events == build()
    buffer = io.StringIO()
    buffer.write("".join(gen.txt_line(e) + "\n" for e in events))
    from app.services.validation import validate_stream

    result = validate_stream(io.BytesIO(buffer.getvalue().encode()), "txt")
    assert result.rows_invalid == 0


# ---- sign-in support in the browser code (SCRUM-32) ------------------------------------------------------------------
def test_every_script_that_writes_sends_the_csrf_token():
    js = Path(__file__).resolve().parents[1] / "app" / "static" / "js"
    common, upload = (js / "common.js").read_text(), (js / "upload.js").read_text()
    assert 'headers.set("X-CSRF-Token"' in common and "csrf-token" in common  # every SO.api write
    assert 'setRequestHeader("X-CSRF-Token"' in upload                       # the upload uses XMLHttpRequest, not SO.api
    assert "/login?next=" in common                                         # a 401 returns to the sign-in page
    assert "toggle?.addEventListener" in common                             # the sign-in page has no menu button
    writers = sorted(f.name for f in js.glob("*.js") if f.name != "common.js" and ('method: "POST"' in f.read_text() or "XMLHttpRequest" in f.read_text()))
    assert writers == ["alerts.js", "incident_actions.js", "reports.js", "upload.js"], "a new script writes: check it sends the CSRF token"
    for name in writers:
        source = (js / name).read_text()
        if "fetch(" in source.replace("SO.api(", "").replace("api(", "") or "XMLHttpRequest" in source:  # bypasses SO.api
            assert "X-CSRF-Token" in source, f"{name} writes without SO.api and without the token"
        else:
            assert "api(" in source, f"{name} must write through SO.api, which adds the token"
