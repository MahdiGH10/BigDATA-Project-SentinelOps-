"""Replay-safe baseline rule for normalized authentication events."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from ipaddress import ip_address

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pymongo.database import Database

THRESHOLD = 5
RULE = "failed-logins-per-ip"
RETENTION = timedelta(hours=48)
FUTURE_TOLERANCE = timedelta(minutes=5)


@dataclass(frozen=True)
class Failure:
    event_id: str
    ip: str
    at: datetime


def parse_failure(payload: object) -> Failure | None:
    if not isinstance(payload, dict):
        return None
    event, source = payload.get("event"), payload.get("source")
    if not isinstance(event, dict) or not isinstance(source, dict):
        return None
    if (event.get("category"), event.get("action"), event.get("outcome")) != (
        "authentication", "login", "failure",
    ):
        return None
    event_id, address, timestamp = event.get("id"), source.get("ip"), payload.get("@timestamp")
    if not isinstance(event_id, str) or not event_id or len(event_id) > 128:
        return None
    if not isinstance(address, str) or "%" in address or not isinstance(timestamp, str):
        return None
    try:
        address = str(ip_address(address))
        at = datetime.fromisoformat(timestamp)
    except ValueError:
        return None
    if at.tzinfo is None:
        return None
    return Failure(event_id, address, at.astimezone(UTC))


def window_start(at: datetime, seconds: int) -> datetime:
    epoch = int(at.timestamp())
    return datetime.fromtimestamp(epoch - epoch % seconds, tz=UTC)


class Detection:
    def __init__(self, db: Database, window_seconds: int):
        if not 1 <= window_seconds <= 3600:
            raise ValueError("DETECTION_WINDOW_SECONDS must be between 1 and 3600")
        self.windows = db["auth_detection_windows"]
        self.incidents = db["incidents"]
        self.window_seconds = window_seconds

    def setup(self) -> None:
        self.windows.create_index("expires_at", expireAfterSeconds=0)

    def record(self, failure: Failure, *, now: datetime) -> bool:
        if not now - RETENTION <= failure.at <= now + FUTURE_TOLERANCE:
            return False
        start = window_start(failure.at, self.window_seconds)
        end = start + timedelta(seconds=self.window_seconds)
        key = f"{RULE}:{self.window_seconds}:{int(start.timestamp())}:{failure.ip}"
        self.windows.update_one(
            {"_id": key},
            {"$setOnInsert": {"event_ids": [], "expires_at": end + RETENTION}},
            upsert=True,
        )
        # Limit the state to the first five distinct IDs. The update is atomic
        # even if two consumers overlap briefly during a rebalance.
        self.windows.update_one(
            {"_id": key, f"event_ids.{THRESHOLD - 1}": {"$exists": False}},
            {"$addToSet": {"event_ids": failure.event_id}},
        )
        state = self.windows.find_one({"_id": key})
        if state is None or len(state["event_ids"]) < THRESHOLD:
            return False
        result = self.incidents.update_one(
            {"_id": key},
            {"$setOnInsert": {
                "rule": RULE,
                "status": "open",
                "severity": "medium",
                "simulated": True,
                "source_ip": failure.ip,
                "window_start": start,
                "window_end": end,
                "event_ids": state["event_ids"],
                "created_at": now,
            }},
            upsert=True,
        )
        return result.upserted_id is not None
