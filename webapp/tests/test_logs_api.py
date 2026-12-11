import csv
import io
import re
import time
from datetime import UTC, datetime, timedelta

import pytest
from fakes import FakeHistory, FakeSearchES, hit, signed_in

from app import create_app
from app.config import Config
from app.services import search as search_mod


@pytest.fixture
def world(monkeypatch):
    class Cfg(Config):
        TESTING = True
        HISTORY_ASYNC = False

    fes, hist = FakeSearchES(), FakeHistory()
    monkeypatch.setattr(search_mod, "es", lambda: fes)
    monkeypatch.setattr(search_mod, "mongo", lambda: {"search_history": hist})
    app = create_app(Cfg)
    return signed_in(app.test_client(), monkeypatch), fes, hist, app


def rows(body: bytes) -> list[list[str]]:
    return list(csv.reader(io.StringIO(body.decode())))


# ---- GET /api/v1/logs -------------------------------------------------------------------------------------
def test_search_shape_and_defaults(world):
    client, fes, _, _ = world
    fes.hits = [hit(1), hit(2)]
    fes.total = 882
    r = client.get("/api/v1/logs")
    assert r.status_code == 200
    body = r.get_json()
    assert (body["total"], body["page"], body["page_size"], body["took_ms"]) == (882, 1, 50, 7)
    assert [i["id"] for i in body["items"]] == ["log0000000001", "log0000000002"]
    assert body["items"][0]["service"]["name"] == "ssh" and "_source" not in body["items"][0]
    assert body["window"]["defaulted"] is True and body["window"]["to"].endswith("Z")
    start = datetime.fromisoformat(body["window"]["from"])
    end = datetime.fromisoformat(body["window"]["to"])
    assert end - start == timedelta(days=30)
    (call,) = fes.calls
    assert (call["index"], call["size"], call["from_"], call["track_total_hits"]) == ("security-logs-*", 50, 0, True)


def test_explicit_window_is_not_marked_defaulted(world):
    client, _, _, _ = world
    body = client.get("/api/v1/logs?from=2026-11-20&to=2026-11-21").get_json()
    assert body["window"] == {"from": "2026-11-20T00:00:00.000Z", "to": "2026-11-21T23:59:59.999Z", "defaulted": False}


def test_page_three_uses_the_right_offset(world):
    client, fes, _, _ = world
    fes.hits = [hit(i) for i in range(120)]
    body = client.get("/api/v1/logs?page=3&sort=level").get_json()
    assert fes.calls[0]["from_"] == 100 and body["page"] == 3 and len(body["items"]) == 20


@pytest.mark.parametrize("qs,param", [("level=FOO", "level"), ("from=nope", "from"), ("from=2026-08-01&to=2026-12-01", "90 days"),
                                      ("page=201", "page"), ("sort=message", "sort"), ("ip=1.2.3", "ip"),
                                      ("outcome=maybe", "outcome")])
def test_bad_parameters_are_400_json_and_never_reach_es(world, qs, param):
    client, fes, _, _ = world
    r = client.get(f"/api/v1/logs?{qs}")
    assert r.status_code == 400 and r.get_json()["error"] == "Bad Request" and param in r.get_json()["detail"]
    assert fes.calls == []


def test_unknown_parameters_are_ignored(world):
    client, fes, _, _ = world
    assert client.get("/api/v1/logs?index=other&_source=*&query=x").status_code == 200
    assert fes.calls[0]["index"] == "security-logs-*"


def test_es_down_is_503(world):
    client, fes, _, _ = world
    fes.down = True
    r = client.get("/api/v1/logs")
    assert r.status_code == 503 and r.get_json() == {"error": "Service Unavailable", "detail": "Elasticsearch is unavailable"}


# ---- search history ---------------------------------------------------------------------------------------
def test_page_one_is_saved_with_filters_hits_and_took(world):
    client, fes, hist, _ = world
    fes.hits = [hit(1)]
    client.get("/api/v1/logs?q=failed&level=error&ip=203.0.113.7&from=2026-11-20&to=2026-11-21")
    (doc,) = hist.docs
    assert doc["user_id"] == str(client.user["_id"]) and "user" not in doc and doc["query"] == "failed" and (doc["hits"], doc["took_ms"], doc["page"]) == (1, 7, 1)
    assert doc["filters"] == {"level": ["ERROR"], "service": [], "ip": "203.0.113.7", "user": None, "outcome": None,
                              "file_id": None, "from": "2026-11-20T00:00:00.000Z", "to": "2026-11-21T23:59:59.999Z"}
    assert doc["sort"] == "-timestamp" and isinstance(doc["created_at"], datetime)


def test_other_pages_and_export_and_failed_searches_are_not_saved(world):
    client, fes, hist, _ = world
    fes.hits = [hit(i) for i in range(120)]
    client.get("/api/v1/logs?page=2")
    client.get("/api/v1/logs/export")
    client.get("/api/v1/logs?level=FOO")
    fes.down = True
    client.get("/api/v1/logs")
    assert hist.docs == []


def test_mongo_down_never_breaks_the_search(world):
    client, fes, hist, _ = world
    fes.hits = [hit(1)]
    hist.down = True
    assert client.get("/api/v1/logs").status_code == 200


def test_history_is_saved_in_the_background_when_enabled(monkeypatch):
    fes, hist = FakeSearchES(), FakeHistory()
    monkeypatch.setattr(search_mod, "es", lambda: fes)
    monkeypatch.setattr(search_mod, "mongo", lambda: {"search_history": hist})
    client = signed_in(create_app(type("Cfg", (Config,), {"TESTING": True, "HISTORY_ASYNC": True})).test_client(), monkeypatch)
    assert client.get("/api/v1/logs").status_code == 200
    for _ in range(50):
        if hist.docs:
            break
        time.sleep(0.02)
    assert len(hist.docs) == 1


def test_history_list_newest_first_with_limit(world):
    client, _, hist, _ = world
    base = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    mine = str(client.user["_id"])
    hist.docs = [{"user_id": mine, "query": f"q{i}", "created_at": base + timedelta(minutes=i)} for i in range(5)]
    body = client.get("/api/v1/search-history?limit=2").get_json()
    assert [i["query"] for i in body["items"]] == ["q4", "q3"]
    assert body["items"][0]["created_at"] == "2026-12-01T10:04:00.000Z"
    assert "_id" not in body["items"][0] and "user_id" not in body["items"][0]


@pytest.mark.parametrize("qs", ["limit=0", "limit=101", "limit=abc"])
def test_history_bad_limit(world, qs):
    assert world[0].get(f"/api/v1/search-history?{qs}").status_code == 400


def test_history_mongo_down_is_503(world):
    client, _, hist, _ = world
    hist.down = True
    assert client.get("/api/v1/search-history").status_code == 503


# ---- GET /api/v1/logs/<id> --------------------------------------------------------------------------------
def test_detail_found_and_unknown(world):
    client, fes, _, _ = world
    fes.hits = [hit(1)]
    body = client.get("/api/v1/logs/log0000000001").get_json()
    assert body["id"] == "log0000000001" and body["message"] == "message 1"
    assert fes.calls[0]["query"] == {"ids": {"values": ["log0000000001"]}}
    r = client.get("/api/v1/logs/doesnotexist1")
    assert r.status_code == 404 and r.get_json()["error"] == "Not Found"


@pytest.mark.parametrize("bad", ["short", "has space here!", "x" * 65, "a%2Fb%2Fc%2Fd%2Fe%2Ff"])
def test_detail_malformed_id_is_404_without_touching_es(world, bad):
    client, fes, _, _ = world
    assert client.get(f"/api/v1/logs/{bad}").status_code == 404
    assert fes.calls == []


def test_detail_es_down_is_503(world):
    client, fes, _, _ = world
    fes.down = True
    assert client.get("/api/v1/logs/log0000000001").status_code == 503


# ---- GET /api/v1/logs/export ------------------------------------------------------------------------------
def test_export_csv_header_rows_and_filters(world):
    client, fes, _, _ = world
    fes.hits = [hit(1), hit(2, source={"ip": "203.0.113.7", "geo": {"country_iso_code": "FR"}})]
    r = client.get("/api/v1/logs/export?ip=203.0.113.7&level=info&sort=timestamp")
    assert r.status_code == 200 and r.mimetype == "text/csv" and "charset=utf-8" in r.headers["Content-Type"]
    assert re.fullmatch(r'attachment; filename="logs-\d{8}-\d{6}\.csv"', r.headers["Content-Disposition"])
    assert r.headers["X-Total-Hits"] == "2" and "X-Export-Truncated" not in r.headers
    table = rows(r.data)
    assert table[0] == ["timestamp", "level", "service", "host", "user", "source_ip", "country", "event_action",
                        "event_outcome", "url_path", "message", "file_id", "event_id"]
    assert len(table) == 3 and table[1][10] == "message 1" and table[2][5:7] == ["203.0.113.7", "FR"]
    filters = fes.calls[0]["query"]["bool"]["filter"]
    assert {"term": {"source.ip": "203.0.113.7"}} in filters and {"terms": {"log.level": ["INFO"]}} in filters
    assert fes.calls[0]["sort"][0] == {"@timestamp": {"order": "asc"}} and fes.timeouts == [30]


def test_export_is_capped_and_says_so(world):
    client, fes, _, app = world
    app.config["LOGS_EXPORT_MAX_ROWS"] = 3
    fes.hits = [hit(i) for i in range(5)]
    r = client.get("/api/v1/logs/export")
    assert fes.calls[0]["size"] == 3 and fes.calls[0]["from_"] == 0
    assert len(rows(r.data)) == 1 + 3
    assert r.headers["X-Total-Hits"] == "5" and r.headers["X-Export-Truncated"] == "true"


def test_export_cap_can_never_exceed_the_es_result_window(world):
    client, fes, _, app = world
    app.config["LOGS_EXPORT_MAX_ROWS"] = 5_000_000
    client.get("/api/v1/logs/export")
    assert fes.calls[0]["size"] == 10_000


def test_export_neutralises_spreadsheet_formulas(world):
    client, fes, _, _ = world
    fes.hits = [hit(1, user={"name": "+1+1"}, service={"name": "@SUM(A1)"}, url={"path": "-2+3"},
                    message="=cmd|' /C calc'!A0", host={"name": "\tTAB"})]
    line = rows(client.get("/api/v1/logs/export").data)[1]
    assert line[4] == "'+1+1" and line[2] == "'@SUM(A1)" and line[9] == "'-2+3" and line[10] == "'=cmd|' /C calc'!A0"
    assert line[3] == "'\tTAB" and line[0].startswith("2026-")  # normal cells are untouched


def test_export_escapes_quotes_commas_and_newlines(world):
    client, fes, _, _ = world
    tricky = 'He said "stop", then\nleft'
    fes.hits = [hit(1, message=tricky)]
    assert rows(client.get("/api/v1/logs/export").data)[1][10] == tricky


def test_export_missing_fields_become_empty_cells(world):
    client, fes, _, _ = world
    fes.hits = [{"_id": "log0000000009", "_source": {"@timestamp": "2026-11-21T00:00:00.000Z", "message": "bare"}}]
    line = rows(client.get("/api/v1/logs/export").data)[1]
    assert line[0] == "2026-11-21T00:00:00.000Z" and line[10] == "bare" and line[1] == "" and line[6] == ""


def test_export_route_wins_over_the_detail_route_and_validates_params(world):
    client, fes, _, _ = world
    assert client.get("/api/v1/logs/export").mimetype == "text/csv"
    assert client.get("/api/v1/logs/export?level=FOO").status_code == 400
    assert client.get("/api/v1/logs/export?page=999999").status_code == 200  # page is ignored for the export
    fes.down = True
    assert client.get("/api/v1/logs/export").status_code == 503
