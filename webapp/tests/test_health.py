import pytest

from app import create_app
from app.routes import health as health_mod


@pytest.fixture
def client():
    app = create_app()
    app.config["TESTING"] = True
    return app.test_client()


def _stub(monkeypatch, es_ok, mongo_ok, redis_ok):
    class ES:
        def ping(self):
            return es_ok

    class DB:
        def command(self, _):
            if not mongo_ok:
                raise ConnectionError("mongo down")
            return {"ok": 1}

    class R:
        def ping(self):
            return redis_ok

    monkeypatch.setattr(health_mod, "es", lambda: ES())
    monkeypatch.setattr(health_mod, "mongo", lambda: DB())
    monkeypatch.setattr(health_mod, "cache", lambda: R())


def test_healthy(client, monkeypatch):
    _stub(monkeypatch, True, True, True)
    r = client.get("/health")
    assert r.status_code == 200
    assert r.get_json()["status"] == "healthy"


def test_degraded_when_one_dependency_down(client, monkeypatch):
    _stub(monkeypatch, True, False, True)
    r = client.get("/health")
    assert r.status_code == 503
    body = r.get_json()
    assert body["status"] == "degraded"
    assert body["dependencies"]["mongodb"] == "down"


def test_down_when_all_down(client, monkeypatch):
    _stub(monkeypatch, False, False, False)
    assert client.get("/health").get_json()["status"] == "down"


def test_json_404(client):
    r = client.get("/nope")
    assert r.status_code == 404
    assert r.get_json()["error"] == "Not Found"
