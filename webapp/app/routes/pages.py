"""HTML pages. The menu lists only pages that exist: add an entry to NAV together with its route."""
from flask import Blueprint, current_app, render_template

bp = Blueprint("pages", __name__)

NAV = [
    {"endpoint": "pages.index", "label": "Vue SOC"},
    {"endpoint": "pages.upload", "label": "Importer"},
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
