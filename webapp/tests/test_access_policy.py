"""Who may do what (SCRUM-32): the policy is complete, deny-by-default, and enforced on the server for every role."""
import sys

import pytest
from fakes import FakeHistory, FakeSearchES, FakeUsers, hit, signed_in, use_users

from app import access, create_app
from app.config import Config
from app.services import search as search_mod
from app.access import ADMIN, ANALYST, AUDITOR, ROLES


class Cfg(Config):
    TESTING = True
    HISTORY_ASYNC = False


def real_endpoints(app) -> set[str]:
    return {rule.endpoint for rule in app.url_map.iter_rules()}


# ---- the policy itself ------------------------------------------------------------------------------------------
def test_every_endpoint_is_classified_and_no_rule_is_stale():
    endpoints = real_endpoints(create_app(Cfg))
    assert endpoints - set(access.ENDPOINT_RULES) == set(), "an endpoint has no access rule (it would answer 403 to everyone)"
    assert set(access.ENDPOINT_RULES) - endpoints == set(), "a rule names an endpoint that no longer exists"


def test_policy_snapshot_changing_who_may_do_what_is_a_deliberate_edit_of_this_table():
    """Pins the whole policy. If this fails, someone changed access: confirm it with Mahdi, then update the table."""
    assert access.ENDPOINT_RULES == {
        "pages.index": "stats:read", "pages.upload": "uploads:read", "pages.search": "logs:read",
        "pages.search_history": "history:read", "pages.kibana": "kibana:view",
        "pages.incidents": "incidents:read", "pages.investigation": "incidents:read",
        "files.validate": "uploads:write", "files.create": "uploads:write", "files.list_files": "uploads:read",
        "files.get_file": "uploads:read", "logs.search_logs": "logs:read", "logs.get_one": "logs:read",
        "logs.export_logs": "logs:export", "logs.search_history": "history:read", "stats.stats": "stats:read",
        "alerts.alerts_page": "alerts:read", "alerts.health": "alerts:read", "alerts.stats": "alerts:read",
        "alerts.notifications": "alerts:read", "alerts.notification": "alerts:read", "alerts.notification_test": "alerts:test",
        "alerts.incident_list": "incidents:read", "alerts.incident_get": "incidents:read",
        "alerts.incident_acknowledge": "incidents:write", "alerts.incident_resolve": "incidents:write",
        "alerts.incident_comment": "incidents:write", "ml.ml_page": "ml:read", "ml.overview": "ml:read", "ml.window": "ml:read",
        "reports.reports_page": "reports:read", "reports.history": "reports:read", "reports.preview": "reports:read",
        "reports.generate": "reports:generate", "reports.monthly": "reports:generate",
        "auth.login_page": "public", "auth.login_submit": "public", "auth.logout": "authenticated",
        "auth.api_session": "public", "auth.api_login": "public", "auth.api_logout": "authenticated",
        "docs.swagger_ui": "public", "docs.docs_alias": "public", "docs.openapi_document": "public",
        "health.health": "public", "static": "public",
    }
    assert {role: sorted(perms) for role, perms in access.ROLE_PERMISSIONS.items()} == {
        "admin": sorted(access.ALL_PERMISSIONS),
        "analyst": ["alerts:read", "history:read", "incidents:read", "incidents:write", "kibana:view", "logs:export", "logs:read",
                    "ml:read", "reports:generate", "reports:read", "rules:read", "stats:read", "uploads:read", "uploads:write"],
        "auditor": ["alerts:read", "history:read", "incidents:read", "kibana:view", "logs:export", "logs:read", "ml:read",
                    "reports:generate", "reports:read", "rules:read", "stats:read", "uploads:read"],
    }


def test_every_rule_is_a_known_permission_or_a_marker():
    allowed = access.ALL_PERMISSIONS | {access.PUBLIC, access.AUTHENTICATED}
    assert set(access.ENDPOINT_RULES.values()) <= allowed


def test_only_harmless_endpoints_are_public():
    public = {name for name, rule in access.ENDPOINT_RULES.items() if rule == access.PUBLIC}
    assert public == {"auth.login_page", "auth.login_submit", "auth.api_session", "auth.api_login",
                      "docs.swagger_ui", "docs.docs_alias", "docs.openapi_document", "health.health", "static"}


def test_roles_hold_only_known_permissions_and_admin_holds_all():
    for role in ROLES:
        assert access.ROLE_PERMISSIONS[role] <= access.ALL_PERMISSIONS
    assert access.ROLE_PERMISSIONS[ADMIN] == access.ALL_PERMISSIONS


def test_only_the_administrator_edits_alert_rules():
    assert [r for r in ROLES if access.allows(r, "rules:write")] == [ADMIN]
    assert access.allows(ANALYST, "rules:read") and access.allows(AUDITOR, "rules:read")


def test_the_auditor_changes_nothing():
    writes = {p for p in access.ROLE_PERMISSIONS[AUDITOR] if p.endswith(":write")}
    assert writes == set()
    assert access.allows(AUDITOR, "logs:read") and access.allows(AUDITOR, "logs:export")


def test_the_analyst_investigates_but_does_not_manage_rules():
    assert access.allows(ANALYST, "incidents:read") and access.allows(ANALYST, "incidents:write")
    assert not access.allows(ANALYST, "rules:write")


def test_an_export_is_never_open_to_a_role_that_cannot_read_the_same_data():
    for role in ROLES:
        if access.allows(role, access.ENDPOINT_RULES["logs.export_logs"]):
            assert access.allows(role, access.ENDPOINT_RULES["logs.search_logs"])
    # the page, the API and the single-event view of the same data demand the same permission
    assert access.ENDPOINT_RULES["pages.search"] == access.ENDPOINT_RULES["logs.search_logs"] == access.ENDPOINT_RULES["logs.get_one"]
    assert access.ENDPOINT_RULES["pages.search_history"] == access.ENDPOINT_RULES["logs.search_history"]
    assert access.ENDPOINT_RULES["pages.upload"] == access.ENDPOINT_RULES["files.list_files"]


def test_unknown_roles_and_missing_roles_hold_nothing():
    assert access.permissions_for("root") == frozenset() and access.permissions_for(None) == frozenset()
    assert not access.allows("root", "stats:read")


def test_there_is_no_live_event_subscription_yet():
    """Tripwire. SCRUM-32 asks to review live subscriptions; none exist. When Flask-SocketIO arrives, its connect handler must
    run the same sign-in and permission check (and this test must be replaced by one that proves it)."""
    create_app(Cfg)
    assert "flask_socketio" not in sys.modules


# ---- enforcement over HTTP --------------------------------------------------------------------------------------
GATES = {"read": "logs:read", "write": "rules:write", "open": access.PUBLIC, "any": access.AUTHENTICATED}
HTML = {"Accept": "text/html,application/xhtml+xml"}


@pytest.fixture
def gate(monkeypatch):
    """The real app plus four probe routes, one per kind of rule. (Alert-rule routes do not exist yet: `rules:write` probes
    what they must demand.)"""
    users = use_users(monkeypatch, FakeUsers())
    app = create_app(Cfg)
    for name, rule in GATES.items():
        monkeypatch.setitem(access.ENDPOINT_RULES, f"gate.{name}", rule)
        app.add_url_rule(f"/gate/{name}", endpoint=f"gate.{name}", view_func=lambda: ("ok", 200),
                         methods=["GET", "POST", "PUT"])
    app.add_url_rule("/gate/unlisted", endpoint="gate.unlisted", view_func=lambda: ("ok", 200))  # no rule on purpose
    return app, users, monkeypatch


def client_as(gate, role):
    app, users, monkeypatch = gate
    return signed_in(app.test_client(), monkeypatch, role, users=users)


@pytest.mark.parametrize("role", ROLES)
def test_a_read_permission_opens_the_probe_for_every_role_that_holds_it(gate, role):
    status = client_as(gate, role).get("/gate/read").status_code
    assert status == (200 if access.allows(role, "logs:read") else 403)


@pytest.mark.parametrize(("role", "expected"), [(ADMIN, 200), (ANALYST, 403), (AUDITOR, 403)])
def test_editing_a_rule_is_rejected_for_everyone_but_the_administrator_even_without_the_ui(gate, role, expected):
    client = client_as(gate, role)  # a direct PUT with a valid token: only the role can stop it
    response = client.put("/gate/write")
    assert response.status_code == expected
    if expected == 403:
        assert response.get_json() == {"error": "Forbidden", "detail": "Your role does not allow this action"}


@pytest.mark.parametrize("method", ["get", "post", "put"])
def test_anonymous_requests_to_protected_endpoints_get_401_json(gate, method):
    app = gate[0]
    for name in ("read", "write", "any"):
        response = getattr(app.test_client(), method)(f"/gate/{name}")
        assert response.status_code == 401, (method, name)
        assert response.get_json() == {"error": "Unauthorized", "detail": "Sign in required"}


def test_an_anonymous_browser_is_sent_to_the_sign_in_page_and_returns_afterwards(gate):
    response = gate[0].test_client().get("/gate/read?x=1&y=2", headers=HTML)
    assert response.status_code == 302 and response.headers["Location"] == "/login?next=/gate/read%3Fx%3D1%26y%3D2"


def test_a_browser_refused_for_its_role_sees_a_403_page_not_json(gate):
    response = client_as(gate, ANALYST).get("/gate/write", headers=HTML)
    assert response.status_code == 403 and "text/html" in response.content_type
    assert "Accès refusé" in response.get_data(as_text=True)


def test_the_public_probe_needs_no_session(gate):
    assert gate[0].test_client().get("/gate/open").status_code == 200


def test_an_endpoint_nobody_classified_is_refused_to_everyone_including_the_administrator(gate):
    assert client_as(gate, ADMIN).get("/gate/unlisted").status_code == 403
    assert gate[0].test_client().get("/gate/unlisted").status_code == 403


def test_narrowing_a_role_closes_the_matching_real_endpoints(world):
    """Exports follow `logs:export` and reading follows `logs:read`: remove one and exactly its endpoints close."""
    app, users, monkeypatch = world
    monkeypatch.setitem(access.ROLE_PERMISSIONS, ANALYST, access.ROLE_PERMISSIONS[ANALYST] - {"logs:export"})
    client = signed_in(app.test_client(), monkeypatch, ANALYST, users=users)
    assert client.get("/api/v1/logs").status_code == 200
    assert client.get("/api/v1/logs/export").status_code == 403
    monkeypatch.setitem(access.ROLE_PERMISSIONS, ANALYST, frozenset({"stats:read"}))
    assert client.get("/api/v1/logs").status_code == 403 and client.get("/search", headers=HTML).status_code == 403
    assert client.get("/api/v1/logs/abc").status_code == 403 and client.get("/api/v1/stats").status_code != 403


def test_a_user_with_any_role_may_open_an_authenticated_only_endpoint(gate):
    for role in ROLES:
        assert client_as(gate, role).get("/gate/any").status_code == 200


def test_a_missing_route_is_a_plain_404_not_a_leak(gate):
    assert gate[0].test_client().get("/nope").status_code == 404


# ---- the real routes, by role -----------------------------------------------------------------------------------
@pytest.fixture
def world(monkeypatch):
    fes = FakeSearchES()
    fes.hits = [hit(1)]
    monkeypatch.setattr(search_mod, "es", lambda: fes)
    monkeypatch.setattr(search_mod, "mongo", lambda: {"search_history": FakeHistory()})
    users = use_users(monkeypatch, FakeUsers())
    return create_app(Cfg), users, monkeypatch


@pytest.mark.parametrize("path", ["/api/v1/logs", "/api/v1/logs/export", "/api/v1/logs/abc", "/api/v1/search-history",
                                  "/api/v1/stats", "/api/v1/files", "/api/v1/files/" + "a" * 32])
def test_anonymous_cannot_read_any_protected_api(world, path):
    response = world[0].test_client().get(path)
    assert response.status_code == 401 and response.get_json()["error"] == "Unauthorized"


@pytest.mark.parametrize("path", ["/", "/upload", "/search", "/history", "/kibana", "/incidents", "/incidents/x"])
def test_anonymous_cannot_open_any_page(world, path):
    response = world[0].test_client().get(path, headers=HTML)
    assert response.status_code == 302 and response.headers["Location"].startswith("/login")


@pytest.mark.parametrize("path", ["/api/v1/files/validate", "/api/v1/files"])
def test_anonymous_cannot_write(world, path):
    assert world[0].test_client().post(path).status_code == 401


@pytest.mark.parametrize("path", ["/api/v1/files/validate", "/api/v1/files"])
def test_an_auditor_cannot_import_files_even_with_a_valid_session_and_token(world, path):
    app, users, monkeypatch = world
    client = signed_in(app.test_client(), monkeypatch, AUDITOR, users=users)
    response = client.post(path)
    assert response.status_code == 403 and response.get_json()["error"] == "Forbidden"


def test_an_auditor_reads_and_exports_logs_like_the_page_allows(world):
    app, users, monkeypatch = world
    client = signed_in(app.test_client(), monkeypatch, AUDITOR, users=users)
    assert client.get("/api/v1/logs").status_code == 200
    export = client.get("/api/v1/logs/export")
    assert export.status_code == 200 and export.mimetype == "text/csv"
    assert client.get("/search", headers=HTML).status_code == 200


def test_the_upload_page_offers_the_form_to_an_analyst_but_not_to_an_auditor(world):
    app, users, monkeypatch = world
    analyst = signed_in(app.test_client(), monkeypatch, ANALYST, users=users)
    auditor = signed_in(app.test_client(), monkeypatch, AUDITOR, users=users)
    assert 'id="upload-button"' in analyst.get("/upload", headers=HTML).get_data(as_text=True)
    page = auditor.get("/upload", headers=HTML)
    assert page.status_code == 200 and 'id="upload-button"' not in page.get_data(as_text=True)


def test_the_menu_lists_only_pages_the_user_may_open(world):
    app, users, monkeypatch = world
    html = signed_in(app.test_client(), monkeypatch, AUDITOR, users=users).get("/search", headers=HTML).get_data(as_text=True)
    assert 'href="/incidents"' in html and 'href="/kibana"' in html
    # nothing is hidden from this role today; the menu helper must still be driven by the policy
    monkeypatch.setitem(access.ENDPOINT_RULES, "pages.kibana", "rules:write")
    html = signed_in(app.test_client(), monkeypatch, AUDITOR, users=users, username="other").get("/search", headers=HTML).get_data(as_text=True)
    assert 'href="/kibana"' not in html and 'href="/incidents"' in html


def test_the_documentation_and_the_sign_in_page_stay_open(world):
    client = world[0].test_client()
    assert client.get("/apidocs").status_code == 200
    assert client.get("/api/openapi.json").status_code == 200
    assert client.get("/login").status_code == 200
