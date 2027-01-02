"""Log search over security-logs-* (SCRUM-24): validated parameters, Query DSL builder, detail, CSV export, history.

Nothing from the client is ever sent to Elasticsearch as a raw query: every parameter is validated against a whitelist
and turned into a fixed Query DSL shape (see build_request).
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import ipaddress
import logging
import re
import threading
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from typing import Any

from elastic_transport import TransportError
from elasticsearch import ApiError
from flask import Flask, current_app
from pymongo import ASCENDING, DESCENDING
from pymongo.errors import PyMongoError
from redis.exceptions import RedisError

from ..extensions import cache, es, mongo

log = logging.getLogger(__name__)

PAGE_SIZE = 50
MAX_RESULT_WINDOW = 10_000  # Elasticsearch default index.max_result_window
MAX_PAGE = MAX_RESULT_WINDOW // PAGE_SIZE
Q_MAX_LEN = 200
MAX_TOLERANT_TERMS = 8
MIN_TOLERANT_LENGTH = 4
LEVELS = ("DEBUG", "INFO", "WARN", "ERROR", "CRITICAL")
OUTCOMES = ("success", "failure")
SORTS = {"timestamp": "@timestamp", "level": "log.level", "service": "service.name"}
SEARCH_FIELDS = ["message", "user.name", "service.name", "host.name", "url.path"]
CSV_COLUMNS = ["timestamp", "level", "service", "host", "user", "source_ip", "country", "event_action",
               "event_outcome", "url_path", "message", "file_id", "event_id"]

_SERVICE = re.compile(r"[A-Za-z0-9._-]{1,64}")
_FILE_ID = re.compile(r"[0-9a-f]{32}")
_LOG_ID = re.compile(r"[A-Za-z0-9_-]{10,64}")
_DATE_ONLY = re.compile(r"\d{4}-\d{2}-\d{2}")
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


class SearchError(ValueError):
    """A request parameter is invalid (HTTP 400). The message names the parameter."""


class BackendError(Exception):
    """Elasticsearch or MongoDB is unavailable (HTTP 503)."""


@dataclass(frozen=True)
class SearchParams:
    q: str | None
    levels: tuple[str, ...]
    services: tuple[str, ...]
    ip: str | None
    user: str | None
    outcome: str | None
    file_id: str | None
    start: datetime
    end: datetime
    window_defaulted: bool
    sort: str  # e.g. "-timestamp"
    page: int
    record: bool = True  # False: do not save to search_history (widgets, sorting, paging)


def iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


# ---- parameter parsing ------------------------------------------------------------------------------------
def _clean(raw: str | None) -> str | None:
    raw = (raw or "").strip()
    return raw or None


def _list(raw: str | None, name: str, limit: int) -> list[str]:
    items = [part.strip() for part in (raw or "").split(",") if part.strip()]
    if len(items) > limit:
        raise SearchError(f"'{name}' accepts at most {limit} values")
    return items


def _levels(raw: str | None) -> tuple[str, ...]:
    out: list[str] = []
    for item in _list(raw, "level", len(LEVELS)):
        level = "WARN" if item.upper() == "WARNING" else item.upper()
        if level not in LEVELS:
            raise SearchError(f"'level' must be one of {', '.join(LEVELS)} (got '{item}')")
        if level not in out:
            out.append(level)
    return tuple(out)


def _services(raw: str | None) -> tuple[str, ...]:
    items = _list(raw, "service", 10)
    for item in items:
        if not _SERVICE.fullmatch(item):
            raise SearchError(f"'service' values may only contain letters, digits, '.', '_' and '-' (got '{item}')")
    return tuple(dict.fromkeys(items))


def parse_instant(raw: str, name: str, *, end_of_day: bool) -> datetime:
    try:
        if _DATE_ONLY.fullmatch(raw):
            day = datetime.fromisoformat(raw).date()
            return datetime.combine(day, time.max if end_of_day else time.min, tzinfo=UTC)
        value = datetime.fromisoformat(raw)
    except ValueError:
        raise SearchError(f"'{name}' must be an ISO-8601 date or datetime (got '{raw}')") from None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _window(args: Mapping[str, str], now: datetime, default_days: int, max_days: int) -> tuple[datetime, datetime, bool]:
    raw_from, raw_to = _clean(args.get("from")), _clean(args.get("to"))
    end = parse_instant(raw_to, "to", end_of_day=True) if raw_to else now
    start = parse_instant(raw_from, "from", end_of_day=False) if raw_from else end - timedelta(days=default_days)
    if start > end:
        raise SearchError("'from' must not be after 'to'")
    if end - start > timedelta(days=max_days):
        raise SearchError(f"the time window must not exceed {max_days} days (narrow 'from'/'to')")
    return start, end, not (raw_from and raw_to)


def _page(raw: str | None) -> int:
    if raw is None or not raw.strip():
        return 1
    try:
        page = int(raw)
    except ValueError:
        raise SearchError("'page' must be an integer") from None
    if not 1 <= page <= MAX_PAGE:
        raise SearchError(f"'page' must be between 1 and {MAX_PAGE} (beyond that, narrow the filters or use the export)")
    return page


def _plain_words(q: str) -> list[str]:
    words = q.split()
    if 0 < len(words) <= MAX_TOLERANT_TERMS and all(word.isalpha() for word in words):
        return words
    return []


def _sort(raw: str | None, q: str | None) -> str:
    raw = _clean(raw) or ("relevance" if q and _plain_words(q) else "-timestamp")
    if raw != "relevance" and (raw.lstrip("-") not in SORTS or raw.startswith("--")):
        raise SearchError(f"'sort' must be relevance or one of {', '.join(SORTS)} (optionally prefixed with '-')")
    return raw


def _record(raw: str | None) -> bool:
    raw = (_clean(raw) or "true").lower()
    if raw not in ("true", "false"):
        raise SearchError("'record' must be true or false")
    return raw == "true"


def parse_params(args: Mapping[str, str], *, now: datetime | None = None, default_days: int = 30,
                 max_days: int = 90, with_page: bool = True) -> SearchParams:
    """Validate the query string. Unknown parameters are ignored."""
    now = now or datetime.now(UTC)
    q = _clean(args.get("q"))
    if q and len(q) > Q_MAX_LEN:
        raise SearchError(f"'q' must be at most {Q_MAX_LEN} characters")

    ip = _clean(args.get("ip"))
    if ip:
        try:
            ip = str(ipaddress.ip_address(ip))
        except ValueError:
            raise SearchError(f"'ip' must be a valid IPv4 or IPv6 address (got '{ip}')") from None
    user = _clean(args.get("user"))
    if user and len(user) > 64:
        raise SearchError("'user' must be at most 64 characters")
    outcome = _clean(args.get("outcome"))
    if outcome and outcome.lower() not in OUTCOMES:
        raise SearchError(f"'outcome' must be one of {', '.join(OUTCOMES)}")
    file_id = _clean(args.get("file_id"))
    if file_id and not _FILE_ID.fullmatch(file_id):
        raise SearchError("'file_id' must be 32 lowercase hex characters")

    start, end, defaulted = _window(args, now, default_days, max_days)
    return SearchParams(
        q=q, levels=_levels(args.get("level")), services=_services(args.get("service")), ip=ip, user=user,
        outcome=outcome.lower() if outcome else None, file_id=file_id, start=start, end=end,
        window_defaulted=defaulted, sort=_sort(args.get("sort"), q), page=_page(args.get("page")) if with_page else 1,
        record=_record(args.get("record")),
    )


# ---- Query DSL --------------------------------------------------------------------------------------------
def _exact_text(q: str) -> dict[str, Any]:
    return {"simple_query_string": {
        "query": q, "fields": SEARCH_FIELDS, "default_operator": "and", "lenient": True,
    }}


def _text_query(q: str) -> dict[str, Any]:
    exact = _exact_text(q)
    words = _plain_words(q)
    if not any(len(word) >= MIN_TOLERANT_LENGTH for word in words):
        return exact

    terms = []
    for index, word in enumerate(words):
        choices = [_exact_text(word)]
        if len(word) >= MIN_TOLERANT_LENGTH:
            choices.append({"match": {"message": {
                "query": word, "fuzziness": "AUTO", "max_expansions": 20,
            }}})
            if index == len(words) - 1:
                choices.append({"match_bool_prefix": {"message": word}})
        terms.append({"bool": {"should": choices, "minimum_should_match": 1}})

    # Fixed weights put all exact hits ahead of approximate hits when sorting
    # by relevance, regardless of how often an approximate term occurs.
    return {"bool": {"should": [
        {"constant_score": {"filter": exact, "boost": 2}},
        {"constant_score": {"filter": {"bool": {"filter": terms}}}},
    ], "minimum_should_match": 1}}


def build_request(p: SearchParams, *, size: int, offset: int) -> dict[str, Any]:
    """Keyword arguments for Elasticsearch.search(). Only whitelisted fields can appear in the query."""
    filters: list[dict[str, Any]] = [{"range": {"@timestamp": {"gte": iso(p.start), "lte": iso(p.end)}}}]
    if p.levels:
        filters.append({"terms": {"log.level": list(p.levels)}})
    if p.services:
        filters.append({"terms": {"service.name": list(p.services)}})
    for field, value in (("source.ip", p.ip), ("user.name", p.user), ("event.outcome", p.outcome),
                         ("file.id", p.file_id)):
        if value:
            filters.append({"term": {field: value}})
    query: dict[str, Any] = {"filter": filters}
    if p.q:
        query["must"] = [_text_query(p.q)]
    if p.sort == "relevance":
        order = [{"_score": {"order": "desc"}}, {"@timestamp": {"order": "desc"}}]
    else:
        direction = "desc" if p.sort.startswith("-") else "asc"
        order = [{SORTS[p.sort.lstrip("-")]: {"order": direction}}]
    order.append({"event.id": {"order": "asc"}})
    return {
        "index": current_app.config["INDEX_PATTERN"],
        "query": {"bool": query},
        "sort": order,
        "from_": offset,
        "size": size,
        "track_total_hits": True,
    }


def _run(request: dict[str, Any], *, timeout: float | None = None) -> dict[str, Any]:
    client = es().options(request_timeout=timeout) if timeout else es()
    try:
        return client.search(**request)
    except TransportError as exc:
        log.warning("search failed, Elasticsearch unreachable: %s", exc)
        raise BackendError("Elasticsearch is unavailable") from exc
    except ApiError as exc:
        log.error("search rejected by Elasticsearch: %s", exc)
        raise BackendError("Elasticsearch rejected the query") from exc


def _window_view(p: SearchParams) -> dict[str, Any]:
    return {"from": iso(p.start), "to": iso(p.end), "defaulted": p.window_defaulted}


def search(p: SearchParams, *, user_id: str, role: str) -> dict[str, Any]:
    request = build_request(p, size=PAGE_SIZE, offset=(p.page - 1) * PAGE_SIZE)
    identity = json.dumps([user_id, role, request, p.window_defaulted], sort_keys=True)
    key = "cache:search:" + hashlib.sha256(identity.encode()).hexdigest()
    try:
        raw = cache().get(key)
        if raw:
            result = json.loads(raw)
            if (isinstance(result, dict) and result.get("window") == _window_view(p)
                    and result.get("page") == p.page and result.get("page_size") == PAGE_SIZE
                    and isinstance(result.get("items"), list) and isinstance(result.get("total"), int)
                    and isinstance(result.get("took_ms"), int)):
                log.info("search cache hit")
                return result
    except (RedisError, ValueError, TypeError):
        log.warning("search cache read failed")
    log.info("search cache miss")
    resp = _run(request)
    hits = resp["hits"]
    result = {
        "items": [{"id": h["_id"], **h["_source"]} for h in hits["hits"]],
        "total": hits["total"]["value"], "page": p.page, "page_size": PAGE_SIZE,
        "took_ms": resp["took"], "window": _window_view(p),
    }
    if not resp.get("timed_out") and not resp.get("_shards", {}).get("failed") and hits["total"]["relation"] == "eq":
        try:
            cache().set(key, json.dumps(result), ex=60)
        except RedisError:
            log.warning("search cache write failed")
    return result


def get_log(log_id: str) -> dict[str, Any] | None:
    if not _LOG_ID.fullmatch(log_id):
        return None
    resp = _run({"index": current_app.config["INDEX_PATTERN"], "query": {"ids": {"values": [log_id]}}, "size": 1})
    hits = resp["hits"]["hits"]
    return {"id": hits[0]["_id"], **hits[0]["_source"]} if hits else None


# ---- CSV export -------------------------------------------------------------------------------------------
def _cell(value: Any) -> str:
    text = "" if value is None else str(value)
    return "'" + text if text.startswith(_FORMULA_START) else text  # CSV/formula injection guard


def _dig(src: Mapping[str, Any], *path: str) -> Any:
    for key in path:
        if not isinstance(src, Mapping):
            return None
        src = src.get(key)  # type: ignore[assignment]
    return src


def csv_row(src: Mapping[str, Any]) -> list[str]:
    values = [src.get("@timestamp"), _dig(src, "log", "level"), _dig(src, "service", "name"), _dig(src, "host", "name"),
              _dig(src, "user", "name"), _dig(src, "source", "ip"), _dig(src, "source", "geo", "country_iso_code"),
              _dig(src, "event", "action"), _dig(src, "event", "outcome"), _dig(src, "url", "path"),
              src.get("message"), _dig(src, "file", "id"), _dig(src, "event", "id")]
    return [_cell(v) for v in values]


def export(p: SearchParams) -> tuple[Iterator[str], int, bool]:
    """Fetch up to LOGS_EXPORT_MAX_ROWS hits and return (CSV chunks, exact total, truncated)."""
    cap = min(current_app.config["LOGS_EXPORT_MAX_ROWS"], MAX_RESULT_WINDOW)
    resp = _run(build_request(p, size=cap, offset=0), timeout=30)
    total = resp["hits"]["total"]["value"]
    sources = [h["_source"] for h in resp["hits"]["hits"]]

    def chunks() -> Iterator[str]:
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(CSV_COLUMNS)
        for src in sources:
            writer.writerow(csv_row(src))
            if buf.tell() > 64 * 1024:
                yield buf.getvalue()
                buf.seek(0)
                buf.truncate()
        yield buf.getvalue()

    return chunks(), total, total > len(sources)


# ---- search history ---------------------------------------------------------------------------------------
def history_doc(p: SearchParams, total: int, took_ms: int, user_id: str) -> dict[str, Any]:
    return {
        "user_id": user_id,  # the signed-in user's immutable ID: history is private to its owner
        "query": p.q,
        "filters": {"level": list(p.levels), "service": list(p.services), "ip": p.ip, "user": p.user,
                    "outcome": p.outcome, "file_id": p.file_id, "from": iso(p.start), "to": iso(p.end)},
        "sort": p.sort, "page": p.page, "hits": total, "took_ms": took_ms, "created_at": datetime.now(UTC),
    }


def _save_history(app: Flask, doc: dict[str, Any]) -> None:
    """Best effort: a Mongo problem is logged and never reaches the search response."""
    try:
        with app.app_context():
            col = mongo()["search_history"]
            if not app.extensions.get("search_history_index"):
                col.create_index([("user_id", ASCENDING), ("created_at", DESCENDING)])
                app.extensions["search_history_index"] = True
            col.insert_one(doc)
    except PyMongoError as exc:
        log.warning("could not save search history: %s", exc)


def save_history(p: SearchParams, total: int, took_ms: int, user_id: str) -> None:
    app = current_app._get_current_object()
    doc = history_doc(p, total, took_ms, user_id)
    if app.config["HISTORY_ASYNC"]:
        threading.Thread(target=_save_history, args=(app, doc), daemon=True).start()
    else:
        _save_history(app, doc)


def list_history(limit: int, user_id: str) -> list[dict[str, Any]]:
    """Only this user's searches. Entries saved before sign-in existed carry no user_id and belong to nobody."""
    try:
        docs = mongo()["search_history"].find({"user_id": user_id}).sort("created_at", DESCENDING).limit(limit)
        items = []
        for doc in docs:
            item = {k: v for k, v in doc.items() if k not in ("_id", "user_id")}  # the owner is implicit: it is your history
            if isinstance(item.get("created_at"), datetime):
                item["created_at"] = iso(item["created_at"].replace(tzinfo=item["created_at"].tzinfo or UTC))
            items.append(item)
        return items
    except PyMongoError as exc:
        log.error("could not read search history: %s", exc)
        raise BackendError("MongoDB is unavailable") from exc
