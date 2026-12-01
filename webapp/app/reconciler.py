"""Ingestion reconciler (SCRUM-23, ADR-4).

An upload is only `indexed` when Elasticsearch really holds its documents. Every few seconds this process compares,
per upload, the rows the file contains (`rows_total`, recorded at upload time) with the number of documents ES holds
for that `file.id`, and moves the Mongo status accordingly. "File moved to the watch folder" never means "indexed".

Run:  python -m app.reconciler [--once]
Rules: see decide(). ES being unreachable is never a verdict: the pass is skipped and nothing changes.
"""
from __future__ import annotations

import argparse
import logging
import signal
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from elastic_transport import TransportError
from elasticsearch import ApiError
from flask import current_app
from pymongo import ASCENDING
from pymongo.errors import PyMongoError

from . import create_app
from .extensions import es, mongo

log = logging.getLogger("app.reconciler")

ACTIVE = ("validated", "queued", "processing")
SETTLED = ("partial", "failed")
REJECT_TAGS = ("_jsonparsefailure", "_grokparsefailure", "_csvparsefailure", "_dateparsefailure")
HEARTBEAT = Path("/tmp/reconciler.heartbeat")


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)  # PyMongo returns naive UTC datetimes


def _differs(old: Any, new: Any) -> bool:
    if isinstance(old, datetime) and isinstance(new, datetime):
        return _aware(old) != _aware(new)
    return old != new


def decide(upload: dict[str, Any], indexed: int, rejected: int, now: datetime, stall_s: float) -> dict[str, Any]:
    """Return the fields to $set on `upload` (only those that change); empty dict = nothing to do.

    `indexed` = ES documents for the upload's file.id; "stalled" = no increase of that count for more than stall_s.
    """
    total = upload["rows_total"]
    progress_at = upload.get("progress_at") or upload.get("queued_at") or upload["created_at"]
    if indexed > (upload.get("rows_indexed") or 0):
        progress_at = now
    stalled = (_aware(now) - _aware(progress_at)).total_seconds() > stall_s

    error: str | None = None
    if indexed == total:
        status = "indexed"
    elif indexed > total:
        status = "failed"
        error = f"ES holds {indexed} documents for a file of {total} rows (possible duplicate ingestion)"
    elif indexed > 0 and not stalled:
        status = "processing"
    elif indexed > 0:
        status = "partial"
        error = f"only {indexed} of {total} rows indexed"
    elif stalled:
        status = "failed"
        error = f"no document indexed within {stall_s:g} s (is Logstash running?)"
    else:
        status = upload["status"]  # nothing yet, still within the grace period

    wanted: dict[str, Any] = {
        "status": status, "error": error, "rows_indexed": indexed, "rows_rejected": rejected,
        "progress_at": progress_at,
    }
    if status == "indexed" and not upload.get("indexed_at"):
        wanted["indexed_at"] = now
    return {k: v for k, v in wanted.items() if _differs(upload.get(k), v)}


def count_by_file(file_ids: list[str]) -> dict[str, tuple[int, int]]:
    """One ES request: {file_id: (documents, documents tagged with a parse failure)}. Absent id = (0, 0)."""
    resp = es().search(
        index=current_app.config["INDEX_PATTERN"],
        size=0,
        query={"terms": {"file.id": file_ids}},
        aggs={"by_file": {
            "terms": {"field": "file.id", "size": len(file_ids)},  # restricted to these ids => exact counts
            "aggs": {"rejected": {"filter": {"terms": {"tags": list(REJECT_TAGS)}}}},
        }},
    )
    buckets = resp["aggregations"]["by_file"]["buckets"]
    return {b["key"]: (b["doc_count"], b["rejected"]["doc_count"]) for b in buckets}


def run_once(now: datetime | None = None) -> dict[str, int]:
    """One reconciliation pass. Returns counters; never raises for ES or Mongo trouble."""
    cfg = current_app.config
    now = now or datetime.now(UTC)
    stats = {"checked": 0, "updated": 0, "skipped": 0}
    recheck_from = now - timedelta(seconds=cfg["RECONCILE_RECHECK_S"])
    query = {"$or": [
        {"status": {"$in": list(ACTIVE)}},
        {"status": {"$in": list(SETTLED)}, "reconciled_at": {"$gte": recheck_from}},
    ]}
    uploads = mongo()["uploads"]
    try:
        docs = list(uploads.find(query).sort("created_at", ASCENDING).limit(cfg["RECONCILE_BATCH"]))
    except PyMongoError as exc:
        log.warning("reconcile pass skipped, MongoDB unavailable: %s", exc)
        stats["skipped"] = 1
        return stats
    if not docs:
        return stats

    try:
        counts = count_by_file([d["file_id"] for d in docs])
    except (TransportError, ApiError) as exc:  # ES down or erroring: never a verdict on the uploads
        log.warning("reconcile pass skipped, Elasticsearch unavailable: %s", exc)
        stats["skipped"] = 1
        return stats

    for doc in docs:
        stats["checked"] += 1
        indexed, rejected = counts.get(doc["file_id"], (0, 0))
        changes = decide(doc, indexed, rejected, now, cfg["RECONCILE_STALL_S"])
        if not changes:
            continue
        changes["reconciled_at"] = now  # = last time the reconciler changed this upload (also the recheck clock)
        try:
            uploads.update_one({"file_id": doc["file_id"], "status": doc["status"]}, {"$set": changes})
        except PyMongoError as exc:
            log.warning("could not update upload %s: %s", doc["file_id"], exc)
            continue
        stats["updated"] += 1
        if "status" in changes:
            log.info("upload %s: %s -> %s (indexed %d/%d, rejected %d)", doc["file_id"], doc["status"],
                     changes["status"], indexed, doc["rows_total"], rejected)
    return stats


def _beat() -> None:
    try:
        HEARTBEAT.touch()
    except OSError as exc:
        log.warning("cannot write heartbeat: %s", exc)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="SentinelOps ingestion reconciler")
    parser.add_argument("--once", action="store_true", help="run a single pass and exit")
    args = parser.parse_args(argv)

    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())

    app = create_app()
    cfg = app.config
    log.info("reconciler started (interval %gs, stall %gs, recheck %gs, batch %d)", cfg["RECONCILE_INTERVAL_S"],
             cfg["RECONCILE_STALL_S"], cfg["RECONCILE_RECHECK_S"], cfg["RECONCILE_BATCH"])
    with app.app_context():
        while True:
            try:
                stats = run_once()
                if stats["updated"]:
                    log.info("pass: %s", stats)
            except Exception:
                log.exception("reconcile pass failed")
            _beat()
            if args.once or stop.wait(cfg["RECONCILE_INTERVAL_S"]):
                break
    log.info("reconciler stopped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
