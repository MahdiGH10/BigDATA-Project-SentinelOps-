"""HTML pages. The menu lists only pages that exist: add an entry to NAV together with its route."""
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit, urlunsplit
from urllib.request import urlopen

from flask import Blueprint, current_app, render_template, request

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
    {"endpoint": "pages.upload", "label": "Importer"},
    {"endpoint": "pages.search", "label": "Explorer"},
    {"endpoint": "pages.search_history", "label": "Historique"},
    {"endpoint": "pages.kibana", "label": "Kibana / ELK"},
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


@bp.get("/kibana")
def kibana() -> str:
    dashboard = request.args.get("dashboard", "authentication")
    if dashboard not in KIBANA_DASHBOARDS:
        dashboard = "authentication"
    dashboard_id = f"sentinelops-security-{dashboard}"
    _, title, subtitle = KIBANA_DASHBOARDS[dashboard]
    period = request.args.get("period", "30d")
    if period not in KIBANA_PERIODS:
        period = "30d"
    origin = urlsplit(request.host_url)
    hostname = origin.hostname
    if ":" in hostname:
        hostname = f"[{hostname}]"
    port = current_app.config["KIBANA_PORT"]
    state = f"(refreshInterval:(pause:!f,value:60000),time:(from:now-{period},to:now))"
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
