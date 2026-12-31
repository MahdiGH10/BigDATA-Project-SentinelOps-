"""Alert pages and API over HTTP: who may call what, CSRF, error mapping, and the incident page actions (SCRUM-41, Module G)."""
import re
from datetime import UTC, datetime, timedelta

import pytest
from fakes import FakeUsers, signed_in, use_users
from worker_modules import load

from app import create_app
from app.config import Config
from app.routes import pages

HTML = {"Accept": "text/html"}
IID = "failed-logins-per-ip:300:1796817600:203.0.113.7"


class Cfg(Config):
    TESTING = True


class NoEvidenceES:
    def search(self, **_):
        return {"hits": {"hits": []}}


@pytest.fixture
def world(mongo_db, monkeypatch):
    monkeypatch.setattr(pages, "es", lambda: NoEvidenceES())
    users = use_users(monkeypatch, FakeUsers())
    app = create_app(Cfg)
    now = datetime.now(UTC)
    mongo_db["incidents"].insert_one({"_id": IID, "rule": "failed-logins-per-ip", "severity": "medium", "status": "open", "source_ip": "203.0.113.7",
                                      "created_at": now - timedelta(minutes=2), "window_start": now, "window_end": now, "event_ids": ["e1"], "simulated": True})

    def client(role, name=None):
        return signed_in(app.test_client(), monkeypatch, role, username=name or f"{role}-1", users=users)

    return client, mongo_db, app


def post(client, path, body=None):
    return client.post(path, json=body if body is not None else {})


# ---- permissions ----------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("role", ["admin", "analyst", "auditor"])
def test_every_role_reads_the_alert_pages_and_data(world, role):
    client = world[0](role)
    assert client.get("/alerts", headers=HTML).status_code == 200
    for path in ("/api/v1/alerts/health", "/api/v1/alerts/stats", "/api/v1/alerts/notifications", "/api/v1/incidents", f"/api/v1/incidents/{IID}"):
        assert client.get(path).status_code == 200, path


@pytest.mark.parametrize(("role", "allowed"), [("admin", True), ("analyst", True), ("auditor", False)])
def test_only_roles_that_work_incidents_can_change_them(world, role, allowed):
    client = world[0](role)
    expected = 200 if allowed else 403
    assert post(client, f"/api/v1/incidents/{IID}/comments", {"text": "hello"}).status_code == expected
    assert post(client, f"/api/v1/incidents/{IID}/acknowledge").status_code == expected
    assert post(client, f"/api/v1/incidents/{IID}/resolve", {"note": "n"}).status_code == expected


def test_an_auditor_changes_nothing_at_all(world):
    client, db, _ = world
    auditor = client("auditor")
    for path, body in ((f"/api/v1/incidents/{IID}/acknowledge", {}), (f"/api/v1/incidents/{IID}/resolve", {"note": "x"}),
                       (f"/api/v1/incidents/{IID}/comments", {"text": "x"})):
        assert post(auditor, path, body).status_code == 403
    doc = db["incidents"].find_one({"_id": IID})
    assert doc["status"] == "open" and "timeline" not in doc


@pytest.mark.parametrize(("role", "expected"), [("admin", 409), ("analyst", 403), ("auditor", 403)])
def test_only_the_administrator_may_send_a_test_notification(world, role, expected):
    # 409 for the admin: nothing is running in this test, so the request is understood and refused for that reason
    assert post(world[0](role), "/api/v1/alerts/notifications/test", {"channel": "email"}).status_code == expected


def test_anonymous_callers_get_401_everywhere(world):
    anonymous = world[2].test_client()
    for path in ("/api/v1/alerts/health", "/api/v1/alerts/stats", "/api/v1/alerts/notifications", "/api/v1/incidents", f"/api/v1/incidents/{IID}"):
        assert anonymous.get(path).status_code == 401, path
    assert anonymous.post(f"/api/v1/incidents/{IID}/acknowledge").status_code == 401
    assert anonymous.get("/alerts", headers=HTML).status_code == 302


def test_writes_without_the_csrf_token_are_refused_even_for_an_analyst(world):
    analyst = world[0]("analyst")
    del analyst.environ_base["HTTP_X_CSRF_TOKEN"]
    response = post(analyst, f"/api/v1/incidents/{IID}/acknowledge")
    assert response.status_code == 403 and response.get_json()["detail"] == "CSRF token missing or invalid"


# ---- the incident workflow over HTTP ----------------------------------------------------------------------------------
def test_acknowledge_then_resolve_with_a_comment_records_who_did_what(world):
    client, db, _ = world
    analyst = client("analyst", "ana")
    assert post(analyst, f"/api/v1/incidents/{IID}/acknowledge").get_json()["status"] == "acknowledged"
    assert post(analyst, f"/api/v1/incidents/{IID}/comments", {"text": "checking the source"}).status_code == 200
    out = post(client("admin", "boss"), f"/api/v1/incidents/{IID}/resolve", {"note": "blocked upstream"}).get_json()
    assert out["status"] == "resolved" and out["resolution"] == "blocked upstream"
    assert [(e["type"], e["username"]) for e in out["timeline"]] == [("acknowledged", "ana"), ("comment", "ana"), ("resolved", "boss")]
    stored = db["incidents"].find_one({"_id": IID})
    assert stored["acknowledged_by"] == analyst.user["_id"].__str__() and stored["resolved_by_name"] == "boss"


def test_the_error_statuses_are_the_conventional_ones_with_the_standard_json(world):
    analyst = world[0]("analyst")
    post(analyst, f"/api/v1/incidents/{IID}/acknowledge")
    again = post(analyst, f"/api/v1/incidents/{IID}/acknowledge")
    assert again.status_code == 409 and again.get_json() == {"error": "Conflict", "detail": "The incident is already acknowledged"}
    missing = post(analyst, "/api/v1/incidents/nope/acknowledge")
    assert missing.status_code == 404 and missing.get_json()["error"] == "Not Found"
    assert post(analyst, f"/api/v1/incidents/{IID}/comments", {"text": "   "}).status_code == 400
    assert post(analyst, f"/api/v1/incidents/{IID}/comments", {"text": "x" * 2001}).status_code == 400
    assert analyst.post(f"/api/v1/incidents/{IID}/comments", data="not json", content_type="text/plain").status_code == 400
    assert analyst.get("/api/v1/incidents/nope").status_code == 404


def test_the_incident_list_filters_and_validates(world):
    client, db, _ = world
    analyst = client("analyst")
    assert [i["id"] for i in analyst.get("/api/v1/incidents?status=open").get_json()["items"]] == [IID]
    assert analyst.get("/api/v1/incidents?status=resolved").get_json()["items"] == []
    for query in ("status=bogus", "severity=bogus", "limit=0", "limit=201", "limit=abc"):
        assert analyst.get(f"/api/v1/incidents?{query}").status_code == 400, query


def test_stats_validate_the_window(world):
    analyst = world[0]("analyst")
    assert analyst.get("/api/v1/alerts/stats?days=7").get_json()["window_days"] == 7
    for query in ("days=0", "days=91", "days=x"):
        assert analyst.get(f"/api/v1/alerts/stats?{query}").status_code == 400, query


def test_notification_list_and_lookup_validate_input(world):
    analyst = world[0]("analyst")
    for query in ("limit=0", "limit=101", "limit=x"):
        assert analyst.get(f"/api/v1/alerts/notifications?{query}").status_code == 400, query
    assert analyst.get("/api/v1/alerts/notifications/unknown").status_code == 404


def test_an_admin_test_goes_end_to_end_through_the_real_notifier_code(world):
    client, db, _ = world
    notify, status = load("notify"), load("status")
    settings = notify.Settings.from_env({"NOTIFY_SMTP_HOST": "s.example", "NOTIFY_SMTP_TO": "a@b.c"})
    status.Heartbeat(db, "alert-notifier").beat({"channels": settings.public_summary()}, now=datetime.now(UTC), force=True)
    admin = client("admin")
    started = post(admin, "/api/v1/alerts/notifications/test", {"channel": "email"})
    assert started.status_code == 202 and started.get_json()["status"] == "pending"

    class Ok:
        def send(self, incident, *, test=False, delivery_id):
            pass

    notify.deliver_due(db, settings, {"email": Ok()}, datetime.now(UTC))
    assert admin.get(f"/api/v1/alerts/notifications/{started.get_json()['id']}").get_json()["status"] == "sent"
    assert post(admin, "/api/v1/alerts/notifications/test", {"channel": "webhook"}).status_code == 409
    assert post(admin, "/api/v1/alerts/notifications/test", {"channel": "sms"}).status_code == 400
    assert post(admin, "/api/v1/alerts/notifications/test", {}).status_code == 400


def test_the_summary_for_the_header_badge_is_small_and_names_the_problems(world):
    data = world[0]("auditor").get("/api/v1/alerts/health?summary=1").get_json()
    assert set(data) == {"overall", "open_incidents", "problems"}
    assert data["overall"] == "fail" and data["open_incidents"] == 1 and "Worker de détection" in data["problems"]


def test_health_reports_unavailable_when_mongo_is_down(world, monkeypatch):
    from pymongo.errors import PyMongoError

    class Broken:
        def __getitem__(self, _):
            raise PyMongoError("down")
    from app.services import alerts
    monkeypatch.setattr(alerts, "mongo", lambda: Broken())
    response = world[0]("analyst").get("/api/v1/alerts/health")
    assert response.status_code == 503 and response.get_json()["error"] == "Service Unavailable"


# ---- the pages -------------------------------------------------------------------------------------------------------
def test_every_signed_in_page_carries_the_alert_badge_and_the_menu_entry(world):
    html = world[0]("auditor").get("/alerts", headers=HTML).get_data(as_text=True)
    assert 'id="alert-indicator"' in html and 'href="/alerts"' in html and "alerts.js" in html


def test_the_sign_in_page_has_no_alert_badge(world):
    assert 'id="alert-indicator"' not in world[2].test_client().get("/login").get_data(as_text=True)


def test_only_the_admin_sees_the_test_buttons_hint(world):
    client = world[0]
    assert 'id="test-hint"' in client("admin").get("/alerts", headers=HTML).get_data(as_text=True)
    assert 'id="test-hint"' not in client("analyst").get("/alerts", headers=HTML).get_data(as_text=True)


def test_the_incident_page_offers_actions_to_analysts_but_not_to_auditors(world):
    client = world[0]
    analyst_page = client("analyst").get(f"/incidents/{IID}", headers=HTML).get_data(as_text=True)
    auditor_page = client("auditor").get(f"/incidents/{IID}", headers=HTML).get_data(as_text=True)
    assert 'data-action="acknowledge"' in analyst_page and 'data-action="resolve"' in analyst_page and "incident_actions.js" in analyst_page
    assert 'id="incident-actions"' not in auditor_page and "data-action" not in auditor_page


def test_the_actions_shown_follow_the_state(world):
    client, _, _ = world
    analyst = client("analyst")
    post(analyst, f"/api/v1/incidents/{IID}/acknowledge")
    acked = analyst.get(f"/incidents/{IID}", headers=HTML).get_data(as_text=True)
    assert 'data-action="acknowledge"' not in acked and 'data-action="resolve"' in acked and "Pris en charge" in acked
    post(analyst, f"/api/v1/incidents/{IID}/resolve", {"note": "ok"})
    done = analyst.get(f"/incidents/{IID}", headers=HTML).get_data(as_text=True)
    assert 'data-action="resolve"' not in done and 'data-action="comment"' in done and "Résolu" in done


def test_a_malicious_comment_is_shown_as_text_never_as_markup(world):
    analyst = world[0]("analyst")
    payload = '<script>alert(1)</script><img src=x onerror=alert(2)>'
    post(analyst, f"/api/v1/incidents/{IID}/comments", {"text": payload})
    html = analyst.get(f"/incidents/{IID}", headers=HTML).get_data(as_text=True)
    assert "<script>alert(1)" not in html and "<img src=x" not in html and "&lt;script&gt;" in html


def test_incident_times_are_readable_utc_without_microseconds(world):
    analyst = world[0]("analyst")
    post(analyst, f"/api/v1/incidents/{IID}/comments", {"text": "x"})
    html = analyst.get(f"/incidents/{IID}", headers=HTML).get_data(as_text=True)
    assert re.search(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d UTC", html) and not re.search(r"\d\d:\d\d:\d\d\.\d+", html)


def test_the_incident_list_page_shows_the_new_states(world):
    client, db, _ = world
    analyst = client("analyst")
    post(analyst, f"/api/v1/incidents/{IID}/acknowledge")
    assert "Pris en charge" in analyst.get("/incidents", headers=HTML).get_data(as_text=True)
