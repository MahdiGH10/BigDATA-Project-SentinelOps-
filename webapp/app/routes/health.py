"""GET /health: honest status of every dependency, with the latency of each check (SCRUM-25).

Per dependency: up | degraded | down. Overall: healthy | degraded | down.
  - Elasticsearch or MongoDB down  => overall "down"      (search, stats, uploads and history cannot work), HTTP 503
  - anything else not "up"         => overall "degraded"  (the app still serves), HTTP 200
  - everything up                  => overall "healthy"
The checks run in parallel, so the answer takes about as long as the slowest one, not the sum of them.
"""
import json
import logging
import socket
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import Any

from flask import Blueprint, Flask, current_app, jsonify

from ..extensions import cache, es, mongo

bp = Blueprint("health", __name__)
log = logging.getLogger(__name__)

CRITICAL = ("elasticsearch", "mongodb")  # without these the application cannot do its job
HARD_TIMEOUT = 4.0  # seconds: no single check may hold the answer longer than this
LOGSTASH_TIMEOUT = 2.0
LOGSTASH_TCP_TIMEOUT = 1.0  # worst case for the whole Logstash check: 2.0 + 1.0, below HARD_TIMEOUT


def _short(exc: Exception) -> str:
    """A fixed phrase for the response: never the exception message (it may carry hosts or credentials)."""
    name = type(exc).__name__
    return "unreachable (timeout)" if "timeout" in name.lower() else f"unreachable ({name})"


def _get_json(url: str) -> dict[str, Any]:
    if not url.startswith(("http://", "https://")):
        raise ValueError("unsupported URL scheme")
    with urllib.request.urlopen(url, timeout=LOGSTASH_TIMEOUT) as resp:
        return json.load(resp)


# ---- probes: each returns (state, detail) and raises on failure ---------------------------------------------
def _probe_elasticsearch() -> tuple[str, str | None]:
    if not es().ping():
        return "down", "ping failed"
    status = es().cluster.health()["status"]
    return ("degraded" if status == "red" else "up"), f"cluster {status}"


def _probe_mongodb() -> tuple[str, str | None]:
    return ("up", None) if mongo().command("ping").get("ok") == 1 else ("down", "ping failed")


def _probe_redis() -> tuple[str, str | None]:
    if not cache().ping():
        return "down", "ping failed"
    memory = cache().info("memory").get("used_memory_human")
    return "up", f"used_memory {memory}" if memory else None


def _tcp_open(addr: str, timeout: float) -> bool:
    host, _, port = addr.rpartition(":")
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except (OSError, ValueError):
        return False


def _probe_logstash() -> tuple[str, str | None]:
    """Monitoring API first. In Logstash 8.15.3 the API can be unresponsive for several minutes after startup (accepts
    connections, returns nothing) while ingestion works, so when it fails we check the stream input port: reachable => "degraded"
    (we cannot verify the pipelines, and we say so), not a false "down" and never a false "up"."""
    cfg = current_app.config
    base = cfg["LOGSTASH_URL"].rstrip("/")
    try:
        status = _get_json(f"{base}/").get("status")
        loaded = set(_get_json(f"{base}/_node/pipelines").get("pipelines", {}))
    except Exception as exc:
        log.warning("logstash monitoring API failed: %s", exc)
        if _tcp_open(cfg["LOGSTASH_INPUT_ADDR"], LOGSTASH_TCP_TIMEOUT):
            return "degraded", "monitoring API unresponsive; stream input accepting connections"
        raise
    missing = [name for name in cfg["LOGSTASH_PIPELINES"] if name not in loaded]
    if missing:
        return "degraded", f"pipeline missing: {', '.join(missing)}"
    if status == "red":
        return "degraded", "status red"
    return "up", f"status {status}, {len(loaded)} pipelines"


PROBES = {
    "elasticsearch": _probe_elasticsearch,
    "mongodb": _probe_mongodb,
    "redis": _probe_redis,
    "logstash": _probe_logstash,
}


def _run(app: Flask, name: str, probe) -> dict[str, Any]:
    started = time.perf_counter()
    try:
        with app.app_context():  # probes run in worker threads and use the request-scoped clients
            state, detail = probe()
    except Exception as exc:  # noqa: BLE001 - any client error means the dependency is not usable
        log.warning("health check %s failed: %s", name, exc)
        state, detail = "down", _short(exc)
    return {"status": state, "latency_ms": round((time.perf_counter() - started) * 1000, 1), "detail": detail}


def run_checks() -> dict[str, dict[str, Any]]:
    """Run every probe in parallel; always returns one entry per dependency, in a fixed order."""
    app = current_app._get_current_object()
    pool = ThreadPoolExecutor(max_workers=len(PROBES), thread_name_prefix="health")
    started = time.perf_counter()
    futures = {name: pool.submit(_run, app, name, probe) for name, probe in PROBES.items()}
    results: dict[str, dict[str, Any]] = {}
    try:
        for name, future in futures.items():
            remaining = max(0.05, HARD_TIMEOUT - (time.perf_counter() - started))
            try:
                results[name] = future.result(timeout=remaining)
            except TimeoutError:
                results[name] = {"status": "down", "latency_ms": round(HARD_TIMEOUT * 1000, 1),
                                 "detail": "unreachable (timeout)"}
    finally:
        pool.shutdown(wait=False, cancel_futures=True)  # a stuck probe must not hold the response
    return results


def dependency_status() -> dict[str, str]:
    """{name: up | degraded | down}: the compact view (also used by the startup connectivity check)."""
    return {name: check["status"] for name, check in run_checks().items()}


def overall(states: dict[str, str]) -> str:
    if any(states[name] == "down" for name in CRITICAL):
        return "down"
    return "healthy" if all(state == "up" for state in states.values()) else "degraded"


@bp.get("/health")
def health():
    started = time.perf_counter()
    checks = run_checks()
    states = {name: check["status"] for name, check in checks.items()}
    status = overall(states)
    body = {
        "status": status,
        "checked_at": datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "took_ms": round((time.perf_counter() - started) * 1000, 1),
        "dependencies": states,
        "checks": checks,
    }
    return jsonify(body), (503 if status == "down" else 200)
