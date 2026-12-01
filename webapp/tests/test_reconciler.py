from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fakes import FakeCollection, FakeES

from app import create_app
from app import reconciler as rec
from app.config import Config

T0 = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
STALL = 120.0


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def upload(i=1, rows=100, status="queued", **extra):
    doc = {"file_id": f"{i:032x}", "rows_total": rows, "status": status, "created_at": T0, "queued_at": T0, "error": None}
    doc.update(extra)
    return doc


def fid(i=1):
    return f"{i:032x}"


# ---- decide(): the rule table -----------------------------------------------------------------------------
def test_indexed_only_when_counts_match():
    ch = rec.decide(upload(), 100, 0, at(5), STALL)
    assert ch["status"] == "indexed" and ch["indexed_at"] == at(5) and ch["rows_indexed"] == 100


def test_processing_while_documents_keep_arriving():
    ch = rec.decide(upload(), 40, 0, at(10), STALL)
    assert ch["status"] == "processing" and ch["progress_at"] == at(10) and ch["rows_indexed"] == 40


def test_rejected_rows_are_recorded_and_still_indexed():
    ch = rec.decide(upload(), 100, 3, at(5), STALL)
    assert ch["status"] == "indexed" and ch["rows_rejected"] == 3


@pytest.mark.parametrize("status", ["validated", "queued"])
def test_waits_for_the_first_document_within_the_grace_period(status):
    ch = rec.decide(upload(status=status), 0, 0, at(STALL), STALL)  # exactly at the limit: not stalled yet
    assert "status" not in ch and "error" not in ch


@pytest.mark.parametrize("status", ["validated", "queued"])
def test_no_document_after_the_stall_window_is_failed(status):
    ch = rec.decide(upload(status=status), 0, 0, at(STALL + 1), STALL)
    assert ch["status"] == "failed" and "is Logstash running" in ch["error"]


def test_progress_resets_the_stall_clock():
    u = upload(status="processing", rows_indexed=40, progress_at=at(10))
    assert "status" not in rec.decide(u, 40, 0, at(10 + STALL), STALL)  # exactly at the limit: still processing
    ch = rec.decide(u, 40, 0, at(10 + STALL + 1), STALL)
    assert ch["status"] == "partial" and ch["error"] == "only 40 of 100 rows indexed"
    ch = rec.decide(u, 41, 0, at(10 + STALL + 1), STALL)  # one new document = progress
    assert "status" not in ch and ch["progress_at"] == at(10 + STALL + 1)  # stays processing, clock restarted


def test_more_documents_than_rows_is_failed_as_possible_duplicate():
    ch = rec.decide(upload(), 150, 0, at(5), STALL)
    assert ch["status"] == "failed" and "possible duplicate ingestion" in ch["error"] and "150" in ch["error"]


def test_partial_and_failed_heal_when_late_documents_arrive():
    partial = upload(status="partial", rows_indexed=40, progress_at=at(10), error="only 40 of 100 rows indexed")
    assert rec.decide(partial, 60, 0, at(500), STALL)["status"] == "processing"
    done = rec.decide(partial, 100, 0, at(500), STALL)
    assert done["status"] == "indexed" and done["error"] is None
    failed = upload(status="failed", error="no document indexed within 120 s (is Logstash running?)")
    assert rec.decide(failed, 100, 0, at(500), STALL)["status"] == "indexed"


def test_a_settled_upload_with_unchanged_counts_changes_nothing():
    failed = upload(status="failed", rows_indexed=0, rows_rejected=0, progress_at=T0,
                    error="no document indexed within 120 s (is Logstash running?)")
    assert rec.decide(failed, 0, 0, at(500), STALL) == {}


def test_naive_mongo_datetimes_are_understood():
    u = upload(created_at=T0.replace(tzinfo=None), queued_at=T0.replace(tzinfo=None))
    assert rec.decide(u, 0, 0, at(STALL + 1), STALL)["status"] == "failed"


# ---- run_once(): reconciler passes against fake ES / Mongo ------------------------------------------------
@pytest.fixture
def world(monkeypatch):
    class Cfg(Config):
        TESTING = True
        RECONCILE_STALL_S = STALL
        RECONCILE_RECHECK_S = 3600.0
        RECONCILE_BATCH = 200

    col, fes = FakeCollection(), FakeES()
    monkeypatch.setattr(rec, "mongo", lambda: {"uploads": col})
    monkeypatch.setattr(rec, "es", lambda: fes)
    app = create_app(Cfg)
    with app.app_context():
        yield SimpleNamespace(col=col, es=fes, app=app)


def test_lifecycle_queued_processing_indexed_then_quiet(world):
    world.col.docs.append(upload())
    world.es.counts[fid()] = (0, 0)
    rec.run_once(at(5))
    assert world.col.docs[0]["status"] == "queued" and world.col.docs[0]["rows_indexed"] == 0

    world.es.counts[fid()] = (40, 0)
    rec.run_once(at(10))
    assert world.col.docs[0]["status"] == "processing" and world.col.docs[0]["rows_indexed"] == 40

    world.es.counts[fid()] = (100, 2)
    rec.run_once(at(15))
    doc = world.col.docs[0]
    assert (doc["status"], doc["rows_indexed"], doc["rows_rejected"]) == ("indexed", 100, 2)
    assert doc["indexed_at"] == at(15) and doc["reconciled_at"] == at(15) and doc["error"] is None

    writes = len(world.col.updates)
    stats = rec.run_once(at(20))  # indexed uploads are no longer looked at
    assert len(world.col.updates) == writes and stats["checked"] == 0


def test_second_pass_over_unchanged_data_issues_no_update(world):
    world.col.docs.append(upload())
    world.es.counts[fid()] = (40, 0)
    rec.run_once(at(10))
    writes = len(world.col.updates)
    stats = rec.run_once(at(20))
    assert len(world.col.updates) == writes and stats["checked"] == 1 and stats["updated"] == 0


def test_update_is_conditional_on_the_previous_status(world):
    world.col.docs.append(upload(status="queued"))
    world.es.counts[fid()] = (100, 0)
    rec.run_once(at(5))
    assert world.col.updates[0][0] == {"file_id": fid(), "status": "queued"}


def test_never_indexed_just_because_the_file_moved(world):
    world.col.docs.append(upload())  # file moved long ago, ES has nothing
    world.es.counts[fid()] = (0, 0)
    rec.run_once(at(STALL + 1))
    assert world.col.docs[0]["status"] == "failed"
    assert world.col.docs[0]["rows_indexed"] == 0


def test_failed_upload_heals_when_logstash_catches_up(world):
    world.col.docs.append(upload())
    world.es.counts[fid()] = (0, 0)
    rec.run_once(at(200))
    assert world.col.docs[0]["status"] == "failed"
    world.es.counts[fid()] = (100, 0)
    rec.run_once(at(260))
    assert world.col.docs[0]["status"] == "indexed" and world.col.docs[0]["error"] is None


def test_settled_uploads_outside_the_recheck_window_are_not_queried(world):
    world.col.docs.append(upload(status="failed", reconciled_at=at(0), error="x"))
    world.es.counts[fid()] = (100, 0)
    stats = rec.run_once(at(3601))
    assert world.es.requests == [] and stats["checked"] == 0
    assert world.col.docs[0]["status"] == "failed"
    rec.run_once(at(3599))  # still inside the window
    assert world.col.docs[0]["status"] == "indexed"


def test_one_request_with_exact_terms_and_reject_tag_filter(world):
    world.col.docs += [upload(1), upload(2), upload(3, status="indexed")]
    rec.run_once(at(5))
    (req,) = world.es.requests
    assert sorted(req["query"]["terms"]["file.id"]) == [fid(1), fid(2)]
    assert req["size"] == 0 and req["index"] == "security-logs-*"
    assert req["aggs"]["by_file"]["terms"] == {"field": "file.id", "size": 2}
    tags = req["aggs"]["by_file"]["aggs"]["rejected"]["filter"]["terms"]["tags"]
    assert tags == list(rec.REJECT_TAGS) and "_jsonparsefailure" in tags and "_grokparsefailure" in tags


def test_batch_limit_takes_the_oldest_first(world):
    world.app.config["RECONCILE_BATCH"] = 2
    world.col.docs += [upload(i, created_at=at(i)) for i in (3, 1, 2)]
    rec.run_once(at(100))
    assert sorted(world.es.requests[0]["query"]["terms"]["file.id"]) == [fid(1), fid(2)]


def test_es_down_is_never_a_verdict(world):
    world.col.docs.append(upload())
    world.es.down = True
    stats = rec.run_once(at(10_000))  # way past the stall window
    assert stats["skipped"] == 1 and world.col.updates == [] and world.col.docs[0]["status"] == "queued"


def test_mongo_down_skips_the_pass_without_raising(world):
    world.col.down = True
    assert rec.run_once(at(5))["skipped"] == 1


def test_mongo_update_error_is_logged_and_the_pass_continues(world):
    world.col.docs += [upload(1), upload(2)]
    world.es.counts.update({fid(1): (100, 0), fid(2): (100, 0)})
    world.col.fail_updates = True
    stats = rec.run_once(at(5))
    assert stats["checked"] == 2 and stats["updated"] == 0


def test_main_once_runs_a_pass_and_writes_the_heartbeat(world, monkeypatch, tmp_path):
    beat = tmp_path / "beat"
    monkeypatch.setattr(rec, "HEARTBEAT", beat)
    world.col.docs.append(upload())
    world.es.counts[fid()] = (100, 0)
    assert rec.main(["--once"]) == 0
    assert world.col.docs[0]["status"] == "indexed" and beat.exists()
