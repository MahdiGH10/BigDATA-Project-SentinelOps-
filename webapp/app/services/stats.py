"""Overview numbers and chart series (SCRUM-25).

KPIs are all-time plus "today" (UTC day); chart series cover the last `days` days in daily buckets (zero-filled).
Honest by construction: if Elasticsearch cannot answer there is no response body of zeros, only an error; if only MongoDB
is down the file counts are `null` with a warning and the (partial) result is not cached.
"""
from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from datetime import UTC, datetime, time, timedelta
from typing import Any

from elastic_transport import TransportError
from elasticsearch import ApiError
from flask import current_app
from pymongo.errors import PyMongoError
from redis.exceptions import RedisError

from ..extensions import cache, es, mongo

log = logging.getLogger(__name__)

ERROR_LEVELS = ("ERROR", "CRITICAL")
TOP_N = 10
SERVICES_N = 50  # the search page builds its service filter from this list


class StatsBadRequest(ValueError):
    """Invalid query parameter (HTTP 400)."""


class StatsUnavailable(Exception):
    """Elasticsearch cannot answer (HTTP 503)."""


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_days(raw: str | None, default: int, maximum: int) -> int:
    if raw is None or not raw.strip():
        return default
    try:
        days = int(raw)
    except ValueError:
        raise StatsBadRequest("'days' must be an integer") from None
    if not 1 <= days <= maximum:
        raise StatsBadRequest(f"'days' must be between 1 and {maximum}")
    return days


def build_request(now: datetime, days: int) -> dict[str, Any]:
    today = datetime.combine(now.astimezone(UTC).date(), time.min, tzinfo=UTC)
    first = today - timedelta(days=days - 1)
    since_today = {"range": {"@timestamp": {"gte": _iso(today)}}}
    # Outcome figures are *authentication* KPIs: firewall, file and admin events also carry an outcome and must not count.
    auth = {"term": {"event.category": "authentication"}}
    failure = {"bool": {"filter": [auth, {"term": {"event.outcome": "failure"}}]}}
    success = {"bool": {"filter": [auth, {"term": {"event.outcome": "success"}}]}}
    outcomes = {"terms": {"field": "event.outcome", "size": 10}}
    return {
        "index": current_app.config["INDEX_PATTERN"],
        "size": 0,
        "track_total_hits": True,
        "aggs": {
            "today": {"filter": since_today},
            "errors": {"filter": {"terms": {"log.level": list(ERROR_LEVELS)}}, "aggs": {"today": {"filter": since_today}}},
            "auth": {"filter": auth, "aggs": {"outcomes": outcomes}},  # all-time, for the success rate
            "window": {
                "filter": {"range": {"@timestamp": {"gte": _iso(first), "lte": _iso(now)}}},
                "aggs": {
                    "per_day": {
                        "date_histogram": {"field": "@timestamp", "calendar_interval": "day", "format": "yyyy-MM-dd",
                                           "min_doc_count": 0,
                                           "extended_bounds": {"min": first.strftime("%Y-%m-%d"),
                                                               "max": today.strftime("%Y-%m-%d")}},
                        "aggs": {"failures": {"filter": failure}, "successes": {"filter": success}},
                    },
                    "levels": {"terms": {"field": "log.level", "size": TOP_N}},
                    "services": {"terms": {"field": "service.name", "size": SERVICES_N}},
                    "auth": {"filter": auth, "aggs": {"outcomes": outcomes}},
                    "failing_ips": {"filter": failure, "aggs": {"top": {"terms": {"field": "source.ip", "size": TOP_N}}}},
                    "countries": {"terms": {"field": "source.geo.country_iso_code", "size": TOP_N}},
                },
            },
        },
    }


def _counts(buckets: list[Mapping[str, Any]]) -> dict[str, int]:
    return {b["key"]: b["doc_count"] for b in buckets}


def _from_es(resp: Mapping[str, Any], now: datetime, days: int) -> dict[str, Any]:
    aggs = resp["aggregations"]
    all_outcomes = _counts(aggs["auth"]["outcomes"]["buckets"])
    known = all_outcomes.get("success", 0) + all_outcomes.get("failure", 0)
    window = aggs["window"]
    in_window = _counts(window["auth"]["outcomes"]["buckets"])
    unknown = window["auth"]["doc_count"] - in_window.get("success", 0) - in_window.get("failure", 0)
    first = (now - timedelta(days=days - 1)).astimezone(UTC).date()
    return {
        "kpis": {
            "total_logs": resp["hits"]["total"]["value"],
            "logs_today": aggs["today"]["doc_count"],
            "logs_with_errors": aggs["errors"]["doc_count"],
            "logs_with_errors_today": aggs["errors"]["today"]["doc_count"],
            "auth_success_rate": round(all_outcomes.get("success", 0) / known, 4) if known else None,
        },
        "window": {"days": days, "from": first.isoformat(), "to": now.astimezone(UTC).date().isoformat()},
        "series": {
            "logs_per_day": [{"date": b["key_as_string"], "total": b["doc_count"], "failures": b["failures"]["doc_count"],
                              "successes": b["successes"]["doc_count"]}
                             for b in window["per_day"]["buckets"]],
            "by_level": [{"key": b["key"], "count": b["doc_count"]} for b in window["levels"]["buckets"]],
            "by_service": [{"key": b["key"], "count": b["doc_count"]} for b in window["services"]["buckets"]],
            "by_outcome": [{"key": "success", "count": in_window.get("success", 0)},
                           {"key": "failure", "count": in_window.get("failure", 0)},
                           {"key": "unknown", "count": unknown}],
            "top_failing_ips": [{"ip": b["key"], "count": b["doc_count"]} for b in window["failing_ips"]["top"]["buckets"]],
            "top_countries": [{"country": b["key"], "count": b["doc_count"]} for b in window["countries"]["buckets"]],
        },
    }


def _uploads() -> tuple[int, dict[str, int]]:
    col = mongo()["uploads"]
    by_status = {row["_id"]: row["n"] for row in col.aggregate([{"$group": {"_id": "$status", "n": {"$sum": 1}}}])}
    return col.count_documents({}), by_status


def _cache_key(days: int) -> str:
    return f"cache:stats:v4:days={days}"  # v4: outcome figures count authentication events only


def _cache_get(days: int) -> dict[str, Any] | None:
    try:
        raw = cache().get(_cache_key(days))
        return json.loads(raw) if raw else None
    except (RedisError, ValueError) as exc:
        log.warning("stats cache read failed: %s", exc)
        return None


def _cache_set(days: int, payload: dict[str, Any]) -> None:
    try:
        cache().set(_cache_key(days), json.dumps(payload), ex=current_app.config["STATS_CACHE_TTL_S"])
    except RedisError as exc:
        log.warning("stats cache write failed: %s", exc)


def get_stats(days: int, now: datetime | None = None) -> dict[str, Any]:
    cached = _cache_get(days)
    if cached is not None:
        return {**cached, "cached": True}

    now = now or datetime.now(UTC)
    try:
        resp = es().search(**build_request(now, days))
    except (TransportError, ApiError) as exc:
        log.warning("stats failed, Elasticsearch unavailable: %s", exc)
        raise StatsUnavailable("Elasticsearch is unavailable") from exc

    body = _from_es(resp, now, days)
    warnings: list[str] = []
    try:
        files_uploaded, by_status = _uploads()
    except PyMongoError as exc:
        log.warning("stats: MongoDB unavailable, file counts omitted: %s", exc)
        files_uploaded, by_status = None, None
        warnings.append("mongodb unavailable: file counts omitted")
    body["kpis"]["files_uploaded"] = files_uploaded
    body["files"] = {"by_status": by_status}
    body["warnings"] = warnings
    body["generated_at"] = _iso(now)
    if not warnings:  # never cache a partial answer
        _cache_set(days, body)
    return {**body, "cached": False}
