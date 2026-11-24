"""GET /health — status of every dependency: healthy | degraded | down."""
import logging

from flask import Blueprint, jsonify

from ..extensions import cache, es, mongo

bp = Blueprint("health", __name__)
log = logging.getLogger(__name__)


def _check(name, fn) -> str:
    try:
        return "up" if fn() else "down"
    except Exception as exc:  # noqa: BLE001 — any client error means the dependency is unreachable
        log.warning("health check %s failed: %s", name, exc)
        return "down"


@bp.get("/health")
def health():
    deps = {
        "elasticsearch": _check("elasticsearch", lambda: es().ping()),
        "mongodb": _check("mongodb", lambda: mongo().command("ping").get("ok") == 1),
        "redis": _check("redis", lambda: cache().ping()),
    }
    down = [k for k, v in deps.items() if v == "down"]
    if not down:
        status, code = "healthy", 200
    elif len(down) == len(deps):
        status, code = "down", 503
    else:
        status, code = "degraded", 503
    return jsonify(status=status, dependencies=deps), code
