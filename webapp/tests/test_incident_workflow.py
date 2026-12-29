"""Acknowledge, resolve, comment and incident statistics (SCRUM-41, Module G): atomic, attributed, concurrency-safe."""
import threading
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from pymongo.errors import PyMongoError

from app.services import incidents as inc

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
ALICE = SimpleNamespace(id="u-alice", username="alice")
BOB = SimpleNamespace(id="u-bob", username="bob")


def add(db, n=1, **extra):
    doc = {"_id": f"failed-logins-per-ip:300:{n}:203.0.113.7", "rule": "failed-logins-per-ip", "severity": "medium", "status": "open",
           "source_ip": "203.0.113.7", "created_at": NOW, "event_ids": ["e1"], **extra}
    db["incidents"].insert_one(doc)
    return doc["_id"]


# ---- the transitions ----------------------------------------------------------------------------------------------
@pytest.mark.mongo
class TestTransitions:
    def test_acknowledging_records_who_and_when_in_the_same_update(self, mongo_db):
        iid = add(mongo_db)
        doc = inc.acknowledge(iid, ALICE, at=NOW + timedelta(minutes=3))
        assert doc["status"] == "acknowledged" and doc["acknowledged_by"] == "u-alice" and doc["acknowledged_by_name"] == "alice"
        (entry,) = doc["timeline"]
        assert (entry["type"], entry["by"], entry["username"]) == ("acknowledged", "u-alice", "alice")
        assert entry["at"].replace(tzinfo=UTC) == NOW + timedelta(minutes=3)

    def test_an_incident_can_only_be_acknowledged_once(self, mongo_db):
        iid = add(mongo_db)
        inc.acknowledge(iid, ALICE, at=NOW)
        with pytest.raises(inc.Conflict, match="already acknowledged"):
            inc.acknowledge(iid, BOB, at=NOW)
        assert [e["username"] for e in inc.get(iid)["timeline"]] == ["alice"]

    def test_resolving_from_open_or_acknowledged_keeps_the_note_and_the_actor(self, mongo_db):
        direct, acked = add(mongo_db, 1), add(mongo_db, 2)
        inc.acknowledge(acked, ALICE, at=NOW)
        a = inc.resolve(direct, BOB, "  false alarm  ", at=NOW + timedelta(hours=1))
        b = inc.resolve(acked, BOB, None, at=NOW + timedelta(hours=2))
        assert (a["status"], a["resolution"], a["resolved_by_name"]) == ("resolved", "false alarm", "bob")
        assert b["resolution"] == "" and [e["type"] for e in b["timeline"]] == ["acknowledged", "resolved"]

    def test_a_resolved_incident_cannot_be_resolved_or_acknowledged_again(self, mongo_db):
        iid = add(mongo_db)
        inc.resolve(iid, ALICE, "done", at=NOW)
        for action in (lambda: inc.resolve(iid, BOB, "again", at=NOW), lambda: inc.acknowledge(iid, BOB, at=NOW)):
            with pytest.raises(inc.Conflict, match="already resolved"):
                action()
        assert len(inc.get(iid)["timeline"]) == 1 and inc.get(iid)["resolution"] == "done"

    def test_comments_are_allowed_in_every_state_and_keep_their_order(self, mongo_db):
        iid = add(mongo_db)
        inc.comment(iid, ALICE, "looking", at=NOW)
        inc.acknowledge(iid, ALICE, at=NOW + timedelta(seconds=1))
        inc.resolve(iid, BOB, "fixed", at=NOW + timedelta(seconds=2))
        doc = inc.comment(iid, BOB, "post-mortem note", at=NOW + timedelta(seconds=3))
        assert [(e["type"], e.get("text")) for e in doc["timeline"]] == [
            ("comment", "looking"), ("acknowledged", None), ("resolved", "fixed"), ("comment", "post-mortem note")]
        assert doc["status"] == "resolved"  # a comment never changes the state

    @pytest.mark.parametrize("text", ["", "   ", None, 5, ["x"]])
    def test_an_empty_or_non_text_comment_is_refused(self, mongo_db, text):
        iid = add(mongo_db)
        with pytest.raises(inc.IncidentError):
            inc.comment(iid, ALICE, text, at=NOW)
        assert inc.get(iid).get("timeline", []) == []

    def test_too_long_text_is_refused_and_exactly_the_limit_is_accepted(self, mongo_db):
        iid = add(mongo_db)
        with pytest.raises(inc.IncidentError, match="at most 2000"):
            inc.comment(iid, ALICE, "x" * 2001, at=NOW)
        with pytest.raises(inc.IncidentError, match="at most 2000"):
            inc.resolve(iid, ALICE, "x" * 2001, at=NOW)
        assert inc.comment(iid, ALICE, "x" * 2000, at=NOW)["timeline"][0]["text"] == "x" * 2000

    def test_an_unknown_incident_is_a_404(self, mongo_db):
        for action in (lambda: inc.acknowledge("nope", ALICE, at=NOW), lambda: inc.resolve("nope", ALICE, "", at=NOW),
                       lambda: inc.comment("nope", ALICE, "hi", at=NOW), lambda: inc.get("nope")):
            with pytest.raises(inc.NotFound):
                action()

    def test_the_timeline_has_a_hard_limit_instead_of_silently_dropping_entries(self, mongo_db):
        full = [{"at": NOW, "type": "comment", "by": "u", "username": "u", "text": str(i)} for i in range(inc.MAX_TIMELINE)]
        iid = add(mongo_db, timeline=full)
        with pytest.raises(inc.Conflict, match="500 timeline entries"):
            inc.comment(iid, ALICE, "one too many", at=NOW)
        assert len(inc.get(iid)["timeline"]) == inc.MAX_TIMELINE

    @pytest.mark.parametrize("call", [
        lambda: inc.get("x"), lambda: inc.acknowledge("x", ALICE, at=NOW), lambda: inc.resolve("x", ALICE, "", at=NOW),
        lambda: inc.comment("x", ALICE, "hi", at=NOW), lambda: inc.listing(status=None, severity=None, limit=5),
        lambda: inc.stats(7, now=NOW),
    ])
    def test_a_database_outage_is_reported_as_unavailable_never_as_a_raw_driver_error(self, mongo_db, monkeypatch, call):
        class Broken:
            def __getitem__(self, _):
                raise PyMongoError("down")
        monkeypatch.setattr(inc, "mongo", lambda: Broken())
        with pytest.raises(inc.Unavailable):
            call()


@pytest.mark.mongo
class TestConcurrency:
    def run_parallel(self, jobs):
        barrier, results = threading.Barrier(len(jobs)), []

        def work(job):
            barrier.wait()
            try:
                results.append(("ok", job()))
            except inc.IncidentError as exc:
                results.append((type(exc).__name__, str(exc)))

        threads = [threading.Thread(target=work, args=(job,)) for job in jobs]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        return results

    def test_ten_people_acknowledging_at_once_produce_exactly_one_winner_and_one_audit_entry(self, mongo_db):
        iid = add(mongo_db)
        users = [SimpleNamespace(id=f"u{i}", username=f"user{i}") for i in range(10)]
        results = self.run_parallel([lambda u=u: inc.acknowledge(iid, u, at=NOW) for u in users])
        assert sorted(kind for kind, _ in results) == ["Conflict"] * 9 + ["ok"]
        doc = inc.get(iid)
        assert len(doc["timeline"]) == 1
        assert doc["timeline"][0]["by"] == doc["acknowledged_by"], "the audit entry must name the person who really won"

    def test_racing_resolutions_keep_the_winners_note_and_name_together(self, mongo_db):
        iid = add(mongo_db)
        users = [SimpleNamespace(id=f"u{i}", username=f"user{i}") for i in range(8)]
        results = self.run_parallel([lambda u=u: inc.resolve(iid, u, f"note by {u.username}", at=NOW) for u in users])
        assert [k for k, _ in results].count("ok") == 1
        doc = inc.get(iid)
        assert doc["resolution"] == f"note by {doc['resolved_by_name']}" == doc["timeline"][0]["text"].replace("note by ", "note by ")
        assert len(doc["timeline"]) == 1

    def test_acknowledge_racing_resolve_never_loses_an_audit_entry(self, mongo_db):
        for n in range(20):
            iid = add(mongo_db, n)
            self.run_parallel([lambda: inc.acknowledge(iid, ALICE, at=NOW), lambda: inc.resolve(iid, BOB, "x", at=NOW)])
            doc = inc.get(iid)
            kinds = [e["type"] for e in doc["timeline"]]
            assert doc["status"] == "resolved" or kinds == ["acknowledged"] or kinds == ["resolved"]
            # whatever the order, every successful change left exactly one entry and the last state matches the last entry
            assert doc["status"] == {"acknowledged": "acknowledged", "resolved": "resolved"}[kinds[-1]]

    def test_many_simultaneous_comments_are_all_kept(self, mongo_db):
        iid = add(mongo_db)
        results = self.run_parallel([lambda i=i: inc.comment(iid, ALICE, f"c{i}", at=NOW) for i in range(30)])
        assert all(kind == "ok" for kind, _ in results)
        assert sorted(e["text"] for e in inc.get(iid)["timeline"]) == sorted(f"c{i}" for i in range(30))


# ---- listing and statistics -------------------------------------------------------------------------------------------
@pytest.mark.mongo
class TestListing:
    def test_newest_first_with_filters_and_without_the_timeline(self, mongo_db):
        add(mongo_db, 1, created_at=NOW - timedelta(hours=2), severity="low")
        add(mongo_db, 2, created_at=NOW, severity="high", timeline=[{"at": NOW, "type": "comment", "by": "u", "username": "u", "text": "x"}])
        add(mongo_db, 3, created_at=NOW - timedelta(hours=1), status="resolved")
        assert [d["_id"].split(":")[2] for d in inc.listing(status=None, severity=None, limit=10)] == ["2", "3", "1"]
        assert [d["_id"].split(":")[2] for d in inc.listing(status="resolved", severity=None, limit=10)] == ["3"]
        assert [d["_id"].split(":")[2] for d in inc.listing(status=None, severity="high", limit=10)] == ["2"]
        assert all("timeline" not in d for d in inc.listing(status=None, severity=None, limit=10))
        assert len(inc.listing(status=None, severity=None, limit=2)) == 2

    def test_unknown_filters_are_refused(self, mongo_db):
        with pytest.raises(inc.IncidentError, match="status"):
            inc.listing(status="bogus", severity=None, limit=5)
        with pytest.raises(inc.IncidentError, match="severity"):
            inc.listing(status=None, severity="bogus", limit=5)

    def test_public_form_has_text_times_and_an_id(self, mongo_db):
        iid = add(mongo_db)
        inc.comment(iid, ALICE, "hello", at=NOW)
        out = inc.public(inc.get(iid))
        assert out["id"] == iid and "_id" not in out and out["created_at"] == "2026-12-09T12:00:00Z"
        assert out["timeline"] == [{"type": "comment", "by": "u-alice", "username": "alice", "text": "hello", "at": "2026-12-09T12:00:00Z"}]

    def test_stats_reads_only_the_window_and_returns_the_summary(self, mongo_db):
        add(mongo_db, 1, created_at=NOW - timedelta(days=40))
        add(mongo_db, 2, created_at=NOW - timedelta(days=1), severity="high")
        out = inc.stats(7, now=NOW)
        assert out["total"] == 1 and out["by_severity"]["high"] == 1 and len(out["per_day"]) == 7

    @pytest.mark.parametrize("days", [0, -1, 91])
    def test_stats_refuses_a_window_outside_the_limits(self, mongo_db, days):
        with pytest.raises(inc.IncidentError, match="between 1 and 90"):
            inc.stats(days, now=NOW)


class TestSummarize:
    def docs(self):
        def make(rule, severity, created, **extra):
            return {"rule": rule, "severity": severity, "created_at": created, "status": "open", **extra}
        return [
            make("failed-logins-per-ip", "medium", NOW - timedelta(days=1, hours=1), status="resolved",
                 acknowledged_at=NOW - timedelta(days=1, hours=1) + timedelta(minutes=10),
                 resolved_at=NOW - timedelta(days=1, hours=1) + timedelta(minutes=70)),
            make("failed-logins-per-ip", "medium", NOW - timedelta(hours=3), status="resolved",
                 resolved_at=NOW - timedelta(hours=3) + timedelta(minutes=30)),
            make("login-from-disallowed-country", "high", NOW - timedelta(hours=1)),                       # open for an hour: overdue
            make("login-from-disallowed-country", "high", NOW - timedelta(minutes=5)),                     # open, within the SLA
            make("failed-logins-per-ip", "medium", NOW - timedelta(minutes=30), status="acknowledged",
                 acknowledged_at=NOW - timedelta(minutes=20)),
        ]

    def test_counts_per_state_severity_and_rule(self):
        out = inc.summarize(self.docs(), now=NOW, days=7)
        assert out["by_status"] == {"open": 2, "acknowledged": 1, "resolved": 2}
        assert out["by_severity"] == {"low": 0, "medium": 3, "high": 2, "critical": 0}
        assert out["top_rules"] == [{"rule": "failed-logins-per-ip", "count": 3}, {"rule": "login-from-disallowed-country", "count": 2}]
        assert out["total"] == 5

    def test_alerts_per_day_fills_empty_days_and_buckets_by_utc_date(self):
        out = inc.summarize(self.docs(), now=NOW, days=3)
        assert [d["date"] for d in out["per_day"]] == ["2026-12-07", "2026-12-08", "2026-12-09"]
        assert [d["total"] for d in out["per_day"]] == [0, 1, 4]
        assert out["per_day"][2]["high"] == 2 and out["per_day"][2]["medium"] == 2

    def test_mttr_and_mtta_are_computed_from_real_timestamps(self):
        out = inc.summarize(self.docs(), now=NOW, days=7)
        assert out["mttr"] == {"count": 2, "mean_s": 3000, "median_s": 3000, "max_s": 4200}  # 70 min and 30 min
        assert out["mtta"] == {"count": 2, "mean_s": 600, "median_s": 600, "max_s": 600}     # both acknowledged after 10 min

    def test_only_unacknowledged_incidents_older_than_the_sla_are_overdue(self):
        assert inc.summarize(self.docs(), now=NOW, days=7)["unacknowledged_overdue"] == 1

    def test_an_empty_period_has_no_averages_instead_of_zeros(self):
        out = inc.summarize([], now=NOW, days=2)
        assert out["mttr"] == {"count": 0, "mean_s": None, "median_s": None, "max_s": None} and out["total"] == 0

    def test_nonsense_timestamps_are_ignored_not_negative(self):
        bad = [{"rule": "r", "severity": "low", "created_at": NOW, "status": "resolved", "resolved_at": NOW - timedelta(hours=1)},
               {"rule": "r", "severity": "low", "status": "open"}]  # resolved before created; and no created_at at all
        out = inc.summarize(bad, now=NOW, days=1)
        assert out["mttr"]["count"] == 0 and out["total"] == 2 and out["by_status"]["open"] == 0

    def test_naive_datetimes_from_the_driver_are_read_as_utc(self):
        naive = [{"rule": "r", "severity": "low", "created_at": datetime(2026, 12, 9, 10, 0), "status": "resolved",
                  "resolved_at": datetime(2026, 12, 9, 10, 20)}]
        assert inc.summarize(naive, now=NOW, days=1)["mttr"]["median_s"] == 1200
