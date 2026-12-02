"""API documentation: Swagger UI at /apidocs and the OpenAPI document at /api/openapi.json (SCRUM-34)."""
from flask import Blueprint, current_app, jsonify, redirect, render_template, url_for

from ..openapi import build_spec

bp = Blueprint("docs", __name__)

SWAGGER_UI_VERSION = "5.17.14"  # pinned; loaded from the CDN like the other front-end assets


@bp.get("/apidocs")
def swagger_ui():
    return render_template("api_docs.html", version=SWAGGER_UI_VERSION)


@bp.get("/api/docs")
def docs_alias():
    return redirect(url_for("docs.swagger_ui"))


@bp.get("/api/openapi.json")
def openapi_document():
    return jsonify(build_spec(current_app.config))
