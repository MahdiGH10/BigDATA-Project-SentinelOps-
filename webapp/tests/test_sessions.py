from redis.exceptions import ConnectionError

from app import create_app, sessions
from fakes import PASSWORD, FakeUsers, add_user, use_users
from test_auth import Cfg, api_login


def test_rotation_and_logout_replay(monkeypatch, session_store):
    use_users(monkeypatch, users := FakeUsers())
    add_user(users, "alice", "admin")
    app = create_app(Cfg)
    client = app.test_client()
    name = app.config["SESSION_COOKIE_NAME"]
    client.get("/api/v1/auth/session")
    old = client.get_cookie(name).value
    assert api_login(client, password=PASSWORD).status_code == 200
    sid = client.get_cookie(name).value
    assert old != sid and "session:" + old not in session_store
    other = create_app(Cfg).test_client()
    other.set_cookie(name, sid)
    assert other.get("/api/v1/search-history?limit=0").status_code != 401
    with client.session_transaction() as state:
        token = state["csrf_token"]
    assert client.post("/api/v1/auth/logout", headers={"X-CSRF-Token": token}).status_code == 200
    assert "session:" + sid not in session_store
    assert other.get("/api/v1/search-history").status_code == 401


def test_store_outage_fails_closed(monkeypatch):
    client = create_app(Cfg).test_client()
    client.get("/api/v1/auth/session")

    def unavailable():
        raise ConnectionError()

    monkeypatch.setattr(sessions, "cache", unavailable)
    assert client.get("/api/v1/logs").status_code == 503
    assert create_app(Cfg).test_client().get("/api/v1/auth/session").status_code == 503


def test_concurrent_write_cannot_restore_revoked_session(session_store):
    app = create_app(Cfg)
    client = app.test_client()
    client.get("/api/v1/auth/session")
    sid = client.get_cookie(app.config["SESSION_COOKIE_NAME"]).value
    with app.test_request_context(headers={"Cookie": "session=" + sid}):
        from flask import session

        session_store.delete("session:" + sid)
        session["late"] = True
        response = app.response_class()
        app.session_interface.save_session(app, session, response)
        assert response.status_code == 503
        assert "session:" + sid not in session_store
