"""Score recently closed authentication windows without generating alerts."""
import logging
import os
import time
from collections import defaultdict
from datetime import UTC, datetime, timedelta

import json

import joblib
from elasticsearch import ApiError, Elasticsearch, TransportError
from elasticsearch.helpers import scan
from pymongo import MongoClient, UpdateOne
from pymongo.errors import PyMongoError

from evaluate_auth_ml import WINDOW

MODEL_VERSION = "isolation-forest-auth-v1"
LOOKBACK = timedelta(seconds=3 * WINDOW)
SCORE_TTL = timedelta(days=7)
LOG = logging.getLogger("sentinelops.shadow")


def closed_window_boundary(now: datetime) -> datetime:
    epoch = int(now.timestamp())
    return datetime.fromtimestamp(epoch - epoch % WINDOW, tz=UTC)


def features_by_window(events):
    grouped = defaultdict(lambda: [0, 0, set()])
    for hit in events:
        event = hit["_source"]
        ip = event["source"]["ip"]
        timestamp = datetime.fromisoformat(event["@timestamp"])
        key = (closed_window_boundary(timestamp), ip)
        totals = grouped[key]
        totals[0] += 1
        totals[1] += event["event"].get("outcome") == "failure"
        totals[2].add(event.get("user", {}).get("name") or "")
    return {key: [total, failures, failures / total, len(users)]
            for key, (total, failures, users) in grouped.items()}


def score_recent(es, scores, model, threshold, now: datetime, stats: dict | None = None) -> int:
    """Score the closed windows of the last 15 minutes. `stats`, when given, receives what the heartbeat reports."""
    end = closed_window_boundary(now)
    events = scan(es, index="security-logs-*", allow_no_indices=True, query={
        "_source": ["@timestamp", "source.ip", "event.outcome", "user.name"],
        "query": {"bool": {"filter": [
            {"range": {"@timestamp": {"gte": (end - LOOKBACK).isoformat(), "lt": end.isoformat()}}},
            {"term": {"event.category": "authentication"}},
            {"term": {"event.action": "login"}},
            {"exists": {"field": "source.ip"}},
        ]}},
    })
    seen = {"events": 0}

    def counted(rows):
        for row in rows:
            seen["events"] += 1
            yield row

    grouped = features_by_window(counted(events))
    if stats is not None:
        stats["events_in_lookback"] = seen["events"]
        stats["last_window_start"] = max((start for start, _ in grouped), default=None)
    if not grouped:
        return 0
    threshold = float(threshold)
    values = model.score_samples(list(grouped.values()))
    updates = []
    for ((start, ip), features), value in zip(grouped.items(), values, strict=True):
        score = float(value)
        updates.append(UpdateOne(
            {"_id": f"{MODEL_VERSION}:{int(start.timestamp())}:{ip}"},
            {"$set": {"model_version": MODEL_VERSION, "source_ip": ip, "window_start": start,
                      "window_end": start + timedelta(seconds=WINDOW), "features": features,
                      "score": score, "threshold": threshold, "flagged": score < threshold,
                      "expires_at": start + SCORE_TTL},
             "$setOnInsert": {"first_scored_at": now}},
            upsert=True,
        ))
    scores.bulk_write(updates, ordered=False)
    return len(updates)


def publish_model(db, threshold: float, baseline: dict, now: datetime) -> None:
    """Make the model's identity, training baseline and offline benchmark visible to the monitoring page."""
    db["ml_model"].update_one({"_id": MODEL_VERSION}, {"$set": {
        "model_version": MODEL_VERSION, "threshold": float(threshold), "loaded_at": now,
        **{key: baseline.get(key) for key in ("trained_at", "window_seconds", "features", "training", "calibration", "benchmark")}}},
        upsert=True)


def beat(db, details: dict, now: datetime, started: datetime) -> None:
    db["service_status"].update_one(
        {"_id": "ml-shadow"},
        {"$set": {"component": "ml-shadow", "heartbeat_at": now, "details": details}, "$setOnInsert": {"started_at": started}},
        upsert=True)


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    # These artifacts are created by the image build from the in-repo simulator.
    model, threshold = joblib.load("model.joblib")
    with open("baseline.json") as handle:
        baseline = json.load(handle)
    with (Elasticsearch(os.environ["ES_URL"], request_timeout=10) as es,
          MongoClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=5000) as mongo):
        db = mongo[os.environ["MONGO_DB"]]
        scores = db["ml_shadow_scores"]
        scores.create_index("expires_at", expireAfterSeconds=0)
        started = datetime.now(UTC)
        try:
            publish_model(db, threshold, baseline, started)
        except PyMongoError as exc:
            LOG.warning("Could not publish the model description yet: %s", type(exc).__name__)
        while True:
            now, cycle = datetime.now(UTC), {"events_in_lookback": 0, "last_window_start": None}
            begun, error = time.monotonic(), None
            try:
                written = score_recent(es, scores, model, threshold, now, cycle)
                cycle["windows_scored"] = written
                if written:
                    LOG.info("Scored %d authentication windows", written)
            except (ApiError, TransportError, PyMongoError) as exc:
                error = type(exc).__name__
                cycle["windows_scored"] = 0
                LOG.warning("Shadow scoring will retry after an unavailable dependency: %s", error)
            try:
                beat(db, {"model_version": MODEL_VERSION, "threshold": float(threshold), "lookback_s": int(LOOKBACK.total_seconds()),
                          "interval_s": 30, "last_cycle": {**cycle, "duration_ms": round((time.monotonic() - begun) * 1000), "error": error}},
                     datetime.now(UTC), started)
                publish_model(db, threshold, baseline, started)
            except PyMongoError as exc:
                LOG.warning("Could not write the scorer heartbeat: %s", type(exc).__name__)
            time.sleep(30)


if __name__ == "__main__":
    main()
