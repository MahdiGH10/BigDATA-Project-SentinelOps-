"""Verify the baseline rule against Kafka and MongoDB on a scratch project."""
import json
import subprocess
import time
from datetime import UTC, datetime
from ipaddress import IPv6Address
from uuid import uuid4

PROJECT = "sentinelops-detection-check"
TOPIC = "security-events.v1"
GROUP = "sentinelops-auth-detector"
COMPOSE = [
    "docker", "compose", "-p", PROJECT, "--env-file", ".env.example", "-f", "docker-compose.yml",
    "-f", "compose/kafka.yml", "-f", "compose/detection.yml",
]


def compose(*args: str, data: str | None = None) -> str:
    return subprocess.run([*COMPOSE, *args], input=data, stdout=subprocess.PIPE, text=True,
                          check=True, timeout=60).stdout.strip()


def kafka(tool: str, *args: str, data: str | None = None) -> str:
    return compose("exec", "-T", "kafka", f"/opt/kafka/bin/kafka-{tool}.sh",
                   "--bootstrap-server", "kafka:9092", *args, data=data)


def end_offset() -> int:
    return int(kafka("get-offsets", "--topic", TOPIC).rsplit(":", 1)[1])


def wait_for_commit(target: int) -> None:
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        output = kafka("consumer-groups", "--group", GROUP, "--describe")
        for line in output.splitlines():
            fields = line.split()
            if len(fields) >= 4 and fields[:3] == [GROUP, TOPIC, "0"] and fields[3].isdigit() and int(fields[3]) >= target:
                return
        time.sleep(1)
    raise TimeoutError(f"Detector did not commit through offset {target}")


def send(records: list[dict]) -> None:
    kafka("console-producer", "--topic", TOPIC, "--producer-property", "acks=all",
          data="".join(json.dumps(item) + "\n" for item in records))


def records_for_ip(ip: str, collection: str = "incidents") -> list[dict]:
    query = """
import json, os, sys
from pymongo import MongoClient
with MongoClient(os.environ['MONGO_URL'], serverSelectionTimeoutMS=5000) as client:
    records = client[os.environ['MONGO_DB']][sys.argv[2]].find(
        {'source_ip': sys.argv[1]}, {'event_ids': 1, 'simulated': 1, 'status': 1, 'incident_id': 1, 'country': 1, 'severity': 1}
    )
    print(json.dumps(list(records)))
"""
    return json.loads(compose("exec", "-T", "auth-detector", "python", "-c", query, ip, collection))


def replay_from(offset: int) -> None:
    compose("stop", "auth-detector")
    kafka("consumer-groups", "--group", GROUP, "--topic", f"{TOPIC}:0",
          "--reset-offsets", "--to-offset", str(offset), "--execute")
    compose("start", "auth-detector")


def main() -> None:
    run_id = uuid4()
    ip = str(IPv6Address(int(IPv6Address("2001:db8::")) | (run_id.int & ((1 << 96) - 1))))
    epoch = int(time.time())
    timestamp = datetime.fromtimestamp(epoch - epoch % 300 + 1, tz=UTC).isoformat()

    def event(number: int, *, outcome: str = "failure", category: str = "authentication",
              address: str = ip) -> dict:
        return {
            "@timestamp": timestamp,
            "event": {"id": f"{run_id}-{number}", "category": category, "action": "login", "outcome": outcome},
            "source": {"ip": address},
        }

    start = end_offset()
    batch = [event(i) for i in range(4)]
    send([*batch, batch[0], event(10, outcome="success"), event(11, category="network"),
          event(12, address="192.0.2.58")])
    before_fifth = end_offset()
    wait_for_commit(before_fifth)
    if records_for_ip(ip):
        raise RuntimeError("An incident opened before the fifth unique login failure")

    replay_from(start)
    wait_for_commit(before_fifth)
    if records_for_ip(ip):
        raise RuntimeError("Replaying four failures opened an incident")

    fifth = event(4)
    # Feed the worker a synthetic already-enriched record. Logstash's GeoIP
    # lookup is a separate pipeline concern.
    country_ip = "8.8.8.8"
    remote_login = event(20, outcome="success", address=country_ip)
    remote_login["source"]["geo"] = {"country_iso_code": "US"}
    allowed_login = event(21, outcome="success", address=country_ip)
    allowed_login["source"]["geo"] = {"country_iso_code": "TN"}
    send([fifth, event(5), remote_login, allowed_login])
    finish = end_offset()
    wait_for_commit(finish)
    initial = records_for_ip(ip)
    expected = {r["event"]["id"] for r in [*batch, fifth]}
    if len(initial) != 1 or set(initial[0]["event_ids"]) != expected or initial[0]["simulated"] is not True:
        raise RuntimeError(f"Expected one simulated incident with five evidence IDs, got {initial}")

    blocks = records_for_ip(ip, "blocked_ips")
    if blocks != [{"_id": initial[0]["_id"], "incident_id": initial[0]["_id"], "simulated": True}]:
        raise RuntimeError(f"Expected one simulated block linked to the incident, got {blocks}")

    country_incidents = records_for_ip(country_ip)
    if len(country_incidents) != 1 or (
        country_incidents[0]["country"], country_incidents[0]["severity"], country_incidents[0]["event_ids"]
    ) != ("US", "high", [remote_login["event"]["id"]]):
        raise RuntimeError(f"Expected one disallowed-country incident, got {country_incidents}")

    replay_from(start)
    wait_for_commit(finish)
    if records_for_ip(ip) != initial:
        raise RuntimeError("The incident changed after replay")
    if records_for_ip(country_ip) != country_incidents:
        raise RuntimeError("The disallowed-country incident changed after replay")
    if records_for_ip(ip, "blocked_ips") != blocks:
        raise RuntimeError("The simulated block changed after replay")
    print("One simulated block, one simulated incident, five unique evidence IDs, zero duplicate incidents after two replays.")


if __name__ == "__main__":
    main()
