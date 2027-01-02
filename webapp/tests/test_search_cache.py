import pytest
from redis.exceptions import ConnectionError

from app.services import search
from fakes import FakeHistory, FakeSearchES, signed_in
from app import create_app
from app.config import Config


@pytest.fixture
def world(monkeypatch):
    class Cfg(Config):
        TESTING = True
        HISTORY_ASYNC = False

    fes, hist = FakeSearchES(), FakeHistory()
    monkeypatch.setattr(search, "es", lambda: fes)
    monkeypatch.setattr(search, "mongo", lambda: {"search_history": hist})
    app = create_app(Cfg)
    return signed_in(app.test_client(), monkeypatch), fes, hist, app


@pytest.fixture
def redis_cache(monkeypatch):
    class Cache(dict):
        def set(self, key, value, *, ex):
            assert key.startswith("cache:search:") and ex == 60
            self[key] = value

    store = Cache()
    monkeypatch.setattr(search, "cache", lambda: store)
    return store


URL = "/api/v1/logs?from=2026-11-20&to=2026-11-21"


def test_hit_and_history(world, redis_cache, caplog):
    client, es, history, _ = world
    caplog.set_level("INFO")
    first = client.get(URL + "&q=private").get_json()
    assert client.get(URL + "&q=private&record=false").get_json() == first
    assert client.get(URL + "&q=private").get_json() == first
    assert len(es.calls) == 1 and len(history.docs) == 2
    assert "search cache hit" in caplog.text and "private" not in caplog.text
    redis_cache.clear()
    client.get(URL + "&q=private")
    assert len(es.calls) == 2


def test_scope_and_filters(world, redis_cache):
    _, es, _, app = world
    with app.app_context():
        for user, role, extra in [
            ("a", "admin", {}), ("b", "admin", {}), ("a", "analyst", {}),
            ("a", "admin", {"page": "2"}), ("a", "admin", {"sort": "timestamp"}),
            ("a", "admin", {"q": "login"}), ("a", "admin", {"to": "2026-11-22"}),
        ]:
            params = search.parse_params({"from": "2026-11-20", "to": "2026-11-21", **extra})
            search.search(params, user_id=user, role=role)
    assert len(es.calls) == 7


def test_redis_failure_and_corruption(world, redis_cache, monkeypatch):
    client, es, _, _ = world
    client.get(URL)
    redis_cache[next(iter(redis_cache))] = "invalid"
    assert client.get(URL).status_code == 200

    def fail(*args, **kwargs):
        raise ConnectionError()

    monkeypatch.setattr(redis_cache, "get", fail)
    monkeypatch.setattr(redis_cache, "set", fail)
    assert client.get(URL).status_code == 200
    assert len(es.calls) == 3


@pytest.mark.parametrize("partial", [{"timed_out": True}, {"_shards": {"failed": 1}}])
def test_partial_results_bypass_cache(world, redis_cache, monkeypatch, partial):
    client, es, _, _ = world
    original = es.search
    monkeypatch.setattr(es, "search", lambda **kwargs: {**original(**kwargs), **partial})
    assert client.get(URL).status_code == 200
    assert not redis_cache
    es.down = True
    assert client.get(URL).status_code == 503
    assert not redis_cache
