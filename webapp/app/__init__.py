"""SentinelOps web app — Flask application factory."""
import logging

from flask import Flask, jsonify
from werkzeug.exceptions import HTTPException

from .config import Config


def create_app(config: type = Config) -> Flask:
    app = Flask(__name__)
    app.config.from_object(config)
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
    def json_errors(exc: HTTPException):
        return jsonify(error=exc.name, detail=exc.description), exc.code

    return app
