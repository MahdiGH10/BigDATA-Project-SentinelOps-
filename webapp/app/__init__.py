"""SentinelOps web app — Flask application factory."""
import logging

from flask import Flask, jsonify, render_template, request
from werkzeug.exceptions import HTTPException

from .compliance import compliance_report
from .config import Config


def _wants_html() -> bool:
    """A browser asking for a page gets the HTML 404; the API and other clients keep the JSON error."""
    if request.path.startswith("/api/") or request.path == "/health":
        return False
    accept = request.accept_mimetypes
    return accept["text/html"] > accept["application/json"]


def create_app(config: type = Config) -> Flask:
    app = Flask(__name__)
    app.config.from_object(config)
    app.cli.add_command(compliance_report)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    from .routes import docs, files, health, logs, pages, stats
    app.register_blueprint(docs.bp)
    app.register_blueprint(files.bp)
    app.register_blueprint(health.bp)
    app.register_blueprint(logs.bp)
    app.register_blueprint(pages.bp)
    app.register_blueprint(stats.bp)

    if app.config["STARTUP_CHECK"]:
        from .startup import log_startup_connectivity
        log_startup_connectivity(app)

    @app.errorhandler(HTTPException)
    def http_errors(exc: HTTPException):
        if exc.code == 404 and _wants_html():
            return render_template("errors/404.html"), 404
        return jsonify(error=exc.name, detail=exc.description), exc.code

    return app
