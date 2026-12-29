"""ML monitoring over HTTP: access by role, input validation, drill-down and failure mapping."""
from datetime import UTC, datetime, timedelta

import pytest
from fakes import FakeUsers, signed_in, use_users
from pymongo.errors import PyMongoError

from app import create_app
from app.config import Config
from app.services import ml_monitor

HTML = {"Accept": "text/html"}
BASE = datetime.now(UTC).replace(second=0, microsecond=0) - timedelta(minutes=30)
BASE = BASE.replace(minute=BASE.minute - BASE.minute % 5)


class Cfg(Config):
    TESTING = True


@pytest.fixture
def world(mongo_db, monkeypatch):
    users = use_users(monkeypatch, FakeUsers())
    app = create_app(Cfg)
    mongo_db["ml_model"].insert_one({"_id": "m", "model_version": "isolation-forest-auth-v1", "threshold": -0.75, "loaded_at": BASE,
                                     "features": list(ml_monitor.FEATURES), "training": {"windows": 10, "feature_stats": {
                                         k: {"mean": 1.0, "std": 0.5, "p95": 2.0} for k in ml_monitor.FEATURES}}})
    for i, minutes in enumerate((0, 5, 10)):
        start = BASE + timedelta(minutes=minutes)
        mongo_db["ml_shadow_scores"].insert_one({"_id": f"s{i}", "source_ip": "203.0.113.9", "window_start": start, "window_end": start + timedelta(minutes=5),
                                                 "score": -0.9 if minutes == 5 else -0.4, "flagged": minutes == 5, "features": [6, 6, 1.0, 1] if minutes == 5 else [1, 0, 0.0, 1],
                                                 "threshold": -0.75})

    def client(role):
        return signed_in(app.test_client(), monkeypatch, role, username=f"{role}-1", users=users)

    return client, mongo_db, app


@pytest.mark.parametrize("role", ["admin", "analyst", "auditor"])
def test_every_role_can_open_the_page_and_read_the_data(world, role):
    client = world[0](role)
    assert client.get("/ml", headers=HTML).status_code == 200
    body = client.get("/api/v1/ml/overview?hours=6").get_json()
    assert body["kpis"]["windows"] == 3 and body["kpis"]["flagged"] == 1 and body["range_hours"] == 6


def test_anonymous_callers_are_refused(world):
    anonymous = world[2].test_client()
    assert anonymous.get("/api/v1/ml/overview").status_code == 401 and anonymous.get("/api/v1/ml/window?ip=x&start=y").status_code == 401
    assert anonymous.get("/ml", headers=HTML).status_code == 302


def test_the_page_has_the_charts_and_the_menu_entry(world):
    html = world[0]("auditor").get("/ml", headers=HTML).get_data(as_text=True)
    for needle in ('id="chart-timeline"', 'id="chart-hist"', 'id="chart-drift"', 'id="agreement"', 'id="top"', 'href="/ml"', "ml.js", "mode observation"):
        assert needle in html, needle


@pytest.mark.parametrize("query", ["hours=0", "hours=169", "hours=abc", "hours=-1"])
def test_an_invalid_period_is_a_400_with_the_standard_error(world, query):
    response = world[0]("analyst").get(f"/api/v1/ml/overview?{query}")
    assert response.status_code == 400 and response.get_json()["error"] == "Bad Request"


def test_the_drill_down_returns_the_window_with_context(world):
    start = (BASE + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    out = world[0]("analyst").get(f"/api/v1/ml/window?ip=203.0.113.9&start={start}").get_json()
    assert out["flagged"] and out["score"] == -0.9 and len(out["context"]) == 3 and out["causes"]
    assert out["deviations"]["total_logins"]["z"] == 10.0


@pytest.mark.parametrize("query", ["", "ip=x", "start=2026-12-09T12:00:00Z", "ip=x&start=not-a-date", "ip=x&start=2026-12-09T12:00:00",
                                   "ip=&start=2026-12-09T12:00:00Z", f"ip={'x' * 65}&start=2026-12-09T12:00:00Z"])
def test_a_bad_drill_down_request_is_a_400(world, query):
    assert world[0]("analyst").get(f"/api/v1/ml/window?{query}").status_code == 400


def test_an_unknown_window_is_a_400_not_a_crash(world):
    assert world[0]("analyst").get("/api/v1/ml/window?ip=203.0.113.9&start=2020-01-01T00:00:00Z").status_code == 400


def test_a_mongo_outage_is_a_503(world, monkeypatch):
    class Broken:
        def __getitem__(self, _):
            raise PyMongoError("down")
    monkeypatch.setattr(ml_monitor, "mongo", lambda: Broken())
    client = world[0]("analyst")
    assert client.get("/api/v1/ml/overview").status_code == 503
    assert client.get("/api/v1/ml/window?ip=a&start=2026-12-09T12:00:00Z").status_code == 503


def test_a_fresh_install_with_no_scorer_says_the_model_is_down(world):
    client, db, _ = world
    db["ml_model"].delete_many({})
    db["ml_shadow_scores"].delete_many({})
    body = client("analyst").get("/api/v1/ml/overview").get_json()
    assert body["verdict"]["status"] == "down" and body["model"] is None
