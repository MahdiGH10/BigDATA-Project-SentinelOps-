"""HTML pages. The menu lists only pages that exist: add an entry to NAV together with its route."""
from elastic_transport import TransportError
from elasticsearch import ApiError
from flask import Blueprint, abort, current_app, render_template
from pymongo.errors import PyMongoError

from ..extensions import es, mongo

bp = Blueprint("pages", __name__)

NAV = [
    {"endpoint": "pages.index", "label": "Vue SOC"},
    {"endpoint": "pages.incidents", "label": "Incidents"},
    {"endpoint": "pages.upload", "label": "Importer"},
    {"endpoint": "pages.search", "label": "Explorer"},
    {"endpoint": "pages.search_history", "label": "Historique"},
]


@bp.app_context_processor
def navigation():
    return {"nav": NAV}


@bp.get("/")
def index():
    return render_template("overview.html")


@bp.get("/upload")
def upload():
    return render_template("upload.html", max_bytes=current_app.config["MAX_CONTENT_LENGTH"])


@bp.get("/search")
def search():
    return render_template("search.html")


@bp.get("/history")
def search_history():
    return render_template("history.html")

@bp.get("/incidents")
def incidents():
    try:
        recent = list(mongo()["incidents"].find({}).sort([("created_at", -1), ("_id", -1)]).limit(50))
    except PyMongoError:
        current_app.logger.warning("Incident store unavailable")
        return render_template("incidents.html", unavailable=True), 503
    return render_template(
        "incidents.html",
        incidents=recent,
        open_count=sum(item.get("status") == "open" for item in recent),
        high_count=sum(item.get("severity") in ("high", "critical") for item in recent),
    )


@bp.get("/incidents/<incident_id>")
def investigation(incident_id: str):
    if len(incident_id) > 256:
        abort(404)
    try:
        incident = mongo()["incidents"].find_one({"_id": incident_id})
    except PyMongoError:
        current_app.logger.warning("Incident store unavailable")
        return render_template("incidents.html", unavailable=True), 503
    if incident is None:
        abort(404)

    ids = incident.get("event_ids", [])[:50]
    evidence = {}
    unavailable = False
    if ids:
        try:
            result = es().search(index="security-logs-*", allow_no_indices=True, query={"ids": {"values": ids}}, size=len(ids))
            evidence = {hit["_id"]: hit["_source"] for hit in result["hits"]["hits"]}
        except (ApiError, TransportError):
            unavailable = True
            current_app.logger.warning("Incident evidence search unavailable")
    return render_template("investigation.html", incident=incident, event_ids=ids,
                           evidence=evidence, evidence_unavailable=unavailable)
