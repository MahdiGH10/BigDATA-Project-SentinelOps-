"""OpenAPI 3.0 description of the SentinelOps API (SCRUM-34).

Hand-written, but every enum and limit comes from the code that enforces it, and tests fail if a route or a query parameter
is missing here. Export the committed copy with:  python -m app.openapi > ../docs/api/openapi.json
"""
from __future__ import annotations

import json
import sys
from collections.abc import Mapping
from typing import Any

from .access import ALL_PERMISSIONS, ROLES
from .services.search import (
    CSV_COLUMNS,
    LEVELS,
    MAX_PAGE,
    OUTCOMES,
    PAGE_SIZE,
    Q_MAX_LEN,
    SORTS,
)
from .services.uploads import SORT_FIELDS, STATUSES
from .services.validation import CSV_HEADER, FORMAT_BY_EXT, MAX_WARNINGS, PREVIEW_ROWS

# Values used for the exported file, independent of the environment variables of whoever exports it.
DOC_DEFAULTS = {
    "MAX_CONTENT_LENGTH": 50 * 1024 * 1024, "LOGS_DEFAULT_WINDOW_DAYS": 30, "LOGS_MAX_WINDOW_DAYS": 90,
    "LOGS_EXPORT_MAX_ROWS": 10_000, "STATS_DEFAULT_DAYS": 30, "STATS_MAX_DAYS": 90,
}

FILE_ID = "4648678766e24dfab088b9c8da9d3e87"
LOG_ID = "klbyD6IBcATpfrfTnN58"
WHEN = "2026-11-21T23:45:54Z"


# ---- small builders ---------------------------------------------------------------------------------------
def _ref(name: str) -> dict[str, str]:
    return {"$ref": f"#/components/schemas/{name}"}


def _obj(properties: dict[str, Any], *, required: list[str] | None = None, extra: bool = False) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "required": list(properties) if required is None else required,
            "additionalProperties": extra}


def _arr(items: dict[str, Any]) -> dict[str, Any]:
    return {"type": "array", "items": items}


def _s(**kw: Any) -> dict[str, Any]:
    return {"type": "string", **kw}


def _i(**kw: Any) -> dict[str, Any]:
    return {"type": "integer", **kw}


def _query(name: str, schema: dict[str, Any], description: str, example: Any = None) -> dict[str, Any]:
    param = {"name": name, "in": "query", "required": False, "schema": schema, "description": description}
    if example is not None:
        param["example"] = example
    return param


def _path(name: str, description: str, example: str) -> dict[str, Any]:
    return {"name": name, "in": "path", "required": True, "schema": _s(), "description": description, "example": example}


def _json(description: str, schema: dict[str, Any], example: Any = None) -> dict[str, Any]:
    media: dict[str, Any] = {"schema": schema}
    if example is not None:
        media["example"] = example
    return {"description": description, "content": {"application/json": media}}


def _error(description: str, name: str, detail: str) -> dict[str, Any]:
    return _json(description, _ref("Error"), {"error": name, "detail": detail})


def _bad(detail: str) -> dict[str, Any]:
    return _error("Invalid input", "Bad Request", detail)


def _unavailable(detail: str) -> dict[str, Any]:
    return _error("A dependency is unavailable", "Service Unavailable", detail)


def _op(tag: str, summary: str, responses: dict[str, Any], **kw: Any) -> dict[str, Any]:
    return {"tags": [tag], "summary": summary, "responses": responses, **kw}


def _upload_body() -> dict[str, Any]:
    schema = {"type": "object", "required": ["file"], "properties": {
        "file": _s(format="binary", description=f"Log file: {', '.join(sorted(FORMAT_BY_EXT))}"),
        "format": _s(enum=sorted(FORMAT_BY_EXT.values()), description="Optional; must match the file extension"),
    }}
    return {"required": True, "content": {"multipart/form-data": {"schema": schema}}}


# ---- schemas ----------------------------------------------------------------------------------------------
def _schemas() -> dict[str, Any]:
    warning = _obj({"line": _i(), "problem": _s()})
    nullable_time = _s(format="date-time", nullable=True)
    counted = lambda key: _arr(_obj({key: _s(), "count": _i()}))
    upload = _obj({
        "file_id": _s(pattern="^[0-9a-f]{32}$"), "original_name": _s(), "format": _s(enum=sorted(FORMAT_BY_EXT.values())),
        "size_bytes": _i(), "sha256": _s(), "rows_total": _i(), "rows_invalid": _i(), "status": _s(enum=list(STATUSES)),
        "error": _s(nullable=True), "created_at": _s(format="date-time"), "queued_at": nullable_time,
        "rows_indexed": _i(), "rows_rejected": _i(), "progress_at": nullable_time, "indexed_at": nullable_time,
        "reconciled_at": nullable_time,
    }, required=["file_id", "original_name", "format", "size_bytes", "rows_total", "status", "created_at"])
    log_item = _obj({
        "id": _s(), "@timestamp": _s(format="date-time"),
        "log": {"type": "object"}, "event": {"type": "object"}, "source": {"type": "object"},
        "destination": {"type": "object"}, "user": {"type": "object"}, "service": {"type": "object"},
        "host": {"type": "object"}, "url": {"type": "object"}, "message": _s(), "file": {"type": "object"},
        "tags": _arr(_s()),
    }, required=["id", "@timestamp"])
    check = _obj({"status": _s(enum=["up", "degraded", "down"]), "latency_ms": {"type": "number"},
                  "detail": _s(nullable=True)})
    dependencies = ["elasticsearch", "mongodb", "redis", "logstash"]
    return {
        "Error": _obj({"error": _s(), "detail": _s()}),
        "Warning": warning,
        "FilePreview": _obj({
            "filename": _s(), "format": _s(), "size_bytes": _i(), "rows_total": _i(), "rows_invalid": _i(),
            "preview": _arr({"type": "object"}), "warnings": _arr(_ref("Warning")),
        }),
        "UploadAccepted": _obj({
            "id": _s(), "status": _s(enum=["queued", "validated"]), "format": _s(), "filename": _s(), "size_bytes": _i(),
            "rows_total": _i(), "rows_invalid": _i(), "warnings": _arr(_ref("Warning")),
        }),
        "Upload": upload,
        "UploadPage": _obj({"items": _arr(_ref("Upload")), "total": _i(), "page": _i(), "page_size": _i()}),
        "LogEvent": log_item,
        "Window": _obj({"from": _s(format="date-time"), "to": _s(format="date-time"), "defaulted": {"type": "boolean"}}),
        "SearchResult": _obj({
            "items": _arr(_ref("LogEvent")), "total": _i(), "page": _i(), "page_size": _i(), "took_ms": _i(),
            "window": _ref("Window"),
        }),
        "AuthUser": _obj({
            "id": _s(), "username": _s(), "role": _s(enum=list(ROLES)),
            "permissions": _arr(_s(enum=sorted(ALL_PERMISSIONS))),
        }, required=["id", "username", "role", "permissions"]),
        "AuthSession": _obj({
            "authenticated": {"type": "boolean"}, "user": {"allOf": [_ref("AuthUser")], "nullable": True},
            "csrf_token": _s(),
        }),
        "LoginRequest": _obj({"username": _s(), "password": _s(format="password")}, required=["username", "password"]),
        "LoginResult": _obj({"user": _ref("AuthUser"), "csrf_token": _s()}),
        "SignedOut": _obj({"signed_out": {"type": "boolean"}}),
        "Check": _obj({"id": _s(), "label": _s(), "status": _s(enum=["ok", "warn", "fail", "off"]), "detail": _s()}),
        "AlertHealth": _obj({
            "generated_at": _s(format="date-time"), "overall": _s(enum=["ok", "warn", "fail", "off"]), "open_incidents": _i(),
            "checks": _arr(_ref("Check")), "channels": {"type": "object"}, "notifications": {"type": "object"},
            "coverage": {"type": "object"}, "todo": _arr({"type": "object"}),
        }),
        "AlertStats": _obj({
            "window_days": _i(), "total": _i(), "by_status": {"type": "object"}, "by_severity": {"type": "object"},
            "per_day": _arr({"type": "object"}), "top_rules": _arr({"type": "object"}), "mttr": {"type": "object"},
            "mtta": {"type": "object"}, "unacknowledged_overdue": _i(),
        }),
        "Notification": _obj({
            "id": _s(), "incident_id": _s(nullable=True), "channel": _s(enum=["email", "webhook"]), "rule": _s(), "severity": _s(),
            "source_ip": _s(nullable=True), "status": _s(enum=["pending", "sending", "sent", "failed", "suppressed"]),
            "attempts": _i(), "last_error": _s(nullable=True), "test": {"type": "boolean"}, "created_at": _s(format="date-time"),
            "attempt_log": _arr(_obj({"at": _s(format="date-time"), "ok": {"type": "boolean"}, "error": _s(nullable=True)})),
            "sent_at": _s(format="date-time", nullable=True), "next_attempt_at": _s(format="date-time", nullable=True),
        }),
        "NotificationList": _obj({"items": _arr(_ref("Notification"))}),
        "NotificationAccepted": _obj({"id": _s(), "status": _s()}),
        "Incident": _obj({
            "id": _s(), "rule": _s(), "status": _s(enum=["open", "acknowledged", "resolved"]),
            "severity": _s(enum=["low", "medium", "high", "critical"]), "source_ip": _s(), "created_at": _s(format="date-time"),
            "timeline": _arr(_obj({"type": _s(enum=["acknowledged", "resolved", "comment"]), "by": _s(), "username": _s(),
                                   "text": _s(), "at": _s(format="date-time")})),
        }),
        "IncidentList": _obj({"items": _arr(_ref("Incident"))}),
        "IncidentNote": _obj({"note": _s(maxLength=2000)}),
        "IncidentComment": _obj({"text": _s(maxLength=2000)}, required=["text"]),
        "TestChannel": _obj({"channel": _s(enum=["email", "webhook"])}, required=["channel"]),
        "MlOverview": _obj({
            "generated_at": _s(format="date-time"), "range_hours": _i(), "verdict": {"type": "object"}, "checks": _arr(_ref("Check")),
            "model": {"type": "object", "nullable": True}, "scorer": {"type": "object"}, "kpis": {"type": "object"},
            "agreement": {"type": "object"}, "drift": _arr({"type": "object"}), "score_shift": {"type": "object"},
            "timeline": _arr({"type": "object"}), "histogram": {"type": "object"}, "top": _arr({"type": "object"}),
            "benchmark": {"type": "object", "nullable": True}, "coverage": {"type": "object"},
        }),
        "MlWindow": _obj({
            "ip": _s(), "window_start": _s(format="date-time"), "window_end": _s(format="date-time"), "score": {"type": "number"},
            "threshold": {"type": "number"}, "flagged": {"type": "boolean"}, "features": {"type": "object"},
            "deviations": {"type": "object"}, "causes": _arr(_s()), "rule_incident": _s(nullable=True),
            "context": _arr({"type": "object"}), "search": _s(),
        }),
        "ReportRequest": _obj({"kind": _s(enum=["daily", "monthly"]), "period": _s(description="YYYY-MM-DD or YYYY-MM (UTC)")},
                              required=["kind", "period"]),
        "ReportPreview": _obj({"figures": {"type": "object"}, "findings": _arr(_obj({"level": _s(), "text": _s()})),
                               "fingerprint": _s()}),
        "ReportHistory": _obj({"items": _arr(_obj({
            "id": _s(), "report_id": _s(), "kind": _s(), "period": _s(), "label": _s(), "partial": {"type": "boolean"},
            "created_at": _s(format="date-time"), "by": _s(), "role": _s(), "bytes": _i(), "pages": _i(), "sha256": _s(),
        }))}),
        "HistoryEntry": _obj({
            "query": _s(nullable=True), "filters": {"type": "object"}, "sort": _s(),
            "page": _i(), "hits": _i(), "took_ms": _i(), "created_at": _s(format="date-time"),
        }),
        "HistoryList": _obj({"items": _arr(_ref("HistoryEntry"))}),
        "Stats": _obj({
            "generated_at": _s(format="date-time"), "cached": {"type": "boolean"},
            "window": _obj({"days": _i(), "from": _s(format="date"), "to": _s(format="date")}),
            "kpis": _obj({
                "total_logs": _i(), "logs_today": _i(), "logs_with_errors": _i(), "logs_with_errors_today": _i(),
                "files_uploaded": _i(nullable=True), "auth_success_rate": {"type": "number", "nullable": True},
            }),
            "files": _obj({"by_status": {"type": "object", "nullable": True, "additionalProperties": _i()}}),
            "series": _obj({
                "logs_per_day": _arr(_obj({"date": _s(format="date"), "total": _i(), "failures": _i(), "successes": _i()})),
                "by_level": counted("key"), "by_service": counted("key"), "by_outcome": counted("key"), "top_failing_ips": counted("ip"),
                "top_countries": counted("country"),
            }),
            "warnings": _arr(_s()),
        }),
        "Health": _obj({
            "status": _s(enum=["healthy", "degraded", "down"]), "checked_at": _s(format="date-time"),
            "took_ms": {"type": "number"},
            "dependencies": _obj({name: _s(enum=["up", "degraded", "down"]) for name in dependencies}),
            "checks": _obj({name: check for name in dependencies}),
        }),
    }


# ---- paths ------------------------------------------------------------------------------------------------
def _search_params(cfg: Mapping[str, Any], *, with_page: bool) -> list[dict[str, Any]]:
    days, longest = cfg["LOGS_DEFAULT_WINDOW_DAYS"], cfg["LOGS_MAX_WINDOW_DAYS"]
    sorts = ["relevance"] + [prefix + name for name in SORTS for prefix in ("", "-")]
    params = [
        _query("q", _s(maxLength=Q_MAX_LEN), "Free text over message, user, service, host and URL path. Plain words allow message typos and a final prefix. Explicit query syntax is preserved.",
               "invalid password"),
        _query("level", _s(), f"Comma-separated: {', '.join(LEVELS)} (WARNING = WARN)", "WARN,ERROR"),
        _query("service", _s(), "Comma-separated service names, at most 10", "ssh"),
        _query("from", _s(), f"ISO-8601 date or datetime (UTC if no offset). Default: {days} days before 'to'. "
                             f"The window may not exceed {longest} days", "2026-11-20"),
        _query("to", _s(), "ISO-8601; a date means the end of that day. Default: now", "2026-11-24"),
        _query("ip", _s(), "Exact source IP (IPv4 or IPv6)", "203.0.113.7"),
        _query("user", _s(maxLength=64), "Exact user name", "alice"),
        _query("outcome", _s(enum=list(OUTCOMES)), "Authentication outcome"),
        _query("file_id", _s(pattern="^[0-9a-f]{32}$"), "Only events from one uploaded file", FILE_ID),
        _query("sort", _s(enum=sorts), "Defaults to relevance for plain text and -timestamp otherwise. A leading minus means descending for field sorts."),
    ]
    if with_page:
        params.append(_query("page", _i(minimum=1, maximum=MAX_PAGE, default=1),
                             f"Page number; the page size is fixed at {PAGE_SIZE}", 1))
    return params


def _paths(cfg: Mapping[str, Any]) -> dict[str, Any]:
    limit_mb = cfg["MAX_CONTENT_LENGTH"] // (1024 * 1024)
    too_big = _error(f"File larger than {limit_mb} MB", "Request Entity Too Large",
                     "The data value transmitted exceeds the capacity limit.")
    es_down = _unavailable("Elasticsearch is unavailable")
    mongo_down = _unavailable("MongoDB is unavailable")
    bad_file = _bad(f"CSV header must be exactly: {','.join(CSV_HEADER)} (got: a,b)")
    csv_headers = {
        "Content-Disposition": {"schema": _s(), "description": 'attachment; filename="logs-<UTC time>.csv"'},
        "X-Total-Hits": {"schema": _i(), "description": "Exact number of matching events"},
        "X-Export-Truncated": {"schema": _s(), "description": "'true' when more events match than were exported"},
    }
    paths = {
        "/api/v1/auth/session": {"get": _op("Authentication", "Who is signed in, and the CSRF token to use", {
            "200": _json("The current session (user is null when nobody is signed in)", _ref("AuthSession")),
        }, description="Also starts the session cookie, so a script can call it first to obtain a token for the login request.")},
        "/api/v1/auth/login": {"post": _op("Authentication", "Sign in; sets the session cookie", {
            "200": _json("Signed in. Use the returned token as X-CSRF-Token from now on", _ref("LoginResult")),
            "400": _bad("Send JSON with string fields 'username' and 'password'"),
            "401": _error("Wrong credentials, or the account is disabled (one answer for every cause)", "Unauthorized",
                          "Invalid username or password"),
            "503": _unavailable("Sign-in service unavailable"),
        }, requestBody={"required": True, "content": {"application/json": {"schema": _ref("LoginRequest")}}},
            description="Accounts are created by an operator with the `flask users` commands; there is no sign-up.")},
        "/api/v1/auth/logout": {"post": _op("Authentication", "Sign out", {
            "200": _json("The session is ended", _ref("SignedOut")),
        })},
        "/health": {"get": _op("Health", "Status of every dependency", {
            "200": _json("healthy, or degraded (Redis or Logstash impaired)", _ref("Health")),
            "503": _json("down: Elasticsearch or MongoDB is unavailable", _ref("Health")),
        })},
        "/api/v1/files/validate": {"post": _op("Files", "Check a file and preview it, without storing anything", {
            "200": _json(f"First {PREVIEW_ROWS} rows and up to {MAX_WARNINGS} warnings", _ref("FilePreview")),
            "400": bad_file, "413": too_big,
        }, requestBody=_upload_body())},
        "/api/v1/files": {
            "post": _op("Files", "Upload a file; Logstash ingests it", {
                "202": _json("Accepted and handed to Logstash", _ref("UploadAccepted")),
                "400": bad_file, "413": too_big, "503": _unavailable("Could not store the uploaded file"),
            }, requestBody=_upload_body(),
                description="Bad rows inside an otherwise valid file are accepted and reported as warnings."),
            "get": _op("Files", "List uploads, newest first", {
                "200": _json("One page of uploads", _ref("UploadPage")),
                "400": _bad(f"'status' must be one of: {', '.join(STATUSES)}"), "503": mongo_down,
            }, parameters=[
                _query("page", _i(minimum=1, default=1), "Page number"),
                _query("page_size", _i(minimum=1, maximum=100, default=20), "Uploads per page"),
                _query("status", _s(enum=list(STATUSES)), "Only uploads in this state"),
                _query("from", _s(), "Uploaded on or after (ISO-8601 date or datetime)", "2026-12-01"),
                _query("to", _s(), "Uploaded on or before; a date means the end of that day", "2026-12-02"),
                _query("sort", _s(enum=[p + f for f in SORT_FIELDS for p in ("", "-")], default="-created_at"),
                       "'-' means descending"),
            ]),
        },
        "/api/v1/files/{file_id}": {"get": _op("Files", "One upload and its ingestion progress", {
            "200": _json("The upload", _ref("Upload")),
            "404": _error("Unknown or malformed id", "Not Found", "Unknown upload"), "503": mongo_down,
        }, parameters=[_path("file_id", "32 lowercase hex characters", FILE_ID)],
            description="The status comes from real Elasticsearch counts, never from the file having been moved.")},
        "/api/v1/logs": {"get": _op("Logs", "Search events", {
            "200": _json("Matching events and the time window really applied", _ref("SearchResult")),
            "400": _bad(f"'level' must be one of {', '.join(LEVELS)} (got 'FOO')"), "503": es_down,
        }, parameters=[*_search_params(cfg, with_page=True),
                       _query("record", _s(enum=["true", "false"], default="true"),
                              "'false' keeps this call out of the search history (widgets, re-sorting)")],
            description="Page 1 searches are recorded in the search history. Unknown parameters are ignored.")},
        "/api/v1/logs/export": {"get": _op("Logs", "Export matching events as CSV", {
            "200": {"description": f"CSV, at most {cfg['LOGS_EXPORT_MAX_ROWS']} rows", "headers": csv_headers,
                    "content": {"text/csv": {"schema": _s(), "example": ",".join(CSV_COLUMNS) + "\n"}}},
            "400": _bad("'sort' must be relevance or one of timestamp, level, service (optionally prefixed with '-')"), "503": es_down,
        }, parameters=_search_params(cfg, with_page=False),
            description="Cells starting with = + - @ are prefixed with a quote so spreadsheets never execute them.")},
        "/api/v1/logs/{log_id}": {"get": _op("Logs", "One event", {
            "200": _json("The event", _ref("LogEvent")),
            "404": _error("Unknown or malformed id", "Not Found", "Unknown log"), "503": es_down,
        }, parameters=[_path("log_id", "Elasticsearch document id", LOG_ID)])},
        "/api/v1/search-history": {"get": _op("Search history", "Recent searches, newest first", {
            "200": _json("Saved searches", _ref("HistoryList")),
            "400": _bad("'limit' must be between 1 and 100"), "503": mongo_down,
        }, parameters=[_query("limit", _i(minimum=1, maximum=100, default=20), "How many entries")])},
        "/api/v1/stats": {"get": _op("Stats", "Overview KPIs and chart series", {
            "200": _json("KPIs are all-time or today (UTC); series cover the window", _ref("Stats")),
            "400": _bad(f"'days' must be between 1 and {cfg['STATS_MAX_DAYS']}"), "503": es_down,
        }, parameters=[_query("days", _i(minimum=1, maximum=cfg["STATS_MAX_DAYS"], default=cfg["STATS_DEFAULT_DAYS"]),
                              "Days covered by the chart series")],
            description="Success rate, successes, failures, outcomes and failing IPs count authentication events only. "
                        "Cached for 30 seconds. If only MongoDB is down the file counts are null, with a warning.")},
    }
    return _secure({**paths, **_monitoring_paths()})


# Endpoints that work without a session. Everything else needs one, and its role must hold the permission (access.py).
PUBLIC_OPERATIONS = {("/health", "get"), ("/api/v1/auth/session", "get"), ("/api/v1/auth/login", "post")}
CSRF_HEADER_PARAM = {
    "name": "X-CSRF-Token", "in": "header", "required": True, "schema": _s(),
    "description": "Token from GET /api/v1/auth/session or the login response. Required on every POST.",
}


def _secure(paths: dict[str, Any]) -> dict[str, Any]:
    unauthorized = _error("Not signed in, or the session expired", "Unauthorized", "Sign in required")
    forbidden = _error("The role lacks the permission, or the CSRF token is missing or invalid", "Forbidden",
                       "Your role does not allow this action")
    for path, item in paths.items():
        for method, op in item.items():
            public = (path, method) in PUBLIC_OPERATIONS
            op["security"] = [] if public else [{"sessionCookie": []}]
            if not public:
                op["responses"]["401"] = unauthorized
            if not public or method == "post":
                op["responses"]["403"] = forbidden
            if method == "post":
                op.setdefault("parameters", []).append(CSRF_HEADER_PARAM)
    return paths


def _json_body(schema: str) -> dict[str, Any]:
    return {"required": True, "content": {"application/json": {"schema": _ref(schema)}}}


def _monitoring_paths() -> dict[str, Any]:
    """Alerting, incidents, ML monitoring and reports."""
    down = _unavailable("MongoDB is unavailable")
    unknown = _error("Unknown incident", "Not Found", "Unknown incident")
    conflict = _error("Someone else changed it first", "Conflict", "The incident is already resolved")
    iid = _path("incident_id", "Incident id", "failed-logins-per-ip:300:1796817600:203.0.113.7")
    limit = lambda top: _query("limit", _i(minimum=1, maximum=top, default=min(50, top)), "How many entries")
    kind_period = [_query("kind", _s(enum=["daily", "monthly"]), "Report type", "monthly"),
                   _query("period", _s(), "YYYY-MM-DD (daily) or YYYY-MM (monthly), UTC", "2026-11")]

    def action(summary: str, body: str | None, description: str) -> dict[str, Any]:
        extra: dict[str, Any] = {"parameters": [iid], "description": description}
        if body:
            extra["requestBody"] = _json_body(body)
        return {"post": _op("Incidents", summary, {
            "200": _json("The updated incident", _ref("Incident")), "400": _bad("'text' must not be empty"),
            "404": unknown, "409": conflict, "503": down}, **extra)}

    return {
        "/api/v1/alerts/health": {"get": _op("Alerting", "Is alerting working? Checks, channels, delivery and what is missing", {
            "200": _json("Full report, or with summary=1 only overall, open_incidents and problems", _ref("AlertHealth")),
            "503": down}, parameters=[_query("summary", _s(enum=["1"]), "Small answer for the header badge")])},
        "/api/v1/alerts/stats": {"get": _op("Alerting", "Incidents per day, top rules, MTTA and MTTR", {
            "200": _json("Statistics for the period", _ref("AlertStats")), "400": _bad("'days' must be between 1 and 90"),
            "503": down}, parameters=[_query("days", _i(minimum=1, maximum=90, default=30), "Days covered")])},
        "/api/v1/alerts/notifications": {"get": _op("Alerting", "Recent notifications, newest first", {
            "200": _json("Notifications", _ref("NotificationList")), "400": _bad("'limit' must be between 1 and 100"), "503": down},
            parameters=[limit(100), _query("status", _s(enum=["pending", "sending", "sent", "failed", "suppressed"]), "Only this state")])},
        "/api/v1/alerts/notifications/{notification_id}": {"get": _op("Alerting", "One notification (used to follow a test)", {
            "200": _json("The notification", _ref("Notification")),
            "404": _error("Unknown id", "Not Found", "Unknown notification"), "503": down},
            parameters=[_path("notification_id", "Notification id", "test:email:1796817600000")])},
        "/api/v1/alerts/notifications/test": {"post": _op("Alerting", "Send a test notification through the real delivery path", {
            "202": _json("Queued for the notifier", _ref("NotificationAccepted")), "400": _bad("'channel' must be one of: email, webhook"),
            "409": _error("The notifier is not running or the channel is not configured", "Conflict", "The webhook channel is not configured"),
            "503": down}, requestBody=_json_body("TestChannel"), description="Administrators only.")},
        "/api/v1/incidents": {"get": _op("Incidents", "Incidents, newest first", {
            "200": _json("Incidents without their timeline", _ref("IncidentList")), "400": _bad("'limit' must be between 1 and 200"),
            "503": down}, parameters=[limit(200), _query("status", _s(enum=["open", "acknowledged", "resolved"]), "Only this state"),
                                      _query("severity", _s(enum=["low", "medium", "high", "critical"]), "Only this severity")])},
        "/api/v1/incidents/{incident_id}": {"get": _op("Incidents", "One incident with its timeline", {
            "200": _json("The incident", _ref("Incident")), "404": unknown, "503": down}, parameters=[iid])},
        "/api/v1/incidents/{incident_id}/acknowledge": action("Take an open incident in charge", None,
                                                              "Records who and when in the same update."),
        "/api/v1/incidents/{incident_id}/resolve": action("Resolve an incident, with an optional note", "IncidentNote",
                                                          "Allowed from open or acknowledged."),
        "/api/v1/incidents/{incident_id}/comments": action("Add a comment to the timeline", "IncidentComment",
                                                           "Allowed in every state; at most 500 timeline entries."),
        "/api/v1/ml/overview": {"get": _op("ML monitoring", "Is the model doing its job? Verdict, checks, charts", {
            "200": _json("Everything the monitoring page shows", _ref("MlOverview")), "400": _bad("'hours' must be between 1 and 168"),
            "503": down}, parameters=[_query("hours", _i(minimum=1, maximum=168, default=24), "Period analysed")],
            description="The model runs in shadow mode and creates no alert.")},
        "/api/v1/ml/window": {"get": _op("ML monitoring", "Drill down into one scored window", {
            "200": _json("The window, its neighbours and probable causes", _ref("MlWindow")),
            "400": _bad("No scored window for this IP and start time"), "503": down},
            parameters=[_query("ip", _s(), "Source IP", "203.0.113.7"),
                        _query("start", _s(format="date-time"), "Window start (with timezone)", WHEN)])},
        "/api/v1/reports": {"get": _op("Reports", "Reports generated so far (audit trail)", {
            "200": _json("Newest first", _ref("ReportHistory")), "503": down})},
        "/api/v1/reports/compliance/preview": {"get": _op("Reports", "The figures a report would contain", {
            "200": _json("Figures, key findings and data fingerprint", _ref("ReportPreview")),
            "400": _bad("For a monthly report 'period' must be a month YYYY-MM"),
            "503": _unavailable("Elasticsearch is unavailable")}, parameters=kind_period)},
        "/api/v1/reports/compliance": {"get": _op("Reports", "The monthly compliance report", {
            "200": {"description": "The PDF (headers X-Report-Id, X-Report-SHA256, X-Report-Pages)",
                    "content": {"application/pdf": {"schema": _s(format="binary")}}},
            "400": _bad("For a monthly report 'period' must be a month YYYY-MM"), "503": _unavailable("Elasticsearch is unavailable")},
            parameters=[_query("month", _s(), "YYYY-MM, UTC", "2026-11")],
            description="Same document and audit record as the POST form."), "post": _op("Reports", "Generate the PDF report", {
            "200": {"description": "The PDF (headers X-Report-Id, X-Report-SHA256, X-Report-Pages)",
                    "content": {"application/pdf": {"schema": _s(format="binary")}}},
            "400": _bad("The period has not started yet"), "503": _unavailable("Elasticsearch is unavailable")},
            requestBody=_json_body("ReportRequest"), description="A partial or failed data source fails the report.")},
    }


def build_spec(cfg: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "openapi": "3.0.3",
        "info": {
            "title": "SentinelOps API",
            "version": "1.0.0",
            "description": (
                "Authentication-log monitoring (Scenario C).\n\n"
                "**Authentication:** every endpoint except `/health`, the documentation and the sign-in calls needs a session. "
                "Sign in with `POST /api/v1/auth/login` (session cookie, valid 8 hours) and send the returned token as "
                "`X-CSRF-Token` on every POST. Without a session the answer is 401; with a role that lacks the permission, "
                "or without a valid CSRF token, it is 403. Roles: `admin` manages alert rules and can do everything; "
                "`analyst` investigates incidents, reads and exports logs and imports files; `auditor` reads and exports "
                "only. Search history is private to its owner.\n\n"
                "**Rate limiting:** none yet (SCRUM-33), so no endpoint returns 429 today.\n\n"
                "**Errors** are JSON `{error, detail}`. **Pagination:** `page` (and `page_size` for uploads); "
                "`/api/v1/logs` has a fixed page size of 50 and stops at 10,000 results."
            ),
        },
        "tags": [{"name": n} for n in ("Authentication", "Files", "Logs", "Stats", "Search history", "Alerting", "Incidents",
                                       "ML monitoring", "Reports", "Health")],
        "paths": _paths(cfg),
        "components": {
            "schemas": _schemas(),
            "securitySchemes": {"sessionCookie": {"type": "apiKey", "in": "cookie", "name": "session"}},
        },
        "security": [{"sessionCookie": []}],
    }


if __name__ == "__main__":
    sys.stdout.write(json.dumps(build_spec(DOC_DEFAULTS), indent=2, sort_keys=True) + "\n")
