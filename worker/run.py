"""Consume normalized Kafka records and persist simulated incidents in MongoDB."""
import json
import logging
import os
import signal
import time
from datetime import UTC, datetime

from confluent_kafka import Consumer, KafkaException
from detection import COUNTRY_RULE, RULE, Detection, parse_disallowed_country, parse_failure
from pymongo import MongoClient
from pymongo.write_concern import WriteConcern
from status import Heartbeat, consumer_lag

LOG = logging.getLogger("sentinelops.detection")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    shutdown = False

    def stop(_signal, _frame) -> None:
        nonlocal shutdown
        shutdown = True

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)

    allowed = frozenset(value.strip().upper() for value in os.getenv("ALLOWED_COUNTRIES", "").split(",")
                        if value.strip())
    if any(len(value) != 2 or not value.isascii() or not value.isalpha() for value in allowed):
        raise ValueError("ALLOWED_COUNTRIES must contain two-letter country codes")

    with MongoClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=5000) as mongo:
        db = mongo.get_database(os.environ["MONGO_DB"], write_concern=WriteConcern(w=1, j=True))
        detection = Detection(db, int(os.getenv("DETECTION_WINDOW_SECONDS", "300")))
        detection.setup()
        heartbeat = Heartbeat(db, "auth-detector")
        stats = {"events_processed": 0, "incidents_recorded": 0, "last_event_at": None}

        def report(force: bool = False) -> None:
            if force or time.time() - heartbeat.last >= heartbeat.interval:
                heartbeat.beat({
                    **stats, "rules": [RULE, COUNTRY_RULE], "window_seconds": detection.window_seconds,
                    "allowed_countries": sorted(allowed), "consumer_lag": consumer_lag(consumer),
                }, force=True)

        consumer = Consumer({
            "bootstrap.servers": os.environ["KAFKA_BOOTSTRAP_SERVERS"],
            "group.id": "sentinelops-auth-detector",
            "auto.offset.reset": "earliest",
            "enable.auto.commit": False,
        })
        try:
            consumer.subscribe(["security-events.v1"])
            report(force=True)
            while not shutdown:
                message = consumer.poll(1.0)
                report()
                if message is None:
                    continue
                if message.error():
                    raise KafkaException(message.error())
                try:
                    payload = json.loads(message.value() or b"null")
                except (UnicodeDecodeError, json.JSONDecodeError):
                    LOG.warning("Invalid JSON at partition %s offset %s", message.partition(), message.offset())
                    payload = None
                now = datetime.now(UTC)
                failure = parse_failure(payload)
                stats["events_processed"] += 1
                stats["last_event_at"] = now
                if failure and detection.record(failure, now=now):
                    stats["incidents_recorded"] += 1
                    LOG.info("Recorded simulated incident for rule %s", RULE)
                country_login = parse_disallowed_country(payload, allowed)
                if country_login and detection.record_country(*country_login, now=now):
                    stats["incidents_recorded"] += 1
                    LOG.info("Recorded incident for rule %s", COUNTRY_RULE)
                # Commit after persistence. A crash between the write and this
                # commit leads to replay, which is safe for both Mongo collections.
                for partition in consumer.commit(message=message, asynchronous=False):
                    if partition.error:
                        raise KafkaException(partition.error)
        finally:
            consumer.close()


if __name__ == "__main__":
    main()
