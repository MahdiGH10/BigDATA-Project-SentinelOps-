"""Consume normalized Kafka records and persist simulated incidents in MongoDB."""
import json
import logging
import os
import signal
from datetime import UTC, datetime

from confluent_kafka import Consumer, KafkaException
from pymongo import MongoClient
from pymongo.write_concern import WriteConcern

from detection import RULE, Detection, parse_failure

LOG = logging.getLogger("sentinelops.detection")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    shutdown = False

    def stop(_signal, _frame) -> None:
        nonlocal shutdown
        shutdown = True

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)

    with MongoClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=5000) as mongo:
        db = mongo.get_database(os.environ["MONGO_DB"], write_concern=WriteConcern(w=1, j=True))
        detection = Detection(db, int(os.getenv("DETECTION_WINDOW_SECONDS", "300")))
        detection.setup()
        consumer = Consumer({
            "bootstrap.servers": os.environ["KAFKA_BOOTSTRAP_SERVERS"],
            "group.id": "sentinelops-auth-detector",
            "auto.offset.reset": "earliest",
            "enable.auto.commit": False,
        })
        try:
            consumer.subscribe(["security-events.v1"])
            while not shutdown:
                message = consumer.poll(1.0)
                if message is None:
                    continue
                if message.error():
                    raise KafkaException(message.error())
                try:
                    payload = json.loads(message.value() or b"null")
                except (UnicodeDecodeError, json.JSONDecodeError):
                    LOG.warning("Invalid JSON at partition %s offset %s", message.partition(), message.offset())
                    payload = None
                failure = parse_failure(payload)
                if failure and detection.record(failure, now=datetime.now(UTC)):
                    LOG.info("Recorded simulated incident for rule %s", RULE)
                # Commit after persistence. A crash between the write and this
                # commit leads to replay, which is safe for both Mongo collections.
                for partition in consumer.commit(message=message, asynchronous=False):
                    if partition.error:
                        raise KafkaException(partition.error)
        finally:
            consumer.close()


if __name__ == "__main__":
    main()
