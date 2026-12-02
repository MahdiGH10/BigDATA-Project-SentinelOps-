"""HTML pages. The menu lists only pages that exist: add an entry to NAV together with its route."""
from urllib.parse import urlsplit, urlunsplit

from flask import Blueprint, current_app, render_template, request

bp = Blueprint("pages", __name__)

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
    origin = urlsplit(request.host_url)
    hostname = origin.hostname
    if ":" in hostname:
        hostname = f"[{hostname}]"
    port = current_app.config["KIBANA_PORT"]
    dashboard_path = "/view/sentinelops-security-authentication"
    dashboard_url = urlunsplit((origin.scheme, f"{hostname}:{port}", "/app/dashboards", "", dashboard_path))
    embed_url = f"{dashboard_url}?embed=true&show-time-filter=true"
    return render_template("kibana.html", dashboard_url=dashboard_url, embed_url=embed_url)
