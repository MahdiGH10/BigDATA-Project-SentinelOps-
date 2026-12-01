import json
import time
from types import SimpleNamespace

import pytest

from app import create_app
from app.routes import health as health_mod

ALL_PIPELINES = ("csv", "json", "txt", "stream")


class Stub:
    """Controls every dependency of /health. `delay` makes each probe slow (parallelism test)."""

    def __init__(self):
        self.es = "up"          # up | red | down | boom
        self.mongo = "up"       # up | down | boom
        self.redis = "up"       # up | down | boom
        self.logstash = "up"    # up | red | missing | boom
        self.delay = 0.0

    def install(self, monkeypatch):
        s = self

        def pause():
            time.sleep(s.delay)

        class ES:
            def ping(self):
                pause()
                if s.es == "boom":
                    raise ConnectionError("http://elastic:SECRETPASS@es:9200 refused")
                return s.es != "down"

            cluster = SimpleNamespace(health=lambda: {"status": "red" if s.es == "red" else "green"})

        class DB:
            def command(self, _):
                pause()
                if s.mongo == "boom":
                    raise ConnectionError("mongodb://root:SECRETPASS@mongo:27017 refused")
                return {"ok": 0 if s.mongo == "down" else 1}

        class R:
            def ping(self):
                pause()
                if s.redis == "boom":
                    raise ConnectionError("redis://:SECRETPASS@redis:6379 refused")
                return s.redis != "down"

            def info(self, _section):
                return {"used_memory_human": "1.2M"}

        def get_json(url):
            pause()
            if s.logstash == "boom":
                raise TimeoutError("http://logstash:9600 timed out")
            if url.endswith("/_node/pipelines"):
                loaded = ALL_PIPELINES[:-1] if s.logstash == "missing" else ALL_PIPELINES
                return {"pipelines": {name: {} for name in loaded}}
            return {"status": "red" if s.logstash == "red" else "green"}

        monkeypatch.setattr(health_mod, "es", lambda: ES())
        monkeypatch.setattr(health_mod, "mongo", lambda: DB())
        monkeypatch.setattr(health_mod, "cache", lambda: R())
        monkeypatch.setattr(health_mod, "_get_json", get_json)


@pytest.fixture
def app():
    app = create_app()
    app.config["TESTING"] = True
    return app


@pytest.fixture
def stub(monkeypatch):
    s = Stub()
    s.install(monkeypatch)
    return s


@pytest.fixture
def client(app):
    return app.test_client()


def call(client):
    r = client.get("/health")
    return r.status_code, r.get_json()


# ---- overall status and HTTP code -------------------------------------------------------------------------
def test_healthy_when_everything_is_up(client, stub):
    code, body = call(client)
    assert code == 200 and body["status"] == "healthy"
    assert body["dependencies"] == {"elasticsearch": "up", "mongodb": "up", "redis": "up", "logstash": "up"}
    assert body["checks"]["elasticsearch"]["detail"] == "cluster green"
    assert body["checks"]["redis"]["detail"] == "used_memory 1.2M"
    assert body["checks"]["logstash"]["detail"] == "status green, 4 pipelines"
    assert body["checked_at"].endswith("Z") and body["took_ms"] >= 0


@pytest.mark.parametrize("dep,overall,code", [
    ("es", "down", 503),        # critical
    ("mongo", "down", 503),     # critical
    ("redis", "degraded", 200),  # the app still serves
    ("logstash", "degraded", 200),
])
@pytest.mark.parametrize("how", ["down", "boom"])
def test_one_dependency_down(client, stub, dep, overall, code, how):
    if dep == "logstash" and how == "down":
        how = "boom"  # Logstash has no soft "down": it is unreachable
    setattr(stub, dep, how)
    got_code, body = call(client)
    assert (got_code, body["status"]) == (code, overall)
    name = {"es": "elasticsearch", "mongo": "mongodb"}.get(dep, dep)
    assert body["dependencies"][name] == "down"
    others = {k: v for k, v in body["dependencies"].items() if k != name}
    assert set(others.values()) == {"up"}


def test_everything_down_is_down(client, stub):
    stub.es = stub.mongo = stub.redis = stub.logstash = "boom"
    code, body = call(client)
    assert code == 503 and body["status"] == "down"
    assert set(body["dependencies"].values()) == {"down"}


def test_elasticsearch_red_cluster_is_degraded_not_down(client, stub):
    stub.es = "red"
    code, body = call(client)
    assert (code, body["status"], body["dependencies"]["elasticsearch"]) == (200, "degraded", "degraded")
    assert body["checks"]["elasticsearch"]["detail"] == "cluster red"


def test_logstash_with_a_missing_pipeline_is_degraded(client, stub):
    stub.logstash = "missing"
    code, body = call(client)
    assert (code, body["dependencies"]["logstash"]) == (200, "degraded")
    assert body["checks"]["logstash"]["detail"] == "pipeline missing: stream"


def test_logstash_red_status_is_degraded(client, stub):
    stub.logstash = "red"
    assert call(client)[1]["checks"]["logstash"]["detail"] == "status red"


# ---- details, latency, secrecy ----------------------------------------------------------------------------
def test_latency_is_reported_even_for_failed_checks(client, stub):
    stub.redis = "boom"
    _, body = call(client)
    assert all(c["latency_ms"] >= 0 for c in body["checks"].values())
    assert body["checks"]["redis"]["status"] == "down" and body["checks"]["redis"]["detail"] == "unreachable (ConnectionError)"


def test_details_never_leak_exception_messages_or_credentials(client, stub):
    stub.es = stub.mongo = stub.redis = stub.logstash = "boom"
    raw = client.get("/health").get_data(as_text=True)
    assert "SECRETPASS" not in raw and "refused" not in raw and "http://" not in raw and "mongodb://" not in raw
    assert json.loads(raw)["checks"]["logstash"]["detail"] == "unreachable (timeout)"


def test_existing_response_keys_are_kept(client, stub):
    _, body = call(client)
    assert {"status", "dependencies"} <= set(body) and all(isinstance(v, str) for v in body["dependencies"].values())


# ---- timing -----------------------------------------------------------------------------------------------
def test_checks_run_in_parallel(client, stub):
    stub.delay = 0.3  # four probes, 0.3 s each (ES makes one slow call, redis too...)
    started = time.perf_counter()
    _, body = call(client)
    elapsed = time.perf_counter() - started
    assert elapsed < 0.3 * 4 * 0.7, f"checks look sequential: {elapsed:.2f}s"
    assert body["status"] == "healthy"


def test_a_stuck_check_cannot_hold_the_answer(client, stub, monkeypatch):
    monkeypatch.setattr(health_mod, "HARD_TIMEOUT", 0.2)
    stub.delay = 1.0
    started = time.perf_counter()
    code, body = call(client)
    assert time.perf_counter() - started < 0.7
    assert code == 503 and body["checks"]["mongodb"] == {"status": "down", "latency_ms": 200.0, "detail": "unreachable (timeout)"}


# ---- compact view -----------------------------------------------------------------------------------------
def test_dependency_status_is_a_name_to_state_map(app, stub):
    stub.redis = "down"
    with app.app_context():
        assert health_mod.dependency_status() == {"elasticsearch": "up", "mongodb": "up", "redis": "down", "logstash": "up"}


def test_json_404(client):
    r = client.get("/nope")
    assert r.status_code == 404
    assert r.get_json()["error"] == "Not Found"
