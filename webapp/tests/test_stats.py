import json
from datetime import UTC, datetime

import pytest
from elastic_transport import ConnectionError as EsConnectionError
from pymongo.errors import PyMongoError
from redis.exceptions import RedisError

from fakes import signed_in

from app import create_app
from app.services import stats as stats_mod
from app.services.stats import StatsBadRequest, build_request, get_stats, parse_days

NOW = datetime(2026, 12, 1, 22, 50, tzinfo=UTC)


def es_response(*, total=22129, today=5, errors=7, errors_today=2, success=18887, failure=3234, window_total=22121,
                w_success=18887, w_failure=3234):
    def buckets(pairs):
        return [{"key": k, "doc_count": n} for k, n in pairs]

    return {
        "took": 3,
        "hits": {"total": {"value": total, "relation": "eq"}, "hits": []},
        "aggregations": {
            "today": {"doc_count": today},
            "errors": {"doc_count": errors, "today": {"doc_count": errors_today}},
            "auth": {"doc_count": success + failure, "outcomes": {"buckets": buckets([("success", success), ("failure", failure)])}},
            "window": {
                "doc_count": window_total,
                "per_day": {"buckets": [
                    {"key_as_string": "2026-11-29", "doc_count": 0, "failures": {"doc_count": 0}, "successes": {"doc_count": 0}},
                    {"key_as_string": "2026-11-30", "doc_count": 2011, "failures": {"doc_count": 401}, "successes": {"doc_count": 1608}},
                    {"key_as_string": "2026-12-01", "doc_count": 5, "failures": {"doc_count": 1}, "successes": {"doc_count": 4}},
                ]},
                "levels": {"buckets": buckets([("INFO", 18887), ("WARN", 3234)])},
                "services": {"buckets": buckets([("auth-service", 12000), ("ssh", 5000)])},
                "auth": {"doc_count": window_total, "outcomes": {"buckets": buckets([("success", w_success), ("failure", w_failure)])}},
                "failing_ips": {"doc_count": w_failure, "top": {"buckets": buckets([("45.155.205.176", 88), ("41.226.12.190", 33)])}},
                "countries": {"buckets": buckets([("TN", 14861), ("RU", 110)])},
            },
        },
    }


class FakeES:
    def __init__(self):
        self.response = es_response()
        self.calls: list[dict] = []
        self.down = False

    def search(self, **kw):
        self.calls.append(kw)
        if self.down:
            raise EsConnectionError("es down")
        return self.response


class FakeRedis:
    def __init__(self):
        self.store: dict[str, str] = {}
        self.ttls: dict[str, int] = {}
        self.fail = False

    def get(self, key):
        if self.fail:
            raise RedisError("redis down")
        return self.store.get(key)

    def set(self, key, value, ex=None):
        if self.fail:
            raise RedisError("redis down")
        self.store[key] = value
        self.ttls[key] = ex


class FakeUploads:
    def __init__(self):
        self.statuses = ["indexed", "indexed", "queued", "failed"]
        self.down = False

    def count_documents(self, _query):
        if self.down:
            raise PyMongoError("mongo down")
        return len(self.statuses)

    def aggregate(self, _pipeline):
        if self.down:
            raise PyMongoError("mongo down")
        return [{"_id": s, "n": self.statuses.count(s)} for s in dict.fromkeys(self.statuses)]


@pytest.fixture
def world(monkeypatch):
    fes, redis, uploads = FakeES(), FakeRedis(), FakeUploads()
    monkeypatch.setattr(stats_mod, "es", lambda: fes)
    monkeypatch.setattr(stats_mod, "cache", lambda: redis)
    monkeypatch.setattr(stats_mod, "mongo", lambda: {"uploads": uploads})
    app = create_app()
    app.config["TESTING"] = True
    with app.app_context():
        yield signed_in(app.test_client(), monkeypatch), fes, redis, uploads


# ---- parameters -------------------------------------------------------------------------------------------
def test_days_default_and_bounds():
    assert parse_days(None, 30, 90) == 30 and parse_days("", 30, 90) == 30 and parse_days("7", 30, 90) == 7
    assert parse_days("90", 30, 90) == 90
    for bad in ("0", "91", "-3", "abc", "1.5"):
        with pytest.raises(StatsBadRequest, match="'days'"):
            parse_days(bad, 30, 90)


# ---- request shape ----------------------------------------------------------------------------------------
def test_request_boundaries_are_utc_days_and_the_window_includes_today(world):
    req = build_request(NOW, 7)
    assert (req["size"], req["track_total_hits"], req["index"]) == (0, True, "security-logs-*")
    assert req["aggs"]["today"]["filter"]["range"]["@timestamp"] == {"gte": "2026-12-01T00:00:00Z"}
    window = req["aggs"]["window"]
    assert window["filter"]["range"]["@timestamp"] == {"gte": "2026-11-25T00:00:00Z", "lte": "2026-12-01T22:50:00Z"}
    hist = window["aggs"]["per_day"]["date_histogram"]
    assert hist["min_doc_count"] == 0 and hist["extended_bounds"] == {"min": "2026-11-25", "max": "2026-12-01"}
    assert req["aggs"]["errors"]["filter"] == {"terms": {"log.level": ["ERROR", "CRITICAL"]}}


# ---- values -----------------------------------------------------------------------------------------------
def test_kpis_and_series_from_the_elasticsearch_answer(world):
    _, fes, _, _ = world
    out = get_stats(30, now=NOW)
    assert out["kpis"] == {"total_logs": 22129, "logs_today": 5, "logs_with_errors": 7, "logs_with_errors_today": 2,
                           "auth_success_rate": 0.8538, "files_uploaded": 4}
    assert out["files"] == {"by_status": {"indexed": 2, "queued": 1, "failed": 1}}
    assert out["window"] == {"days": 30, "from": "2026-11-02", "to": "2026-12-01"}
    s = out["series"]
    assert s["logs_per_day"][0] == {"date": "2026-11-29", "total": 0, "failures": 0, "successes": 0}   # zero-filled day kept
    assert s["logs_per_day"][1] == {"date": "2026-11-30", "total": 2011, "failures": 401, "successes": 1608}
    assert s["by_level"] == [{"key": "INFO", "count": 18887}, {"key": "WARN", "count": 3234}]
    assert s["by_service"] == [{"key": "auth-service", "count": 12000}, {"key": "ssh", "count": 5000}]
    assert fes.calls[0]["aggs"]["window"]["aggs"]["services"] == {"terms": {"field": "service.name", "size": 50}}
    assert s["by_outcome"] == [{"key": "success", "count": 18887}, {"key": "failure", "count": 3234}, {"key": "unknown", "count": 0}]
    assert s["top_failing_ips"][0] == {"ip": "45.155.205.176", "count": 88}
    assert s["top_countries"][0] == {"country": "TN", "count": 14861}
    assert out["warnings"] == [] and out["cached"] is False and out["generated_at"] == "2026-12-01T22:50:00Z"
    assert len(fes.calls) == 1  # one Elasticsearch request


def test_unknown_outcomes_are_counted_separately(world):
    _, fes, _, _ = world
    fes.response = es_response(window_total=22129)  # 8 events without an outcome in the window
    assert get_stats(30, now=NOW)["series"]["by_outcome"][2] == {"key": "unknown", "count": 8}


def test_success_rate_is_null_without_known_outcomes_never_0_or_1(world):
    _, fes, _, _ = world
    fes.response = es_response(success=0, failure=0)
    assert get_stats(30, now=NOW)["kpis"]["auth_success_rate"] is None


def test_error_counts_can_be_zero_and_are_still_reported(world):
    _, fes, _, _ = world
    fes.response = es_response(errors=0, errors_today=0)
    kpis = get_stats(30, now=NOW)["kpis"]
    assert kpis["logs_with_errors"] == 0 and kpis["logs_with_errors_today"] == 0


# ---- API --------------------------------------------------------------------------------------------------
def test_endpoint_returns_json_200(world):
    client, _, _, _ = world
    r = client.get("/api/v1/stats?days=7")
    assert r.status_code == 200 and r.get_json()["window"]["days"] == 7 and r.get_json()["kpis"]["total_logs"] == 22129


@pytest.mark.parametrize("qs", ["days=0", "days=91", "days=abc"])
def test_endpoint_bad_days_is_400(world, qs):
    client, fes, _, _ = world
    r = client.get(f"/api/v1/stats?{qs}")
    assert r.status_code == 400 and r.get_json()["error"] == "Bad Request" and "'days'" in r.get_json()["detail"]
    assert fes.calls == []


def test_elasticsearch_down_is_503_and_never_zeros(world):
    client, fes, redis, _ = world
    fes.down = True
    r = client.get("/api/v1/stats")
    assert r.status_code == 503
    assert r.get_json() == {"error": "Service Unavailable", "detail": "Elasticsearch is unavailable"}
    assert redis.store == {}


def test_mongodb_down_is_200_with_null_files_a_warning_and_no_cache(world):
    client, _, redis, uploads = world
    uploads.down = True
    body = client.get("/api/v1/stats").get_json()
    assert body["kpis"]["files_uploaded"] is None and body["files"] == {"by_status": None}
    assert body["kpis"]["total_logs"] == 22129  # the part that can be counted is still honest
    assert body["warnings"] == ["mongodb unavailable: file counts omitted"]
    assert redis.store == {}  # a partial answer is never cached


# ---- cache ------------------------------------------------------------------------------------------------
def test_second_call_is_served_from_the_cache(world):
    client, fes, redis, _ = world
    first = client.get("/api/v1/stats").get_json()
    second = client.get("/api/v1/stats").get_json()
    assert first["cached"] is False and second["cached"] is True
    assert second["generated_at"] == first["generated_at"] and second["kpis"] == first["kpis"]
    assert len(fes.calls) == 1
    assert redis.ttls == {"cache:stats:v4:days=30": 30}
    assert "cached" not in json.loads(redis.store["cache:stats:v4:days=30"])


def test_cache_is_per_window(world):
    client, fes, redis, _ = world
    client.get("/api/v1/stats?days=7")
    client.get("/api/v1/stats?days=30")
    assert sorted(redis.store) == ["cache:stats:v4:days=30", "cache:stats:v4:days=7"] and len(fes.calls) == 2


def test_redis_down_still_answers(world):
    client, fes, redis, _ = world
    redis.fail = True
    r = client.get("/api/v1/stats")
    assert r.status_code == 200 and r.get_json()["cached"] is False and len(fes.calls) == 1


def test_corrupt_cache_entry_is_ignored(world):
    client, _, redis, _ = world
    redis.store["cache:stats:v4:days=30"] = "{not json"
    assert client.get("/api/v1/stats").get_json()["cached"] is False


def test_outcome_figures_count_authentication_events_only(world):
    aggs = build_request(NOW, 7)["aggs"]
    auth = {"term": {"event.category": "authentication"}}
    window = aggs["window"]["aggs"]
    assert aggs["auth"]["filter"] == auth and window["auth"]["filter"] == auth
    per_day = window["per_day"]["aggs"]
    for name in ("successes", "failures"):
        assert auth in per_day[name]["filter"]["bool"]["filter"], name
    assert auth in window["failing_ips"]["filter"]["bool"]["filter"]
