"""Is alerting working? (Module G) The checks, the capability list, and the contract with the worker that feeds them."""
from datetime import UTC, datetime, timedelta

import pytest
from worker_modules import load

from app.services import alerts, incidents

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
CHANNELS_BOTH = {"cooldown_s": 900, "email": {"configured": True, "target": "mailpit:1025"},
                 "webhook": {"configured": True, "format": "generic", "target": "sink:9000"}}


def beat(age_s, **details):
    return {"heartbeat_at": NOW - timedelta(seconds=age_s), "details": details}


def detector(age_s=5, **extra):
    base = {"rules": ["failed-logins-per-ip", "login-from-disallowed-country"], "consumer_lag": 0,
            "last_event_at": NOW - timedelta(seconds=20), "events_processed": 100}
    return beat(age_s, **{**base, **extra})


def notifier(age_s=5, channels=CHANNELS_BOTH):
    return beat(age_s, channels=channels, queue={"last_24h": {}, "oldest_pending_s": 0})


def run(services=None, notifications=None, counts=None):
    services = {"auth-detector": detector(), "alert-notifier": notifier()} if services is None else services
    checks = alerts.evaluate(services, notifications or {"last_24h": {"sent": 3}, "oldest_pending_s": 0}, counts or {"open": 0, "overdue": 0}, NOW)
    return {c["id"]: c for c in checks}


class TestHeartbeats:
    @pytest.mark.parametrize(("age", "expected"), [(0, "ok"), (30, "ok"), (31, "warn"), (90, "warn"), (91, "fail"), (3600, "fail")])
    def test_boundaries(self, age, expected):
        assert alerts.heartbeat_state(beat(age), NOW) == (expected, age)

    def test_a_service_that_never_reported_is_failed_not_unknown(self):
        assert alerts.heartbeat_state(None, NOW) == ("fail", None)
        assert alerts.heartbeat_state({"details": {}}, NOW) == ("fail", None)

    def test_naive_driver_datetimes_are_read_as_utc(self):
        doc = {"heartbeat_at": datetime(2026, 12, 9, 11, 59, 50)}
        assert alerts.heartbeat_state(doc, NOW) == ("ok", 10)

    def test_a_heartbeat_from_the_future_is_age_zero_not_negative(self):
        assert alerts.heartbeat_state(beat(-20), NOW) == ("ok", 0)


class TestChecks:
    def test_a_healthy_pipeline_is_green_everywhere(self):
        checks = run()
        assert {c["status"] for c in checks.values()} == {"ok"}
        assert alerts.overall(list(checks.values())) == "ok"

    def test_without_any_heartbeat_everything_is_failed_or_unknown_and_says_how_to_start_it(self):
        checks = run(services={})
        assert checks["detector"]["status"] == "fail" and "compose/detection.yml" in checks["detector"]["detail"]
        assert checks["notifier"]["status"] == "fail" and "compose/alerting.yml" in checks["notifier"]["detail"]
        assert checks["kafka_lag"]["status"] == "off" and checks["event_flow"]["status"] == "off" and checks["channels"]["status"] == "off"
        assert checks["rules"]["status"] == "off", "an unreachable worker does not prove that no rule exists"
        assert alerts.overall(list(checks.values())) == "fail"

    def test_a_stopped_detector_is_reported_with_how_long_it_has_been_silent(self):
        checks = run(services={"auth-detector": detector(age_s=600), "alert-notifier": notifier()})
        assert checks["detector"]["status"] == "fail" and "600 s" in checks["detector"]["detail"]
        assert checks["kafka_lag"]["status"] == "off", "a stale lag figure must not be shown as if it were current"

    @pytest.mark.parametrize(("lag", "expected"), [(0, "ok"), (100, "ok"), (101, "warn"), (1000, "warn"), (1001, "fail")])
    def test_kafka_lag_thresholds(self, lag, expected):
        assert run({"auth-detector": detector(consumer_lag=lag), "alert-notifier": notifier()})["kafka_lag"]["status"] == expected

    def test_unknown_lag_is_a_warning(self):
        assert run({"auth-detector": detector(consumer_lag=None), "alert-notifier": notifier()})["kafka_lag"]["status"] == "warn"

    def test_a_silent_upstream_is_a_warning_with_the_idle_time(self):
        checks = run({"auth-detector": detector(last_event_at=NOW - timedelta(minutes=45)), "alert-notifier": notifier()})
        assert checks["event_flow"]["status"] == "warn" and "45 min" in checks["event_flow"]["detail"]
        never = run({"auth-detector": detector(last_event_at=None), "alert-notifier": notifier()})
        assert never["event_flow"]["status"] == "warn"

    def test_no_rules_means_nothing_can_trigger(self):
        assert run({"auth-detector": detector(rules=[]), "alert-notifier": notifier()})["rules"]["status"] == "fail"

    def test_no_configured_channel_is_a_failure_because_nobody_is_told(self):
        none = {"cooldown_s": 900, "email": {"configured": False}, "webhook": {"configured": False}}
        checks = run({"auth-detector": detector(), "alert-notifier": notifier(channels=none)}, notifications={"last_24h": {}, "oldest_pending_s": 0})
        assert checks["channels"]["status"] == "fail" and "NOTIFY_SMTP_HOST" in checks["channels"]["detail"]
        assert checks["delivery"]["status"] == "off"

    def test_one_channel_is_enough_and_is_named(self):
        only_email = {"cooldown_s": 900, "email": {"configured": True}, "webhook": {"configured": False}}
        checks = run({"auth-detector": detector(), "alert-notifier": notifier(channels=only_email)})
        assert checks["channels"]["status"] == "ok" and checks["channels"]["active"] == ["email"]
        assert "e-mail" in checks["channels"]["detail"] and "webhook" not in checks["channels"]["detail"]
        both = run()["channels"]["detail"]
        assert "mailpit:1025" in both and "sink:9000" in both, "the page must say where messages really go"

    def test_delivery_states(self):
        ok = run(notifications={"last_24h": {"sent": 4}, "oldest_pending_s": 0})["delivery"]
        failed = run(notifications={"last_24h": {"sent": 4, "failed": 2}, "oldest_pending_s": 0})["delivery"]
        stuck = run(notifications={"last_24h": {"pending": 1}, "oldest_pending_s": 301})["delivery"]
        edge = run(notifications={"last_24h": {"pending": 1}, "oldest_pending_s": 300})["delivery"]
        quiet = run(notifications={"last_24h": {}, "oldest_pending_s": 0})["delivery"]
        assert (ok["status"], failed["status"], stuck["status"], edge["status"], quiet["status"]) == ("ok", "warn", "fail", "ok", "ok")
        assert "2 notification(s) abandonnée(s)" in failed["detail"] and "5 min" in stuck["detail"]

    def test_unacknowledged_incidents_past_the_sla_are_a_warning(self):
        late = run(counts={"open": 3, "overdue": 2})["response"]
        assert late["status"] == "warn" and "2 incident(s)" in late["detail"] and "15 min" in late["detail"]
        assert run(counts={"open": 3, "overdue": 0})["response"]["status"] == "ok"

    def test_overall_is_the_worst_check(self):
        mixed = [alerts.check("a", "A", "ok", ""), alerts.check("b", "B", "warn", ""), alerts.check("c", "C", "off", "")]
        assert alerts.overall(mixed) == "warn"
        assert alerts.overall(mixed + [alerts.check("d", "D", "fail", "")]) == "fail"
        assert alerts.overall([alerts.check("c", "C", "off", "")]) == "off"
        assert alerts.overall([]) == "off"


class TestCapabilityList:
    def test_counts_add_up_and_use_only_known_states(self):
        data = alerts.checklist()
        assert data["total"] == len(data["items"]) == sum(data["counts"].values())
        assert {i["status"] for i in data["items"]} <= {"done", "partial", "missing"}

    def test_the_list_is_honest_about_what_does_not_exist_yet(self):
        by_name = {i["requirement"]: i["status"] for i in alerts.checklist()["items"]}
        assert by_name["Interface de création de règles (nom, condition, fenêtre, gravité)"] == "missing"
        assert by_name["Niveaux d'escalade selon le délai (15 min, 1 h)"] == "missing"
        assert by_name["Alerte déclenchée par une anomalie ML"] == "missing"
        assert by_name["Webhook Slack, Discord, Microsoft Teams"] == "done"

    def test_todo_lists_broken_things_first_then_missing_features(self):
        checks = list(run(services={}).values())
        todo = alerts.missing_summary(checks, alerts.checklist())
        kinds = [t["kind"] for t in todo]
        assert kinds == sorted(kinds, key=lambda k: k != "runtime"), "runtime problems must come before missing capabilities"
        assert todo[0]["severity"] == "fail" and any("Escalade" in t["text"] or "escalade" in t["text"] for t in todo)
        assert not [t for t in todo if t["kind"] == "runtime" and t["severity"] not in ("fail", "warn")]

    def test_a_perfect_runtime_still_lists_what_is_missing(self):
        todo = alerts.missing_summary(list(run().values()), alerts.checklist())
        assert todo and {t["kind"] for t in todo} == {"capability"}


@pytest.mark.mongo
class TestAgainstWhatTheWorkerReallyWrites:
    """The web app must understand the documents the worker produces: the real worker code writes them here."""

    def test_the_real_heartbeats_make_every_check_green(self, mongo_db):
        status, notify = load("status"), load("notify")
        settings = notify.Settings.from_env({"NOTIFY_SMTP_HOST": "smtp.example", "NOTIFY_SMTP_TO": "a@b.c", "NOTIFY_WEBHOOK_URL": "http://h.example/x"})
        now = datetime.now(UTC)
        status.Heartbeat(mongo_db, "auth-detector").beat({"rules": ["failed-logins-per-ip"], "consumer_lag": 3, "last_event_at": now,
                                                          "events_processed": 9, "incidents_recorded": 0}, now=now, force=True)
        status.Heartbeat(mongo_db, "alert-notifier").beat({"channels": settings.public_summary(), "queue": notify.queue_stats(mongo_db, now),
                                                           "since_start": {}}, now=now, force=True)
        health = alerts.health(now)
        assert health["overall"] == "ok", [c for c in health["checks"] if c["status"] != "ok"]
        assert health["channels"]["email"]["configured"] is True

    def test_real_notification_rows_are_counted_and_the_success_rate_is_derived(self, mongo_db):
        notify = load("notify")
        now = datetime.now(UTC)
        settings = notify.Settings.from_env({"NOTIFY_SMTP_HOST": "s.example", "NOTIFY_SMTP_TO": "a@b.c", "NOTIFY_COOLDOWN_SECONDS": "0"})
        for n in range(4):
            mongo_db["incidents"].insert_one({"_id": f"r:{n}", "rule": "r", "severity": "low", "source_ip": f"198.51.100.{n}", "created_at": now,
                                              "window_start": now, "window_end": now, "event_ids": [], "status": "open"})
        notify.enqueue_missing(mongo_db, settings, now)
        mongo_db["notifications"].update_many({"incident_id": {"$in": ["r:0", "r:1", "r:2"]}}, {"$set": {"status": "sent"}})
        mongo_db["notifications"].update_one({"incident_id": "r:3"}, {"$set": {"status": "failed"}})
        data = alerts.health(now)["notifications"]
        assert data["last_24h"] == {"sent": 3, "failed": 1} and data["success_rate"] == 0.75

    def test_test_notifications_never_count_against_the_success_rate(self, mongo_db):
        notify = load("notify")
        now = datetime.now(UTC)
        settings = notify.Settings.from_env({"NOTIFY_SMTP_HOST": "s.example", "NOTIFY_SMTP_TO": "a@b.c"})
        notify.enqueue_test(mongo_db, settings, "email", "alice", now)
        mongo_db["notifications"].update_one({}, {"$set": {"status": "failed"}})
        assert alerts.health(now)["notifications"]["last_24h"] == {}

    def test_a_stuck_queue_is_noticed(self, mongo_db):
        notify = load("notify")
        now = datetime.now(UTC)
        settings = notify.Settings.from_env({"NOTIFY_SMTP_HOST": "s.example", "NOTIFY_SMTP_TO": "a@b.c"})
        mongo_db["incidents"].insert_one({"_id": "r:1", "rule": "r", "severity": "low", "source_ip": "198.51.100.1", "created_at": now - timedelta(minutes=20),
                                          "window_start": now, "window_end": now, "event_ids": [], "status": "open"})
        notify.enqueue_missing(mongo_db, settings, now - timedelta(minutes=20))
        checks = {c["id"]: c for c in alerts.health(now)["checks"]}
        assert checks["delivery"]["status"] == "fail" and checks["response"]["status"] == "warn"

    def test_the_test_notification_row_has_exactly_the_shape_the_worker_creates(self, mongo_db):
        notify = load("notify")
        now = datetime.now(UTC)
        settings = notify.Settings.from_env({"NOTIFY_SMTP_HOST": "s.example", "NOTIFY_SMTP_TO": "a@b.c"})
        worker_id = notify.enqueue_test(mongo_db, settings, "email", "alice", now)
        worker_row = mongo_db["notifications"].find_one({"_id": worker_id})
        web_row = alerts.build_test_row(worker_id, "email", "alice", now)
        assert set(web_row) == set(worker_row)
        assert {k: type(v) for k, v in web_row.items() if k != "_id"} == {k: type(v) for k, v in worker_row.items() if k != "_id"}
        assert {k: v for k, v in web_row.items() if k not in ("created_at", "next_attempt_at", "incident_created_at", "expires_at")} == \
            {k: v for k, v in worker_row.items() if k not in ("created_at", "next_attempt_at", "incident_created_at", "expires_at")}

    def test_a_requested_test_is_delivered_by_the_real_notifier_and_the_web_app_sees_it_sent(self, mongo_db):
        notify, status = load("notify"), load("status")
        now = datetime.now(UTC)
        settings = notify.Settings.from_env({"NOTIFY_SMTP_HOST": "s.example", "NOTIFY_SMTP_TO": "a@b.c"})
        status.Heartbeat(mongo_db, "alert-notifier").beat({"channels": settings.public_summary()}, now=now, force=True)
        row_id = alerts.request_test("email", "alice", now)

        class Ok:
            def send(self, incident, *, test=False, delivery_id):
                assert len(delivery_id) == 64
                self.test = test

        sender = Ok()
        assert notify.deliver_due(mongo_db, settings, {"email": sender}, now)["sent"] == 1 and sender.test is True
        assert alerts.get_notification(row_id)["status"] == "sent"

    def test_a_test_is_refused_when_the_notifier_is_down_or_the_channel_is_not_configured(self, mongo_db):
        status = load("status")
        now = datetime.now(UTC)
        with pytest.raises(incidents.Conflict, match="not running"):
            alerts.request_test("email", "alice", now)
        status.Heartbeat(mongo_db, "alert-notifier").beat({"channels": {"email": {"configured": True}, "webhook": {"configured": False}}}, now=now, force=True)
        with pytest.raises(incidents.Conflict, match="webhook channel is not configured"):
            alerts.request_test("webhook", "alice", now)
        with pytest.raises(incidents.IncidentError, match="must be one of"):
            alerts.request_test("sms", "alice", now)
        assert mongo_db["notifications"].count_documents({}) == 0

    def test_recent_notifications_are_listed_newest_first_with_a_public_shape(self, mongo_db):
        for n in range(3):
            mongo_db["notifications"].insert_one({"_id": f"n{n}", "incident_id": f"i{n}", "channel": "email", "rule": "r", "severity": "low",
                                                  "source_ip": "198.51.100.1", "status": "pending", "attempts": 1, "last_error": "smtp: timeout",
                                                  "created_at": NOW + timedelta(minutes=n), "next_attempt_at": NOW + timedelta(minutes=n + 1),
                                                  "lease_until": NOW, "expires_at": NOW})
        items = alerts.recent_notifications(2)
        assert [i["id"] for i in items] == ["n2", "n1"]
        assert "lease_until" not in items[0] and "expires_at" not in items[0]
        assert items[0]["next_attempt_at"] == "2026-12-09T12:03:00Z" and items[0]["attempt_log"] == []
        assert alerts.recent_notifications(5, "sent") == [] and alerts.get_notification("nope") is None
