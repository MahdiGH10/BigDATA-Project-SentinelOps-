"""Send simulated events over TCP or publish them to the raw Kafka topic."""
from __future__ import annotations

import json
import logging
import socket
import time
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

from .events import World, baseline_event
from .output import record
from .scenarios import INJECTORS, SILENCED_SERVICE

log = logging.getLogger("simulator")
RAW_TOPIC = "security-raw.v1"


def _now() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


@contextmanager
def _sender(host: str, port: int, bootstrap: str | None):
    if not bootstrap:
        with socket.create_connection((host, port), timeout=10) as conn:
            yield lambda item: conn.sendall((json.dumps(record(item)) + "\n").encode())
        return

    from confluent_kafka import KafkaException, Producer

    producer = Producer({
        "bootstrap.servers": bootstrap, "enable.idempotence": True, "message.timeout.ms": 10000,
    })

    last_ack = None

    def send(item: dict) -> None:
        nonlocal last_ack
        errors = []

        def on_delivery(error, _message):
            if error is not None:
                errors.append(error)

        try:
            producer.produce(RAW_TOPIC, json.dumps(record(item)).encode(), on_delivery=on_delivery)
            pending = producer.flush(12)
        except (BufferError, KafkaException) as exc:
            raise OSError(f"Kafka publish failed: {exc}") from exc
        if pending or errors:
            raise OSError(f"Kafka did not acknowledge an event: {errors[0] if errors else 'timeout'}")

        last_ack = time.time()

    try:
        yield send
    finally:
        if last_ack is not None:
            log.info("Last Kafka acknowledgement: %.6f", last_ack)


def run(host: str, port: int, scenarios: list[str], rate: float, duration: float | None, seed: int,
        *, count: int | None = None, bootstrap: str | None = None) -> int:
    """Returns the number of events sent. Attack events are replayed with their own spacing, starting immediately."""
    if rate <= 0:
        raise ValueError("--rate must be positive")
    if count is not None and count < 1:
        raise ValueError("--count must be positive")
    limit = float("inf") if count is None else count
    world = World(seed)
    start = _now()
    pending: list[dict] = []
    for name in scenarios:
        if name in INJECTORS:
            events, incident = INJECTORS[name](world, start)
            pending += events
            log.info("planted %s from %s (%d events): expect %s", name, incident.get("ip", "-"), len(events),
                     incident["expected_alert"])
    pending.sort(key=lambda e: e["ts"])
    sent, deadline = 0, None if duration is None else time.monotonic() + duration
    background = "baseline" in scenarios or "silence" in scenarios
    try:
        with _sender(host, port, bootstrap) as send:
            next_baseline = time.monotonic()
            while sent < limit and (deadline is None or time.monotonic() < deadline):
                now = _now()
                while sent < limit and pending and pending[0]["ts"] <= now + timedelta(seconds=1):
                    send(pending.pop(0))
                    sent += 1
                if sent < limit and background and time.monotonic() >= next_baseline:
                    e = baseline_event(world, now)
                    if not ("silence" in scenarios and e["service"] == SILENCED_SERVICE):
                        send(e)
                        sent += 1
                    next_baseline = time.monotonic() + 1 / rate
                if sent == limit or (not background and not pending):
                    break
                remaining = max(0, next_baseline - time.monotonic()) if background else 1 / rate
                time.sleep(min(0.2, remaining))
    except KeyboardInterrupt:
        log.info("interrupted")
    log.info("sent %d events", sent)
    return sent
