"""Verify that the raw Kafka topic buffers events while the normalizer is down."""

import json
import re
import time
from pathlib import Path

from check_kafka_recovery import COMPOSE, compose, end_offset, kafka, signed_in_opener, wait_for

RAW_TOPIC = "security-raw.v1"
RAW_GROUP = "sentinelops-raw-normalizer"
DATASET = "sentinelops.kafka_raw"
COUNT = 8
WEB = "http://127.0.0.1:18063"


def raw_end_offset():
    return int(kafka("get-offsets", "--topic", RAW_TOPIC).rsplit(":", 1)[1])


def indexed():
    query = {"size": 2 * COUNT + 1, "version": True, "query": {"term": {"event.dataset": DATASET}}}
    raw = compose(
        "exec", "-T", "elasticsearch", "curl", "-fsS", "--retry", "4", "--retry-max-time", "10",
        "http://localhost:9200/security-logs-*/_search?allow_no_indices=true",
        "-H", "Content-Type: application/json", "-d", json.dumps(query),
    )
    return json.loads(raw)["hits"]["hits"]


def simulate(count):
    return compose(
        "run", "--rm", "--no-deps", "sim", "stream", "--bootstrap-servers", "kafka:9092",
        "--rate", "2", "--count", str(count),
    )


def check_kibana():
    exported = Path("kibana/exports/security-dashboards.ndjson").read_text()
    imported = json.loads(compose(
        "exec", "-T", "kibana", "curl", "-fsS", "-H", "kbn-xsrf: true",
        "-F", "file=@-;filename=security-dashboards.ndjson",
        "http://localhost:5601/api/saved_objects/_import?overwrite=true",
        data=exported,
    ))
    if not imported["success"]:
        raise RuntimeError(f"Kibana import failed: {imported}")
    session = signed_in_opener(WEB)
    with session.open(WEB + "/kibana?period=15m", timeout=10) as response:
        html = response.read().decode()
    if "sentinelops-security-authentication" not in html or "now-15m" not in html:
        raise RuntimeError("The application did not embed the imported authentication dashboard")


def main():
    COMPOSE[3] = "sentinelops-kafka-source-check"
    compose("stop", "logstash")
    try:
        start = raw_end_offset()
        normalized_before = end_offset()
        simulate(COUNT)
        if raw_end_offset() != start + COUNT or end_offset() != normalized_before or indexed():
            raise RuntimeError("Source events did not wait in raw Kafka while Logstash was stopped")

        compose("start", "logstash")
        first = wait_for(lambda: rows if len(rows := indexed()) >= COUNT else None)
        if len(first) != COUNT or len({row["_id"] for row in first}) != COUNT:
            raise RuntimeError("Unexpected documents after recovery from raw Kafka")
        if not any(row["_source"]["event"]["category"] == "authentication" for row in first):
            raise RuntimeError("The test stream did not produce authentication dashboard data")

        original = {row["_id"]: row["_version"] for row in first}
        compose("stop", "logstash")
        kafka("consumer-groups", "--group", RAW_GROUP, "--topic", f"{RAW_TOPIC}:0",
              "--reset-offsets", "--to-offset", str(start), "--execute")
        compose("start", "logstash")

        def replayed():
            rows = indexed()
            if len(rows) > COUNT:
                raise RuntimeError("Replaying raw events created duplicate documents")
            return len(rows) == COUNT and all(row["_version"] > original.get(row["_id"], 0) for row in rows)

        wait_for(replayed)
        if {row["_id"] for row in indexed()} != set(original):
            raise RuntimeError("Raw replay changed the Elasticsearch document IDs")
        print(f"Recovered and replayed {COUNT} raw records with zero duplicate documents.", flush=True)

        output = simulate(1)
        match = re.search(r"Last Kafka acknowledgement: ([0-9.]+)", output)
        if match is None:
            raise RuntimeError(f"The simulator did not report Kafka acknowledgement: {output}")
        wait_for(lambda: len(indexed()) == COUNT + 1)
        lag = time.time() - float(match[1])
        print(f"Live probe: Kafka acknowledgement to Elasticsearch search observation: {lag:.2f} s.", flush=True)
        check_kibana()
        print("Verified the application's recent authentication dashboard embed.", flush=True)
    finally:
        compose("start", "logstash")


if __name__ == "__main__":
    main()
