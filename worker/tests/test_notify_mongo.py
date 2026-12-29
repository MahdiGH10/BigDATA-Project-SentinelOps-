"""The notification outbox against a real MongoDB: idempotence, cooldown, retries, leases and concurrent delivery."""
import threading
import unittest
from datetime import UTC, datetime, timedelta

import notify
import notifier
from mongo_support import MongoCase, needs_mongo
from notify import DeliveryError, Settings
from status import Heartbeat

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)


class Recorder:
    """A sender that records what it was asked to send, and can be told to fail."""

    def __init__(self, fail=None):
        self.sent, self.fail, self.lock = [], list(fail or []), threading.Lock()

    def send(self, incident, *, test=False, delivery_id=None):
        with self.lock:
            if self.fail:
                raise self.fail.pop(0)
            self.sent.append((incident["_id"], test))


def settings(**extra):
    env = {"NOTIFY_SMTP_HOST": "smtp.example", "NOTIFY_SMTP_TO": "soc@example.org",
           "NOTIFY_WEBHOOK_URL": "http://hook.example/x", "NOTIFY_COOLDOWN_SECONDS": "900", **extra}
    return Settings.from_env(env)


def add_incident(db, n, *, ip="203.0.113.7", rule="failed-logins-per-ip", at=NOW, severity="medium"):
    doc = {"_id": f"{rule}:{n}:{ip}", "rule": rule, "severity": severity, "source_ip": ip, "created_at": at,
           "window_start": at, "window_end": at + timedelta(seconds=300), "event_ids": ["e1"], "status": "open"}
    db.incidents.insert_one(doc)
    return doc


def rows(db, **query):
    return list(db.notifications.find(query).sort("_id", 1))


@needs_mongo
class OutboxTests(MongoCase):
    def test_every_incident_gets_one_row_per_configured_channel(self):
        add_incident(self.db, 1)
        self.assertEqual(notify.enqueue_missing(self.db, settings(), NOW), 2)
        self.assertEqual({(r["channel"], r["status"]) for r in rows(self.db)}, {("email", "pending"), ("webhook", "pending")})

    def test_running_again_or_replaying_never_duplicates(self):
        add_incident(self.db, 1)
        for _ in range(3):
            notify.enqueue_missing(self.db, settings(), NOW)
        self.assertEqual(self.db.notifications.count_documents({}), 2)
        self.assertEqual(notify.enqueue_missing(self.db, settings(), NOW), 0)

    def test_already_queued_incidents_do_not_starve_the_next_batch(self):
        for index in range(501):
            add_incident(self.db, index, at=NOW + timedelta(seconds=index))
        cfg = settings()
        now = NOW + timedelta(minutes=10)
        self.assertEqual(notify.enqueue_missing(self.db, cfg, now), 1000)
        self.assertEqual(notify.enqueue_missing(self.db, cfg, now), 2)
        self.assertEqual(notify.enqueue_missing(self.db, cfg, now), 0)
        self.assertEqual(self.db.notifications.count_documents({}), 1002)

    def test_without_a_channel_nothing_is_queued(self):
        add_incident(self.db, 1)
        self.assertEqual(notify.enqueue_missing(self.db, Settings.from_env({}), NOW), 0)
        self.assertEqual(self.db.notifications.count_documents({}), 0)

    def test_old_incidents_are_not_notified_late(self):
        add_incident(self.db, 1, at=NOW - timedelta(hours=30))
        self.assertEqual(notify.enqueue_missing(self.db, settings(), NOW), 0)

    def test_a_second_incident_for_the_same_rule_and_ip_inside_the_cooldown_is_suppressed(self):
        add_incident(self.db, 1, at=NOW)
        add_incident(self.db, 2, at=NOW + timedelta(minutes=5))
        notify.enqueue_missing(self.db, settings(), NOW + timedelta(minutes=6))
        by_incident = {(r["incident_id"].split(":")[1], r["channel"]): r["status"] for r in rows(self.db)}
        self.assertEqual(by_incident, {("1", "email"): "pending", ("1", "webhook"): "pending",
                                       ("2", "email"): "suppressed", ("2", "webhook"): "suppressed"})

    def test_the_cooldown_ends(self):
        add_incident(self.db, 1, at=NOW)
        add_incident(self.db, 2, at=NOW + timedelta(minutes=16))
        notify.enqueue_missing(self.db, settings(), NOW + timedelta(minutes=17))
        self.assertEqual({r["status"] for r in rows(self.db)}, {"pending"})

    def test_another_ip_or_another_rule_is_not_silenced(self):
        add_incident(self.db, 1, at=NOW)
        add_incident(self.db, 2, ip="198.51.100.9", at=NOW + timedelta(minutes=1))
        add_incident(self.db, 3, rule="login-from-disallowed-country", at=NOW + timedelta(minutes=2))
        notify.enqueue_missing(self.db, settings(), NOW + timedelta(minutes=3))
        self.assertEqual({r["status"] for r in rows(self.db)}, {"pending"})

    def test_a_zero_cooldown_silences_nothing(self):
        add_incident(self.db, 1, at=NOW)
        add_incident(self.db, 2, at=NOW + timedelta(seconds=1))
        notify.enqueue_missing(self.db, settings(NOTIFY_COOLDOWN_SECONDS="0"), NOW + timedelta(minutes=1))
        self.assertEqual({r["status"] for r in rows(self.db)}, {"pending"})

    def test_a_replay_does_not_turn_a_suppressed_row_back_into_a_pending_one(self):
        add_incident(self.db, 1, at=NOW)
        add_incident(self.db, 2, at=NOW + timedelta(minutes=1))
        for _ in range(2):
            notify.enqueue_missing(self.db, settings(), NOW + timedelta(minutes=2))
        self.assertEqual(self.db.notifications.count_documents({"status": "suppressed"}), 2)

    def test_suppressed_rows_are_kept_for_the_audit_trail_but_never_delivered(self):
        add_incident(self.db, 1, at=NOW)
        add_incident(self.db, 2, at=NOW + timedelta(minutes=1))
        cfg, sender = settings(), Recorder()
        notify.enqueue_missing(self.db, cfg, NOW + timedelta(minutes=2))
        notify.deliver_due(self.db, cfg, {"email": sender, "webhook": sender}, NOW + timedelta(minutes=2))
        self.assertEqual(sorted(i for i, _ in sender.sent), sorted(["failed-logins-per-ip:1:203.0.113.7"] * 2))
        self.assertEqual(self.db.notifications.count_documents({"status": "suppressed"}), 2)


@needs_mongo
class DeliveryTests(MongoCase):
    def setUp(self):
        super().setUp()
        add_incident(self.db, 1)
        self.cfg = settings(NOTIFY_WEBHOOK_URL="")  # email only: one row, easy to follow
        notify.enqueue_missing(self.db, self.cfg, NOW)

    def row(self):
        return self.db.notifications.find_one({})

    def test_success_marks_the_row_sent_once(self):
        sender = Recorder()
        self.assertEqual(notify.deliver_due(self.db, self.cfg, {"email": sender}, NOW), {"sent": 1, "retried": 0, "failed": 0})
        self.assertEqual(notify.deliver_due(self.db, self.cfg, {"email": sender}, NOW), {"sent": 0, "retried": 0, "failed": 0})
        self.assertEqual(len(sender.sent), 1)
        row = self.row()
        self.assertEqual((row["status"], row["attempts"], row["last_error"], row["sent_at"]), ("sent", 1, None, NOW.replace(tzinfo=None)))
        self.assertNotIn("lease_until", row)

    def test_a_failure_is_retried_later_with_backoff_not_at_once(self):
        sender = Recorder(fail=[DeliveryError("smtp: timeout")])
        self.assertEqual(notify.deliver_due(self.db, self.cfg, {"email": sender}, NOW)["retried"], 1)
        row = self.row()
        self.assertEqual((row["status"], row["attempts"], row["last_error"]), ("pending", 1, "smtp: timeout"))
        self.assertEqual(row["next_attempt_at"], (NOW + timedelta(seconds=30)).replace(tzinfo=None))
        self.assertEqual(notify.deliver_due(self.db, self.cfg, {"email": sender}, NOW + timedelta(seconds=29))["sent"], 0)
        self.assertEqual(notify.deliver_due(self.db, self.cfg, {"email": sender}, NOW + timedelta(seconds=31))["sent"], 1)
        self.assertEqual(self.row()["attempts"], 2)
        self.assertEqual([(a["ok"], a["error"]) for a in self.row()["attempt_log"]], [(False, "smtp: timeout"), (True, None)])

    def test_after_the_last_attempt_the_row_is_failed_for_good(self):
        sender = Recorder(fail=[DeliveryError("smtp: down")] * 10)
        when = NOW
        for attempt in range(1, notify.MAX_ATTEMPTS + 1):
            notify.deliver_due(self.db, self.cfg, {"email": sender}, when)
            when += timedelta(hours=2)
        row = self.row()
        self.assertEqual((row["status"], row["attempts"]), ("failed", notify.MAX_ATTEMPTS))
        self.assertEqual(len(row["attempt_log"]), notify.MAX_ATTEMPTS, "every attempt is kept")
        self.assertIn("failed_at", row)
        self.assertEqual(notify.deliver_due(self.db, self.cfg, {"email": sender}, when), {"sent": 0, "retried": 0, "failed": 0})

    def test_a_permanent_error_fails_at_once(self):
        sender = Recorder(fail=[DeliveryError("every recipient was refused", retryable=False)])
        self.assertEqual(notify.deliver_due(self.db, self.cfg, {"email": sender}, NOW)["failed"], 1)
        self.assertEqual((self.row()["status"], self.row()["attempts"]), ("failed", 1))

    def test_a_channel_removed_from_the_configuration_fails_its_rows(self):
        self.assertEqual(notify.deliver_due(self.db, self.cfg, {}, NOW)["failed"], 1)
        self.assertEqual(self.row()["last_error"], "channel is no longer configured")

    def test_a_vanished_incident_fails_its_row(self):
        self.db.incidents.delete_many({})
        self.assertEqual(notify.deliver_due(self.db, self.cfg, {"email": Recorder()}, NOW)["failed"], 1)

    def test_a_secret_in_an_error_never_reaches_the_database(self):
        cfg = settings(NOTIFY_WEBHOOK_URL="https://hooks.example/T/SECRET")
        sender = Recorder(fail=[DeliveryError("could not reach https://hooks.example/T/SECRET")])
        notify.enqueue_missing(self.db, cfg, NOW)
        notify.deliver_due(self.db, cfg, {"email": sender, "webhook": sender}, NOW)
        self.assertNotIn("SECRET", repr(list(self.db.notifications.find({}))))

    def test_a_crashed_sender_releases_the_row_after_its_lease(self):
        self.db.notifications.update_one({}, {"$set": {"status": "sending", "lease_until": NOW + timedelta(seconds=60)}})
        sender = Recorder()
        self.assertEqual(notify.deliver_due(self.db, self.cfg, {"email": sender}, NOW + timedelta(seconds=30))["sent"], 0)
        self.assertEqual(notify.deliver_due(self.db, self.cfg, {"email": sender}, NOW + timedelta(seconds=61))["sent"], 1)

    def test_interrupted_delivery_is_audited_and_reuses_the_identity(self):
        delivered = []

        class Interrupted:
            def send(self, incident, *, test, delivery_id):
                delivered.append(delivery_id)
                if len(delivered) == 1:
                    raise SystemExit(17)

        sender = {"email": Interrupted()}
        with self.assertRaises(SystemExit):
            notify.deliver_due(self.db, self.cfg, sender, NOW)
        self.assertEqual(self.row()["status"], "sending")
        notify.deliver_due(self.db, self.cfg, sender, NOW + timedelta(seconds=61))
        self.assertEqual(len(delivered), 2)
        self.assertEqual(delivered[0], delivered[1])
        row = self.row()
        self.assertEqual((row["status"], row["attempts"]), ("sent", 2))
        self.assertEqual([(a["ok"], a["error"]) for a in row["attempt_log"]],
                         [(False, "Livraison non confirmée"), (True, None)])

    def test_final_interrupted_attempt_expires_without_an_extra_send(self):
        self.db.notifications.update_one({}, {"$set": {"attempts": notify.MAX_ATTEMPTS - 1}})
        notify._claim(self.db, NOW)
        sender = Recorder()
        result = notify.deliver_due(self.db, self.cfg, {"email": sender}, NOW + timedelta(seconds=61))
        self.assertEqual(result["failed"], 1)
        self.assertEqual(self.row()["status"], "failed")
        self.assertEqual(sender.sent, [])

    def test_late_sender_cannot_overwrite_recovered_delivery(self):
        db, cfg = self.db, self.cfg

        class LateSender:
            def send(self, incident, *, test, delivery_id):
                notify.deliver_due(db, cfg, {"email": Recorder()}, NOW + timedelta(seconds=61))
                raise DeliveryError("late response")

        notify.deliver_due(db, cfg, {"email": LateSender()}, NOW)
        self.assertEqual(self.row()["status"], "sent")
        self.assertEqual(self.row()["attempts"], 2)
        self.assertTrue(self.row()["attempt_log"][-1]["ok"])

    def test_two_deliverers_at_once_never_send_the_same_notification_twice(self):
        for n in range(2, 41):
            add_incident(self.db, n, ip=f"198.51.100.{n}")
        cfg = settings(NOTIFY_WEBHOOK_URL="", NOTIFY_COOLDOWN_SECONDS="0")
        notify.enqueue_missing(self.db, cfg, NOW)
        sender, barrier = Recorder(), threading.Barrier(4)

        def work():
            barrier.wait()
            for _ in range(20):
                notify.deliver_due(self.db, cfg, {"email": sender}, NOW, limit=5)

        threads = [threading.Thread(target=work) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        ids = [i for i, _ in sender.sent]
        self.assertEqual(len(ids), 40)
        self.assertEqual(len(set(ids)), 40, "a notification was sent twice")
        self.assertEqual(self.db.notifications.count_documents({"status": "sent"}), 40)


@needs_mongo
class TestNotificationTests(MongoCase):
    def test_a_test_goes_through_the_same_delivery_path(self):
        cfg, sender = settings(), Recorder()
        row_id = notify.enqueue_test(self.db, cfg, "email", "alice", NOW)
        notify.deliver_due(self.db, cfg, {"email": sender}, NOW)
        row = self.db.notifications.find_one({"_id": row_id})
        self.assertEqual((row["status"], row["test"], row["requested_by"]), ("sent", True, "alice"))
        self.assertEqual(sender.sent, [("test-notification", True)])

    def test_an_unconfigured_channel_cannot_be_tested(self):
        with self.assertRaisesRegex(ValueError, "not configured"):
            notify.enqueue_test(self.db, settings(NOTIFY_WEBHOOK_URL=""), "webhook", "alice", NOW)

    def test_tests_do_not_use_up_a_real_incidents_cooldown(self):
        cfg = settings(NOTIFY_WEBHOOK_URL="")
        notify.enqueue_test(self.db, cfg, "email", "alice", NOW)
        add_incident(self.db, 1, at=NOW + timedelta(seconds=5))
        notify.enqueue_missing(self.db, cfg, NOW + timedelta(seconds=10))
        self.assertEqual(self.db.notifications.find_one({"incident_id": {"$ne": None}})["status"], "pending")


@needs_mongo
class StatsAndHeartbeatTests(MongoCase):
    def test_queue_stats_count_states_and_the_age_of_the_oldest_waiting_row(self):
        add_incident(self.db, 1, at=NOW - timedelta(minutes=1))
        cfg = settings(NOTIFY_WEBHOOK_URL="")
        notify.enqueue_missing(self.db, cfg, NOW - timedelta(minutes=1))
        stats = notify.queue_stats(self.db, NOW)
        self.assertEqual(stats, {"last_24h": {"pending": 1}, "oldest_pending_s": 60})

    def test_an_empty_queue_has_no_age(self):
        self.assertEqual(notify.queue_stats(self.db, NOW), {"last_24h": {}, "oldest_pending_s": 0})

    def test_the_heartbeat_is_throttled_and_upserts_one_document(self):
        beat = Heartbeat(self.db, "alert-notifier", interval=10)
        self.assertTrue(beat.beat({"a": 1}, now=NOW))
        self.assertFalse(beat.beat({"a": 2}, now=NOW + timedelta(seconds=5)))
        self.assertTrue(beat.beat({"a": 3}, now=NOW + timedelta(seconds=11)))
        (doc,) = self.db.service_status.find({})
        self.assertEqual((doc["_id"], doc["details"]), ("alert-notifier", {"a": 3}))
        self.assertEqual(doc["heartbeat_at"], (NOW + timedelta(seconds=11)).replace(tzinfo=None))

    def test_a_broken_database_never_stops_the_service(self):
        beat = Heartbeat(object(), "x")  # not a database at all
        self.assertFalse(beat.beat({}, now=NOW))

    def test_a_tick_enqueues_every_ten_seconds_and_the_beat_carries_no_secret(self):
        add_incident(self.db, 1)
        cfg = settings(NOTIFY_SMTP_PASSWORD="hunter2", NOTIFY_WEBHOOK_URL="https://hooks.example/T/SECRETTOKEN")
        state, sender = {}, Recorder()
        senders = {"email": sender, "webhook": sender}
        counts = notifier.tick(self.db, cfg, senders, state, NOW)
        self.assertEqual((counts["sent"], state["queued_total"]), (2, 2))
        add_incident(self.db, 2, ip="198.51.100.2", at=NOW + timedelta(seconds=3))
        notifier.tick(self.db, cfg, senders, state, NOW + timedelta(seconds=4))
        self.assertEqual(state["queued_total"], 2, "enqueue must wait for its 10 s period")
        notifier.tick(self.db, cfg, senders, state, NOW + timedelta(seconds=11))
        self.assertEqual((state["queued_total"], state["sent"]), (4, 4))
        beat = Heartbeat(self.db, "alert-notifier")
        self.assertTrue(notifier.beat(self.db, cfg, beat, state, NOW + timedelta(seconds=11)))
        self.assertFalse(notifier.beat(self.db, cfg, beat, state, NOW + timedelta(seconds=12)))
        doc = self.db.service_status.find_one({"_id": "alert-notifier"})
        text = repr(doc)
        for secret in ("hunter2", "SECRETTOKEN"):
            self.assertNotIn(secret, text)
        self.assertEqual(doc["details"]["channels"]["webhook"]["target"], "hooks.example")
        self.assertEqual(doc["details"]["since_start"]["sent"], 4)


if __name__ == "__main__":
    unittest.main()
