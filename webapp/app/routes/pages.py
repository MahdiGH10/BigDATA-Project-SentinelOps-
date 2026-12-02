"""HTML pages. The menu lists only pages that exist: add an entry to NAV together with its route."""
from flask import Blueprint, render_template

bp = Blueprint("pages", __name__)

NAV = [
    {"endpoint": "pages.index", "label": "Vue SOC"},
]


@bp.app_context_processor
def navigation():
    return {"nav": NAV}


@bp.get("/")
def index():
    return render_template("overview.html")
