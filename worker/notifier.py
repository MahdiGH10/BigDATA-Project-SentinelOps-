"""Turn incidents into notifications and deliver them (e-mail, webhook) with retries. A separate process from the detector."""
import logging
import os
import signal
import time
from datetime import UTC, datetime
from typing import Any

import notify
from notify import Settings
from status import Heartbeat

LOG = logging.getLogger("sentinelops.notifier")
TICK_S = 2.0
ENQUEUE_EVERY_S = 10.0


def tick(db: Any, settings: Settings, senders: dict[str, Any], state: dict[str, Any], now: datetime) -> dict[str, int]:
    """One pass: create the notifications that are missing (every 10 s), then deliver what is due."""
    stamp = now.timestamp()
    if stamp - state.get("enqueued_at", 0.0) >= ENQUEUE_EVERY_S:
        state["queued_total"] = state.get("queued_total", 0) + notify.enqueue_missing(db, settings, now)
        state["enqueued_at"] = stamp
    counts = notify.deliver_due(db, settings, senders, now)
    for key, value in counts.items():
        state[key] = state.get(key, 0) + value
    return counts


def beat(db: Any, settings: Settings, heartbeat: Heartbeat, state: dict[str, Any], now: datetime) -> bool:
    """Say we are alive, with the numbers the web page shows. Statistics are only computed when a beat is due."""
    if now.timestamp() - heartbeat.last < heartbeat.interval:
        return False
    details = {
        "channels": settings.public_summary(),
        "queue": notify.queue_stats(db, now),
        "since_start": {key: state.get(key, 0) for key in ("queued_total", "sent", "retried", "failed")},
    }
    return heartbeat.beat(details, now=now)


def main() -> None:
    from pymongo import MongoClient  # imported here so the tick logic can be tested without the driver

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    stop = False

    def request_stop(_signal: int, _frame: Any) -> None:
        nonlocal stop
        stop = True

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)
    settings = Settings.from_env(os.environ)
    senders = notify.make_senders(settings)
    LOG.info("Notification channels: %s; cooldown %d s", ", ".join(settings.channels()) or "none configured",
             settings.cooldown_s)
    with MongoClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=5000, tz_aware=True) as mongo:
        db = mongo[os.environ["MONGO_DB"]]
        notify.setup(db)
        heartbeat, state = Heartbeat(db, "alert-notifier"), {}
        while not stop:
            now = datetime.now(UTC)
            try:
                counts = tick(db, settings, senders, state, now)
                if counts["sent"]:
                    LOG.info("Delivered %d notification(s)", counts["sent"])
                beat(db, settings, heartbeat, state, now)
            except Exception as exc:  # noqa: BLE001 - keep serving: the next tick retries whatever failed
                LOG.warning("Notifier tick failed (%s); retrying", type(exc).__name__)
            time.sleep(TICK_S)


if __name__ == "__main__":
    main()
