"""Search API: /api/v1/logs, /api/v1/logs/export, /api/v1/logs/<id>, /api/v1/search-history (SCRUM-24)."""
from datetime import UTC, datetime

from flask import Blueprint, Response, current_app, jsonify, request
from flask_login import current_user

from ..services.search import (
    BackendError,
    SearchError,
    export,
    get_log,
    list_history,
    parse_params,
    save_history,
    search,
)

bp = Blueprint("logs", __name__, url_prefix="/api/v1")


def _error(status: int, name: str, detail: str):
    return jsonify(error=name, detail=detail), status


def _params(*, with_page: bool = True):
    cfg = current_app.config
    return parse_params(request.args, default_days=cfg["LOGS_DEFAULT_WINDOW_DAYS"],
                        max_days=cfg["LOGS_MAX_WINDOW_DAYS"], with_page=with_page)


@bp.get("/logs")
def search_logs():
    try:
        params = _params()
        result = search(params, user_id=current_user.id, role=current_user.role)
    except SearchError as exc:
        return _error(400, "Bad Request", str(exc))
    except BackendError as exc:
        return _error(503, "Service Unavailable", str(exc))
    if params.page == 1 and params.record:  # page 1 = a new search; widgets and re-sorting pass record=false
        save_history(params, result["total"], result["took_ms"], current_user.id)
    return jsonify(result)


@bp.get("/logs/export")
def export_logs():
    try:
        chunks, total, truncated = export(_params(with_page=False))
    except SearchError as exc:
        return _error(400, "Bad Request", str(exc))
    except BackendError as exc:
        return _error(503, "Service Unavailable", str(exc))
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    headers = {"Content-Disposition": f'attachment; filename="logs-{stamp}.csv"', "X-Total-Hits": str(total)}
    if truncated:
        headers["X-Export-Truncated"] = "true"
    return Response(chunks, mimetype="text/csv", headers=headers)


@bp.get("/logs/<log_id>")
def get_one(log_id: str):
    try:
        item = get_log(log_id)
    except BackendError as exc:
        return _error(503, "Service Unavailable", str(exc))
    if item is None:
        return _error(404, "Not Found", "Unknown log")
    return jsonify(item)


@bp.get("/search-history")
def search_history():
    raw = request.args.get("limit", "20")
    try:
        limit = int(raw)
    except ValueError:
        return _error(400, "Bad Request", "'limit' must be an integer")
    if not 1 <= limit <= 100:
        return _error(400, "Bad Request", "'limit' must be between 1 and 100")
    try:
        return jsonify(items=list_history(limit, current_user.id))
    except BackendError as exc:
        return _error(503, "Service Unavailable", str(exc))
