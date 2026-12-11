"""HTML pages. The menu lists only pages that exist: add an entry to NAV together with its route."""
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit, urlunsplit
from urllib.request import urlopen

from elastic_transport import TransportError
from elasticsearch import ApiError
from flask import Blueprint, abort, current_app, render_template, request
from pymongo.errors import PyMongoError

from ..auth import can_access_endpoint
from ..extensions import es, mongo

bp = Blueprint("pages", __name__)
KIBANA_DASHBOARDS = {
    "authentication": ("Authentification", "Sécurité et authentification", "Connexions, IP sources et géolocalisation."),
    "intrusions": (
        "Intrusions", "Tentatives d’intrusion",
        "Détections et adresses IP dont les échecs de connexion méritent un examen.",
    ),
    "ressources": (
        "Accès sensibles", "Accès aux ressources sensibles",
        "Accès aux fichiers, aux bases et aux ressources confidentielles de la démo.",
    ),
    "reseau": ("Pare-feu et IDS", "Pare-feu et IDS", "Connexions autorisées, refus et alertes réseau."),
    "audit": ("Audit", "Audit de conformité", "Actions administratives, changements de configuration et comptes concernés."),
}
KIBANA_PERIODS = {"15m": "15 min", "24h": "24 h", "7d": "7 jours", "30d": "30 jours"}

NAV = [
    {"endpoint": "pages.index", "label": "Vue SOC"},
    {"endpoint": "pages.incidents", "label": "Incidents"},
    {"endpoint": "alerts.alerts_page", "label": "Alertes"},
    {"endpoint": "ml.ml_page", "label": "Modèle ML"},
    {"endpoint": "reports.reports_page", "label": "Rapports"},
    {"endpoint": "pages.upload", "label": "Importer"},
    {"endpoint": "pages.search", "label": "Explorer"},
    {"endpoint": "pages.search_history", "label": "Historique"},
    {"endpoint": "pages.kibana", "label": "Kibana / ELK"},
]


@bp.app_context_processor
def navigation():
    return {"nav": [item for item in NAV if can_access_endpoint(item["endpoint"])]}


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


@bp.get("/kibana")
def kibana() -> str:
    dashboard = request.args.get("dashboard", "authentication")
    if dashboard not in KIBANA_DASHBOARDS:
        dashboard = "authentication"
    dashboard_id = f"sentinelops-security-{dashboard}"
    _, title, subtitle = KIBANA_DASHBOARDS[dashboard]
    period = request.args.get("period", "15m")
    if period not in KIBANA_PERIODS:
        period = "15m"
    origin = urlsplit(request.host_url)
    hostname = origin.hostname
    if ":" in hostname:
        hostname = f"[{hostname}]"
    port = current_app.config["KIBANA_PORT"]
    state = f"(refreshInterval:(pause:!f,value:500),time:(from:now-{period},to:now))"
    options = urlencode({"embed": "true", "hide-filter-bar": "true", "_a": "(viewMode:view)", "_g": state})
    fragment = f"/view/{dashboard_id}?{options}"
    embed_url = urlunsplit((origin.scheme, f"{hostname}:{port}", "/app/dashboards", "", fragment))
    return render_template(
        "kibana.html", dashboards=KIBANA_DASHBOARDS, dashboard=dashboard, title=title, subtitle=subtitle,
        periods=KIBANA_PERIODS, period=period, embed_url=embed_url,
        dashboard_problem=_kibana_dashboard_problem(dashboard_id),
    )


def _kibana_dashboard_problem(dashboard_id: str) -> str | None:
    base_url = current_app.config["KIBANA_INTERNAL_URL"].rstrip("/")
    try:
        with urlopen(f"{base_url}/api/saved_objects/dashboard/{dashboard_id}", timeout=2):
            return None
    except HTTPError as exc:
        exc.close()
        if exc.code == 404:
            return "Le tableau de bord doit être importé dans Kibana avant de pouvoir être affiché."
    except (URLError, TimeoutError):
        pass
    return "Le service de tableaux de bord est indisponible. Réessayez dans un instant."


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
