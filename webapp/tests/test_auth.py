"""Sign-in, sessions and CSRF (SCRUM-32), through the real login flow."""
import logging

import pytest
from argon2 import PasswordHasher
from bson import ObjectId
from fakes import CSRF, PASSWORD, FakeUsers, add_user, use_users
from pymongo.errors import PyMongoError

from app import auth, create_app
from app import users as users_mod
from app.config import Config

HTML = {"Accept": "text/html,application/xhtml+xml"}
GENERIC = "Identifiant ou mot de passe incorrect."


class Cfg(Config):
    TESTING = True


@pytest.fixture
def world(monkeypatch):
    users = use_users(monkeypatch, FakeUsers())
    alice = add_user(users, "alice", "admin")
    return create_app(Cfg), users, alice, monkeypatch


def token_of(client) -> str:
    with client.session_transaction() as session:
        return session["csrf_token"]


def login(client, username="alice", password=PASSWORD, **extra):
    client.get("/login")  # starts the session and its CSRF token, like the page a person sees
    return client.post("/login", data={"username": username, "password": password, "csrf_token": token_of(client), **extra})


def api_login(client, username="alice", password=PASSWORD):
    token = client.get("/api/v1/auth/session").get_json()["csrf_token"]
    return client.post("/api/v1/auth/login", json={"username": username, "password": password},
                       headers={"X-CSRF-Token": token})


# ---- correct credentials establish a session, invalid ones fail, sign-out ends it --------------------------------
def test_the_sign_in_page_asks_for_credentials_and_shows_no_menu(world):
    html = world[0].test_client().get("/login").get_data(as_text=True)
    assert 'name="username"' in html and 'name="password"' in html and 'name="csrf_token"' in html
    assert 'id="sidebar"' not in html and "Se déconnecter" not in html


def test_correct_credentials_open_a_session(world):
    client = world[0].test_client()
    response = login(client)
    assert response.status_code == 302 and response.headers["Location"] == "/"
    page = client.get("/", headers=HTML)
    assert page.status_code == 200
    assert "alice · admin" in page.get_data(as_text=True) and "Se déconnecter" in page.get_data(as_text=True)


def test_wrong_password_fails_with_a_generic_message_and_opens_nothing(world):
    client = world[0].test_client()
    response = login(client, password="not the password at all")
    assert response.status_code == 401 and GENERIC in response.get_data(as_text=True)
    assert client.get("/", headers=HTML).status_code == 302


def test_unknown_user_wrong_password_and_disabled_account_look_identical(world):
    app, users, _, _ = world
    add_user(users, "dormant", "admin", active=False)
    answers = set()
    for name, password in [("nobody", PASSWORD), ("alice", "wrong wrong wrong"), ("dormant", PASSWORD)]:
        response = login(app.test_client(), name, password)
        answers.add((response.status_code, GENERIC in response.get_data(as_text=True)))
    assert answers == {(401, True)}


def test_a_user_with_an_unknown_role_cannot_sign_in(world):
    app, users, _, _ = world
    add_user(users, "mystery", "root")
    assert login(app.test_client(), "mystery").status_code == 401


def test_sign_out_ends_the_session(world):
    client = world[0].test_client()
    login(client)
    response = client.post("/logout", data={"csrf_token": token_of(client)})
    assert response.status_code == 302 and response.headers["Location"].endswith("/login")
    assert client.get("/", headers=HTML).status_code == 302
    assert client.get("/api/v1/stats").status_code == 401


def test_usernames_are_case_and_space_insensitive(world):
    assert login(world[0].test_client(), "  ALICE ").status_code == 302


def test_an_already_signed_in_user_visiting_login_goes_to_the_overview(world):
    client = world[0].test_client()
    login(client)
    assert client.get("/login").headers["Location"] == "/"


# ---- CSRF ----------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("sent", [None, "", "wrong-token"])
def test_login_without_a_valid_csrf_token_is_refused(world, sent):
    client = world[0].test_client()
    client.get("/login")
    data = {"username": "alice", "password": PASSWORD}
    if sent is not None:
        data["csrf_token"] = sent
    assert client.post("/login", data=data).status_code == 403
    assert client.get("/", headers=HTML).status_code == 302  # and nobody got signed in


def test_login_from_a_page_that_never_loaded_the_form_is_refused(world):
    # a cross-site form has no session cookie, so there is no token to match
    assert world[0].test_client().post("/login", data={"username": "alice", "password": PASSWORD}).status_code == 403


@pytest.mark.parametrize("sent", [None, "wrong-token"])
def test_sign_out_needs_the_csrf_token(world, sent):
    client = world[0].test_client()
    login(client)
    data = {} if sent is None else {"csrf_token": sent}
    assert client.post("/logout", data=data).status_code == 403
    assert client.get("/", headers=HTML).status_code == 200  # still signed in


def test_api_writes_need_the_token_in_the_header_and_a_form_field_is_not_enough_for_json(world):
    client = world[0].test_client()
    api_login(client)
    stolen_cookie_only = client.post("/api/v1/auth/logout")
    assert stolen_cookie_only.status_code == 403 and stolen_cookie_only.get_json()["detail"] == "CSRF token missing or invalid"
    assert client.get("/api/v1/stats").status_code != 401  # still signed in
    ok = client.post("/api/v1/auth/logout", headers={"X-CSRF-Token": token_of(client)})
    assert ok.status_code == 200 and ok.get_json() == {"signed_out": True}


def test_a_token_from_another_session_does_not_work(world):
    app = world[0]
    first, second = app.test_client(), app.test_client()
    login(first)
    login(second)
    assert token_of(first) != token_of(second)
    assert first.post("/logout", data={"csrf_token": token_of(second)}).status_code == 403


def test_the_csrf_check_comes_after_authentication_so_anonymous_writes_get_401(world):
    assert world[0].test_client().post("/api/v1/files").status_code == 401


def test_a_non_ascii_token_is_refused_not_a_crash(world):
    client = world[0].test_client()
    login(client)
    assert client.post("/logout", data={"csrf_token": "é" * 20}).status_code == 403


# ---- sessions --------------------------------------------------------------------------------------------------------
def test_signing_in_starts_a_fresh_session_with_a_new_token(world):
    client = world[0].test_client()
    client.get("/login")
    with client.session_transaction() as session:
        session["planted"] = "by an attacker"
        before = session["csrf_token"]
    client.post("/login", data={"username": "alice", "password": PASSWORD, "csrf_token": before})
    with client.session_transaction() as session:
        assert "planted" not in session and session["csrf_token"] != before and "_user_id" in session


def test_the_cookie_is_http_only_same_site_and_expires(world):
    response = login(world[0].test_client())
    cookie = response.headers["Set-Cookie"]
    assert "HttpOnly" in cookie and "SameSite=Lax" in cookie and "Expires=" in cookie and "Secure" not in cookie


def test_the_cookie_is_secure_when_configured(world, monkeypatch):
    class Https(Cfg):
        SESSION_COOKIE_SECURE = True
    response = login(create_app(Https).test_client())
    assert "Secure" in response.headers["Set-Cookie"]


def test_deactivating_an_account_ends_its_open_sessions_at_once(world):
    app, users, alice, _ = world
    client = app.test_client()
    login(client)
    assert client.get("/api/v1/stats").status_code != 401
    users.docs[0]["active"] = False
    assert client.get("/api/v1/stats").status_code == 401


def test_deleting_an_account_ends_its_sessions(world):
    app, users, _, _ = world
    client = app.test_client()
    login(client)
    users.docs.clear()
    assert client.get("/api/v1/stats").status_code == 401


def test_a_role_change_applies_on_the_next_request(world):
    app, users, _, _ = world
    client = app.test_client()
    login(client)
    token = token_of(client)
    assert client.post("/api/v1/files/validate", headers={"X-CSRF-Token": token}).status_code != 403
    users.docs[0]["role"] = "auditor"
    assert client.post("/api/v1/files/validate", headers={"X-CSRF-Token": token}).status_code == 403


def test_a_forged_or_garbled_user_id_in_the_cookie_is_anonymous(world):
    app = world[0]
    client = app.test_client()
    for value in ["not-an-object-id", "0" * 24, str(ObjectId())]:
        with client.session_transaction() as session:
            session["_user_id"] = value
            session["csrf_token"] = CSRF
        assert client.get("/api/v1/stats").status_code == 401, value


def test_protected_and_sign_in_responses_are_not_cacheable(world):
    client = world[0].test_client()
    assert client.get("/login").headers["Cache-Control"] == "no-store"
    login(client)
    assert client.get("/", headers=HTML).headers["Cache-Control"] == "no-store"
    assert "no-store" not in client.get("/apidocs").headers.get("Cache-Control", "")


# ---- redirects after sign-in ----------------------------------------------------------------------------------------
@pytest.mark.parametrize("target", ["https://evil.example/", "//evil.example", "/\\evil.example", "javascript:alert(1)",
                                    "evil", "http:/evil", "/" + "a" * 600, "", None,
                                    "/\t/evil.example", "/\n/evil.example", "/\r/evil.example", "/ok\x00", "/ok\x7f"])
def test_safe_next_rejects_anything_that_leaves_the_site(target):
    assert auth.safe_next(target) is None


@pytest.mark.parametrize("target", ["/", "/search", "/search?q=failed&level=ERROR", "/incidents/abc"])
def test_safe_next_keeps_paths_on_this_site(target):
    assert auth.safe_next(target) == target


def test_after_sign_in_the_user_returns_to_the_page_they_wanted(world):
    client = world[0].test_client()
    redirect = client.get("/search?q=failed", headers=HTML)
    assert redirect.headers["Location"] == "/login?next=/search%3Fq%3Dfailed"
    page = client.get(redirect.headers["Location"])
    assert 'value="/search?q=failed"' in page.get_data(as_text=True)
    response = client.post("/login", data={"username": "alice", "password": PASSWORD, "csrf_token": token_of(client),
                                           "next": "/search?q=failed"})
    assert response.headers["Location"] == "/search?q=failed"


@pytest.mark.parametrize("target", ["https://evil.example/", "//evil.example"])
def test_a_hostile_next_is_ignored(world, target):
    response = login(world[0].test_client(), next=target)
    assert response.status_code == 302 and response.headers["Location"] == "/"


# ---- the JSON API ---------------------------------------------------------------------------------------------------
def test_the_session_endpoint_reports_nobody_and_hands_out_a_token(world):
    body = world[0].test_client().get("/api/v1/auth/session").get_json()
    assert body["authenticated"] is False and body["user"] is None and len(body["csrf_token"]) >= 32


def test_api_login_returns_the_user_with_role_permissions_and_a_new_token(world):
    client = world[0].test_client()
    before = client.get("/api/v1/auth/session").get_json()["csrf_token"]
    response = api_login(client)
    body = response.get_json()
    assert response.status_code == 200 and body["user"]["username"] == "alice" and body["user"]["role"] == "admin"
    assert "rules:write" in body["user"]["permissions"] and body["csrf_token"] != before
    assert "password" not in str(body) and "hash" not in str(body)
    assert client.get("/api/v1/auth/session").get_json()["user"]["username"] == "alice"


def test_api_login_failure_is_401_json(world):
    response = api_login(world[0].test_client(), password="nope nope nope nope")
    assert response.status_code == 401 and response.get_json() == {"error": "Unauthorized",
                                                                   "detail": "Invalid username or password"}


@pytest.mark.parametrize("body", [None, [], "text", {}, {"username": "alice"}, {"username": 1, "password": "x"},
                                  {"username": "alice", "password": ["x"]}])
def test_api_login_needs_a_json_object_with_two_strings(world, body):
    client = world[0].test_client()
    token = client.get("/api/v1/auth/session").get_json()["csrf_token"]
    response = client.post("/api/v1/auth/login", json=body, headers={"X-CSRF-Token": token})
    assert response.status_code == 400 and response.get_json()["error"] == "Bad Request"


def test_api_login_without_the_token_is_refused(world):
    client = world[0].test_client()
    client.get("/api/v1/auth/session")
    response = client.post("/api/v1/auth/login", json={"username": "alice", "password": PASSWORD})
    assert response.status_code == 403


def test_an_overlong_password_is_rejected_without_hashing_it(world, monkeypatch):
    calls = []
    monkeypatch.setattr(users_mod, "verify_password", lambda *a: calls.append(a) or False)
    assert auth.authenticate("alice", "x" * 5000) is None
    assert not any("x" * 5000 in args for args in calls)


# ---- passwords and the failure paths --------------------------------------------------------------------------------
def test_the_equalising_check_really_hashes_against_a_throwaway_account(monkeypatch):
    seen = []
    monkeypatch.setattr(users_mod, "verify_password", lambda stored, password: seen.append((stored, password)) or False)
    users_mod.burn_equivalent_time("typed password")
    users_mod.burn_equivalent_time("typed again")
    assert [p for _, p in seen] == ["typed password", "typed again"]
    assert seen[0][0] == seen[1][0] and seen[0][0].startswith("$argon2id$")  # a real, reused Argon2 hash


def test_an_unknown_username_still_costs_a_password_check(world, monkeypatch):
    spent = []
    monkeypatch.setattr(users_mod, "burn_equivalent_time", lambda password: spent.append(password))
    assert auth.authenticate("nobody", "some password here") is None
    assert auth.authenticate("???", "some password here") is None  # not even a valid username
    assert spent == ["some password here"] * 2


def test_passwords_are_stored_as_argon2id_and_verified(world):
    stored = users_mod.hash_password(PASSWORD)
    assert stored.startswith("$argon2id$") and PASSWORD not in stored
    assert users_mod.verify_password(stored, PASSWORD) and not users_mod.verify_password(stored, PASSWORD + "x")
    assert not users_mod.verify_password("not a hash", PASSWORD)  # a damaged value is a mismatch, never a crash
    assert not users_mod.verify_password("", PASSWORD)


def test_a_weak_old_hash_is_upgraded_after_a_successful_sign_in(world):
    app, users, alice, _ = world
    weak = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1).hash(PASSWORD)
    users.docs[0]["password_hash"] = weak
    assert login(app.test_client()).status_code == 302
    assert users.docs[0]["password_hash"] != weak and users.docs[0]["password_hash"].startswith("$argon2id$")
    assert login(app.test_client()).status_code == 302  # and the new hash works


def test_mongo_down_during_sign_in_is_a_503_not_a_wrong_password(world):
    app, users, _, _ = world
    users.down = True
    page = login(app.test_client())
    assert page.status_code == 503 and "indisponible" in page.get_data(as_text=True)
    client = app.test_client()
    token = client.get("/api/v1/auth/session").get_json()["csrf_token"]
    api = client.post("/api/v1/auth/login", json={"username": "alice", "password": PASSWORD}, headers={"X-CSRF-Token": token})
    assert api.status_code == 503 and api.get_json()["error"] == "Service Unavailable"


def test_mongo_down_for_a_signed_in_user_is_a_503_not_a_redirect_to_login(world):
    app, users, _, _ = world
    client = app.test_client()
    login(client)
    users.down = True
    response = client.get("/api/v1/stats")
    assert response.status_code == 503 and response.get_json()["detail"] == "Sign-in service unavailable"


def test_failures_are_logged_without_the_password(world, caplog):
    with caplog.at_level(logging.INFO, logger="app.routes.auth"):
        login(world[0].test_client(), "alice", "very secret wrong password")
        login(world[0].test_client())
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "sign-in failed" in text and "sign-in: user=" in text
    assert "very secret wrong password" not in text and PASSWORD not in text and "$argon2" not in text


def test_the_loader_never_raises_on_a_store_failure(world):
    app, users, _, _ = world
    users.down = True
    with app.test_request_context("/"):
        assert auth.load_user(str(ObjectId())) is None


def test_the_users_helpers_wrap_store_errors(world):
    _, users, _, _ = world
    users.down = True
    with pytest.raises(users_mod.UsersUnavailable):
        users_mod.find_by_username("alice")
    with pytest.raises(users_mod.UsersUnavailable):
        users_mod.find_by_id(str(ObjectId()))
    assert users_mod.find_by_id("garbage") is None
    assert issubclass(PyMongoError, Exception)


# ---- configuration guard ------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("secret", ["dev-only-change-me", "change-me-long-random-string", "", "short", "x" * 31])
def test_outside_dev_a_placeholder_or_short_secret_stops_the_app(secret):
    class Prod(Cfg):
        APP_ENV = "prod"
        SECRET_KEY = secret
    with pytest.raises(RuntimeError, match="FLASK_SECRET_KEY"):
        create_app(Prod)


@pytest.mark.parametrize("env", ["prod", "staging"])
def test_outside_dev_a_long_random_secret_is_accepted(env):
    class Real(Cfg):
        APP_ENV = env
        SECRET_KEY = "k" * 40
    assert create_app(Real)


def test_dev_keeps_the_placeholder_so_a_fresh_checkout_boots():
    assert create_app(Cfg)
