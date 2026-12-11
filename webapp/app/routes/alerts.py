"""Alert dashboard, health and incident workflow: pages and REST API (Module G, SCRUM-41)."""
import logging

from flask import Blueprint, jsonify, render_template, request
from flask_login import current_user

from ..services import alerts, incidents
from ..timeutil import now, utc

bp = Blueprint("alerts", __name__)
log = logging.getLogger(__name__)


@bp.app_template_filter("utc_text")
def utc_text(value) -> str:
    """'2026-12-09 11:53:50 UTC' for the incident pages (the driver returns naive datetimes that are UTC)."""
    moment = utc(value)
    return moment.strftime("%Y-%m-%d %H:%M:%S UTC") if moment else str(value or "—")


def _error(exc: Exception):
    if isinstance(exc, incidents.IncidentError):
        return jsonify(error=exc.name, detail=str(exc)), exc.status
    return jsonify(error="Service Unavailable", detail="MongoDB is unavailable"), 503


def _json_body() -> dict:
    body = request.get_json(silent=True)
    return body if isinstance(body, dict) else {}


@bp.get("/alerts")
def alerts_page():
    return render_template("alerts.html")


@bp.get("/api/v1/alerts/health")
def health():
    try:
        return jsonify(alerts.summary(now()) if request.args.get("summary") == "1" else alerts.health(now()))
    except alerts.Unavailable as exc:
        return _error(exc)


@bp.get("/api/v1/alerts/stats")
def stats():
    try:
        days = int(request.args.get("days", "30"))
    except ValueError:
        return _error(incidents.IncidentError("'days' must be an integer"))
    try:
        return jsonify(incidents.stats(days, now=now()))
    except (incidents.IncidentError, alerts.Unavailable) as exc:
        return _error(exc)


@bp.get("/api/v1/alerts/notifications")
def notifications():
    try:
        limit = int(request.args.get("limit", "20"))
        if not 1 <= limit <= 100:
            raise ValueError
    except ValueError:
        return _error(incidents.IncidentError("'limit' must be between 1 and 100"))
    try:
        return jsonify(items=alerts.recent_notifications(limit, request.args.get("status") or None))
    except alerts.Unavailable as exc:
        return _error(exc)


@bp.get("/api/v1/alerts/notifications/<notification_id>")
def notification(notification_id: str):
    try:
        item = alerts.get_notification(notification_id[:200])
    except alerts.Unavailable as exc:
        return _error(exc)
    return (jsonify(item), 200) if item else (jsonify(error="Not Found", detail="Unknown notification"), 404)


@bp.post("/api/v1/alerts/notifications/test")
def notification_test():
    try:
        row_id = alerts.request_test(str(_json_body().get("channel", "")), current_user.username, now())
    except (incidents.IncidentError, alerts.Unavailable) as exc:
        return _error(exc)
    log.info("test notification %s requested by %s", row_id, current_user.id)
    return jsonify(id=row_id, status="pending"), 202


# ---- incidents -----------------------------------------------------------------------------------------------------
@bp.get("/api/v1/incidents")
def incident_list():
    try:
        limit = int(request.args.get("limit", "50"))
        if not 1 <= limit <= 200:
            raise ValueError
    except ValueError:
        return _error(incidents.IncidentError("'limit' must be between 1 and 200"))
    try:
        docs = incidents.listing(status=request.args.get("status") or None, severity=request.args.get("severity") or None, limit=limit)
    except incidents.IncidentError as exc:
        return _error(exc)
    return jsonify(items=[incidents.public(d) for d in docs])


@bp.get("/api/v1/incidents/<incident_id>")
def incident_get(incident_id: str):
    try:
        return jsonify(incidents.public(incidents.get(incident_id[:256])))
    except incidents.IncidentError as exc:
        return _error(exc)


def _act(incident_id: str, action):
    try:
        return jsonify(incidents.public(action(incident_id[:256])))
    except incidents.IncidentError as exc:
        return _error(exc)


@bp.post("/api/v1/incidents/<incident_id>/acknowledge")
def incident_acknowledge(incident_id: str):
    return _act(incident_id, lambda i: incidents.acknowledge(i, current_user, at=now()))


@bp.post("/api/v1/incidents/<incident_id>/resolve")
def incident_resolve(incident_id: str):
    return _act(incident_id, lambda i: incidents.resolve(i, current_user, _json_body().get("note"), at=now()))


@bp.post("/api/v1/incidents/<incident_id>/comments")
def incident_comment(incident_id: str):
    return _act(incident_id, lambda i: incidents.comment(i, current_user, _json_body().get("text"), at=now()))
