"""ML monitoring: the page and its JSON API (Module I)."""
from datetime import UTC, datetime

from flask import Blueprint, jsonify, render_template, request

from ..services import ml_monitor
from ..timeutil import now

bp = Blueprint("ml", __name__)


def _error(exc: Exception):
    if isinstance(exc, ml_monitor.BadRequest):
        return jsonify(error="Bad Request", detail=str(exc)), 400
    return jsonify(error="Service Unavailable", detail="MongoDB is unavailable"), 503


@bp.get("/ml")
def ml_page():
    return render_template("ml.html")


@bp.get("/api/v1/ml/overview")
def overview():
    try:
        return jsonify(ml_monitor.overview(ml_monitor.parse_hours(request.args.get("hours")), now()))
    except (ml_monitor.BadRequest, ml_monitor.Unavailable) as exc:
        return _error(exc)


@bp.get("/api/v1/ml/window")
def window():
    ip, raw = request.args.get("ip", ""), request.args.get("start", "")
    try:
        start = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if start.tzinfo is None or not ip or len(ip) > 64:
            raise ValueError
    except ValueError:
        return _error(ml_monitor.BadRequest("'ip' and 'start' (ISO-8601 with a timezone) are required"))
    try:
        return jsonify(ml_monitor.detail(ip, start.astimezone(UTC), now()))
    except (ml_monitor.BadRequest, ml_monitor.Unavailable) as exc:
        return _error(exc)
