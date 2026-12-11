"""Heartbeats: each background service says "I am alive" in MongoDB so the web app can show an honest indicator."""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

COLLECTION = "service_status"


class Heartbeat:
    """Writes at most one status document per `interval` seconds, and never lets a database error stop the service."""

    def __init__(self, db: Any, component: str, interval: float = 10.0) -> None:
        self.db, self.component, self.interval = db, component, interval
        self.started_at = datetime.now(UTC)
        self.last = 0.0

    def beat(self, details: dict[str, Any], *, now: datetime | None = None, force: bool = False) -> bool:
        now = now or datetime.now(UTC)
        stamp = now.timestamp()
        if not force and stamp - self.last < self.interval:
            return False
        try:
            self.db[COLLECTION].update_one(
                {"_id": self.component},
                {"$set": {"component": self.component, "heartbeat_at": now, "details": details},
                 "$setOnInsert": {"started_at": self.started_at}},
                upsert=True,
            )
        except Exception:  # noqa: BLE001 - a status write must never take the service down
            return False
        self.last = stamp
        return True


def consumer_lag(consumer: Any, *, timeout: float = 3.0) -> int | None:
    """Messages the consumer group has not committed yet, summed over its partitions. None when it cannot be known."""
    try:
        assignment = consumer.assignment()
        if not assignment:
            return None
        total = 0
        for partition in consumer.committed(assignment, timeout=timeout):
            low, high = consumer.get_watermark_offsets(partition, timeout=timeout, cached=False)
            position = partition.offset if partition.offset >= 0 else low  # no commit yet: everything since the start
            total += max(0, high - position)
        return total
    except Exception:  # noqa: BLE001 - lag is a nice-to-have: never let it stop detection
        return None
