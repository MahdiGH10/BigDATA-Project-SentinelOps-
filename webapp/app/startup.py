"""Connectivity check run once when the app starts (SCRUM-17)."""
import logging

from flask import Flask

log = logging.getLogger(__name__)


def log_startup_connectivity(app: Flask) -> dict[str, str]:
    """Probe Elasticsearch, MongoDB and Redis and log the result.

    Never raises and never blocks startup: if a dependency is down the app still boots
    and /health keeps reporting the truth.
    """
    from .routes.health import dependency_status

    with app.app_context():
        deps = dependency_status()
    summary = " ".join(f"{name}={state}" for name, state in deps.items())
    down = [name for name, state in deps.items() if state == "down"]
    if down:
        log.warning("startup connectivity: %s (unreachable: %s)", summary, ", ".join(down))
    else:
        log.info("startup connectivity: %s", summary)
    return deps
