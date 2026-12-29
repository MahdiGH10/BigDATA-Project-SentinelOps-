"""Time helpers. MongoDB's driver returns naive datetimes that are UTC: always go through utc() before comparing or printing."""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any


def utc(value: Any) -> datetime | None:
    if not isinstance(value, datetime):
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def iso(value: Any) -> str | None:
    moment = utc(value)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ") if moment else None


def now() -> datetime:
    return datetime.now(UTC)
