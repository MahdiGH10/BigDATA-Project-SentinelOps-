"""GET /api/v1/stats: KPIs and chart series for the overview page (SCRUM-25)."""
from flask import Blueprint, current_app, jsonify, request

from ..services.stats import StatsBadRequest, StatsUnavailable, get_stats, parse_days

bp = Blueprint("stats", __name__, url_prefix="/api/v1")


@bp.get("/stats")
def stats():
    cfg = current_app.config
    try:
        days = parse_days(request.args.get("days"), cfg["STATS_DEFAULT_DAYS"], cfg["STATS_MAX_DAYS"])
        return jsonify(get_stats(days))
    except StatsBadRequest as exc:
        return jsonify(error="Bad Request", detail=str(exc)), 400
    except StatsUnavailable as exc:
        return jsonify(error="Service Unavailable", detail=str(exc)), 503
