"""Incident workflow and statistics (SCRUM-41, Module G): acknowledge, resolve, comment, MTTA/MTTR, alerts per day.

Every change is ONE atomic update that sets the new state AND appends a timeline entry with who did it and when, so a change that
succeeded can never lack its audit entry. A change is only applied if the incident is still in the state the caller saw: two people
acting at once cannot both win (the second gets a 409).
"""
from __future__ import annotations

import logging
from collections import Counter
from datetime import datetime, timedelta
from statistics import mean, median
from typing import Any

from pymongo import DESCENDING, ReturnDocument
from pymongo.errors import PyMongoError

from ..extensions import mongo
from ..timeutil import iso, utc

log = logging.getLogger(__name__)

STATUSES = ("open", "acknowledged", "resolved")
SEVERITIES = ("low", "medium", "high", "critical")
MAX_NOTE = 2000
MAX_TIMELINE = 500
MAX_STATS_DAYS = 90
RESPONSE_SLA = timedelta(minutes=15)  # an open incident nobody has acknowledged for this long is a warning


class IncidentError(Exception):
    status = 400
    name = "Bad Request"


class NotFound(IncidentError):
    status, name = 404, "Not Found"


class Conflict(IncidentError):
    status, name = 409, "Conflict"


class Unavailable(IncidentError):
    status, name = 503, "Service Unavailable"


def _col():
    return mongo()["incidents"]


def _clean(text: Any, field: str, *, required: bool) -> str:
    if text is None and not required:
        return ""
    if not isinstance(text, str):
        raise IncidentError(f"'{field}' must be text")
    text = text.strip()
    if required and not text:
        raise IncidentError(f"'{field}' must not be empty")
    if len(text) > MAX_NOTE:
        raise IncidentError(f"'{field}' must have at most {MAX_NOTE} characters")
    return text


def _entry(kind: str, user: Any, at: datetime, text: str = "") -> dict[str, Any]:
    entry = {"at": at, "type": kind, "by": user.id, "username": user.username}
    if text:
        entry["text"] = text
    return entry


def _apply(incident_id: str, allowed: tuple[str, ...] | None, changes: dict[str, Any], entry: dict[str, Any]) -> dict[str, Any]:
    flt: dict[str, Any] = {"_id": incident_id, f"timeline.{MAX_TIMELINE - 1}": {"$exists": False}}
    if allowed is not None:
        flt["status"] = {"$in": list(allowed)}
    try:
        updated = _col().find_one_and_update(flt, {"$set": changes, "$push": {"timeline": entry}}, return_document=ReturnDocument.AFTER)
        if updated is not None:
            return updated
        current = _col().find_one({"_id": incident_id}, {"status": 1, "timeline": {"$slice": 0}})
    except PyMongoError as exc:
        log.error("incident update failed: %s", type(exc).__name__)
        raise Unavailable("MongoDB is unavailable") from exc
    if current is None:
        raise NotFound("Unknown incident")
    if allowed is not None and current.get("status") not in allowed:
        raise Conflict(f"The incident is already {current.get('status')}")
    raise Conflict(f"The incident already has {MAX_TIMELINE} timeline entries")


def acknowledge(incident_id: str, user: Any, *, at: datetime) -> dict[str, Any]:
    return _apply(incident_id, ("open",), {"status": "acknowledged", "acknowledged_at": at, "acknowledged_by": user.id,
                                           "acknowledged_by_name": user.username}, _entry("acknowledged", user, at))


def resolve(incident_id: str, user: Any, note: Any, *, at: datetime) -> dict[str, Any]:
    text = _clean(note, "note", required=False)
    return _apply(incident_id, ("open", "acknowledged"),
                  {"status": "resolved", "resolved_at": at, "resolved_by": user.id, "resolved_by_name": user.username,
                   "resolution": text}, _entry("resolved", user, at, text))


def comment(incident_id: str, user: Any, text: Any, *, at: datetime) -> dict[str, Any]:
    return _apply(incident_id, None, {"last_comment_at": at}, _entry("comment", user, at, _clean(text, "text", required=True)))


def public(doc: dict[str, Any]) -> dict[str, Any]:
    """An incident as the API shows it: ids and times as text, the timeline in order."""
    out = {k: v for k, v in doc.items() if k not in ("_id", "timeline")}
    out["id"] = doc["_id"]
    for key, value in list(out.items()):
        if isinstance(value, datetime):
            out[key] = iso(value)
    out["timeline"] = [{**{k: v for k, v in e.items() if k != "at"}, "at": iso(e.get("at"))} for e in doc.get("timeline", [])]
    return out


def get(incident_id: str) -> dict[str, Any]:
    try:
        doc = _col().find_one({"_id": incident_id})
    except PyMongoError as exc:
        raise Unavailable("MongoDB is unavailable") from exc
    if doc is None:
        raise NotFound("Unknown incident")
    return doc


def listing(*, status: str | None, severity: str | None, limit: int) -> list[dict[str, Any]]:
    query: dict[str, Any] = {}
    if status:
        if status not in STATUSES:
            raise IncidentError(f"'status' must be one of: {', '.join(STATUSES)}")
        query["status"] = status
    if severity:
        if severity not in SEVERITIES:
            raise IncidentError(f"'severity' must be one of: {', '.join(SEVERITIES)}")
        query["severity"] = severity
    try:
        return list(_col().find(query, {"timeline": 0}).sort([("created_at", DESCENDING), ("_id", DESCENDING)]).limit(limit))
    except PyMongoError as exc:
        raise Unavailable("MongoDB is unavailable") from exc


# ---- statistics (pure functions over documents, so they are easy to test) ---------------------------------------------
def _seconds(later: Any, earlier: Any) -> float | None:
    a, b = utc(later), utc(earlier)
    return (a - b).total_seconds() if a and b and a >= b else None


def summarize(docs: list[dict[str, Any]], *, now: datetime, days: int) -> dict[str, Any]:
    """KPIs for incidents created in the window: counts, alerts per day, top rules, MTTA and MTTR."""
    per_day: dict[str, Counter] = {}
    for offset in range(days):
        per_day[(now - timedelta(days=days - 1 - offset)).strftime("%Y-%m-%d")] = Counter()
    by_status, by_severity, by_rule = Counter(), Counter(), Counter()
    ttr, tta, overdue = [], [], 0
    for doc in docs:
        created = utc(doc.get("created_at"))
        if created is None:
            continue
        day = created.strftime("%Y-%m-%d")
        severity = doc.get("severity") or "unknown"
        if day in per_day:
            per_day[day][severity] += 1
        by_status[doc.get("status", "open")] += 1
        by_severity[severity] += 1
        by_rule[doc.get("rule", "unknown")] += 1
        if (value := _seconds(doc.get("resolved_at"), created)) is not None:
            ttr.append(value)
        if (value := _seconds(doc.get("acknowledged_at"), created)) is not None:
            tta.append(value)
        if doc.get("status", "open") == "open" and now - created > RESPONSE_SLA:
            overdue += 1

    def stat(values: list[float]) -> dict[str, Any]:
        if not values:
            return {"count": 0, "mean_s": None, "median_s": None, "max_s": None}
        return {"count": len(values), "mean_s": round(mean(values)), "median_s": round(median(values)), "max_s": round(max(values))}

    return {
        "window_days": days, "total": len(docs),
        "by_status": {s: by_status.get(s, 0) for s in STATUSES},
        "by_severity": {s: by_severity.get(s, 0) for s in SEVERITIES},
        "per_day": [{"date": d, **{s: c.get(s, 0) for s in SEVERITIES}, "total": sum(c.values())} for d, c in per_day.items()],
        "top_rules": [{"rule": r, "count": n} for r, n in by_rule.most_common(10)],
        "mttr": stat(ttr), "mtta": stat(tta), "unacknowledged_overdue": overdue,
    }


def stats(days: int, *, now: datetime) -> dict[str, Any]:
    if not 1 <= days <= MAX_STATS_DAYS:
        raise IncidentError(f"'days' must be between 1 and {MAX_STATS_DAYS}")
    since = (now - timedelta(days=days - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
    try:
        docs = list(_col().find({"created_at": {"$gte": since}},
                                {"created_at": 1, "severity": 1, "status": 1, "rule": 1, "resolved_at": 1,
                                 "acknowledged_at": 1}).limit(20000))
    except PyMongoError as exc:
        raise Unavailable("MongoDB is unavailable") from exc
    return summarize(docs, now=now, days=days)
