"""Exercise recovery and replay on the disposable sentinelops-kafka-check stack."""
import json
import math
import os
import subprocess
import time
from collections.abc import Callable
from datetime import UTC, datetime
from http.cookiejar import CookieJar
from typing import TypeVar
from urllib.request import HTTPCookieProcessor, Request, build_opener
from uuid import uuid4

TOPIC = "security-events.v1"
PROJECT = "sentinelops-kafka-check"
COUNT = 1000
Result = TypeVar("Result")
COMPOSE = [
    "docker", "compose", "-p", PROJECT, "--env-file", ".env.example",
    "-f", "docker-compose.yml", "-f", "compose/kafka.yml",
]


def compose(*args: str, data: str | None = None) -> str:
    return subprocess.run(
        [*COMPOSE, *args], input=data, stdout=subprocess.PIPE,
        text=True, check=True, timeout=90,
    ).stdout.strip()


def kafka(tool: str, *args: str) -> str:
    return compose("exec", "-T", "kafka", f"/opt/kafka/bin/kafka-{tool}.sh",
                   "--bootstrap-server", "kafka:9092", *args)


def end_offset() -> int:
    return int(kafka("get-offsets", "--topic", TOPIC).rsplit(":", 1)[1])


def indexed(host: str) -> list[dict]:
    query = {"size": COUNT + 1, "version": True, "query": {"term": {"host.name": host}}}
    # A new index can return 503 while its primary shard is starting.
    response = compose(
        "exec", "-T", "elasticsearch", "curl", "-fsS", "--retry", "4",
        "--retry-max-time", "10", "--max-time", "5",
        "http://localhost:9200/security-logs-*/_search?allow_no_indices=true",
        "-H", "Content-Type: application/json", "-d", json.dumps(query),
    )
    return json.loads(response)["hits"]["hits"]


def wait_for(check: Callable[[], Result], seconds: int = 150) -> Result:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        result = check()
        if result:
            return result
        time.sleep(1)
    raise TimeoutError(f"Timed out waiting for {check.__name__}")


def signed_in_opener(origin: str):
    """The upload API needs a session: sign in as the account the workflow created (CHECK_USERNAME / CHECK_PASSWORD)."""
    opener = build_opener(HTTPCookieProcessor(CookieJar()))
    with opener.open(f"{origin}/api/v1/auth/session", timeout=10) as response:
        token = json.load(response)["csrf_token"]
    body = json.dumps({"username": os.environ["CHECK_USERNAME"], "password": os.environ["CHECK_PASSWORD"]}).encode()
    login = Request(f"{origin}/api/v1/auth/login", data=body,
                    headers={"Content-Type": "application/json", "X-CSRF-Token": token})
    with opener.open(login, timeout=10) as response:
        opener.csrf = json.load(response)["csrf_token"]
    return opener


def check_upload(now: str) -> None:
    origin = "http://127.0.0.1:18057"
    base = f"{origin}/api/v1/files"
    opener = signed_in_opener(origin)
    boundary = uuid4().hex
    host = f"upload-{uuid4().hex}"
    csv = (
        "ts,level,service,host_name,action,outcome,src_ip,user,dst_port,url_path,msg\r\n"
        f"{now},INFO,auth,{host},login,success,192.0.2.57,synthetic,443,/,kafka upload check\r\n"
    )
    body = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="kafka-check.csv"\r\n'
        f"Content-Type: text/csv\r\n\r\n{csv}\r\n--{boundary}--\r\n"
    )
    request = Request(base, data=body.encode(), headers={
        "Content-Type": f"multipart/form-data; boundary={boundary}", "X-CSRF-Token": opener.csrf})
    with opener.open(request, timeout=10) as response:
        file_id = json.load(response)["id"]

    def upload_indexed() -> bool:
        with opener.open(f"{base}/{file_id}", timeout=10) as response:
            metadata = json.load(response)
        return metadata["status"] == "indexed" and metadata["rows_indexed"] == 1

    wait_for(upload_indexed)
    hits = indexed(host)
    if len(hits) != 1 or hits[0]["_source"]["file"]["id"] != file_id:
        raise RuntimeError("The indexed CSV row does not match the upload receipt")
    print("CSV upload: API and Elasticsearch agree on 1/1 indexed rows.", flush=True)


def main() -> None:
    # This command intentionally stops the scratch indexer and rewinds its group.
    host = f"recovery-{uuid4().hex}"
    now = datetime.now(UTC).isoformat()
    events = [
        {
            "ts": now, "level": "INFO", "service": "auth", "host_name": host,
            "action": "login", "outcome": "success", "src_ip": "192.0.2.57",
            "user": "synthetic", "msg": f"recovery event {number}",
        }
        for number in range(COUNT)
    ]
    compose("stop", "logstash-indexer")
    try:
        start = end_offset()
        compose("exec", "-T", "logstash", "bash", "-c", "cat >/dev/tcp/127.0.0.1/5044",
                data="".join(json.dumps(event) + "\n" for event in events))
        wait_for(lambda: end_offset() >= start + COUNT)
        consumed = kafka("console-consumer", "--topic", TOPIC, "--partition", "0",
                         "--offset", str(start), "--max-messages", str(COUNT), "--timeout-ms", "15000")
        records = [json.loads(line) for line in consumed.splitlines()]
        expected = {event["event"]["id"] for event in records if event["host"]["name"] == host}
        if len(expected) != COUNT or len({event["message"] for event in records}) != COUNT:
            raise RuntimeError("Kafka batch does not match the synthetic input")
        if indexed(host):
            raise RuntimeError("The batch reached Elasticsearch while the indexer was stopped")

        recovery_started = time.monotonic()
        compose("start", "logstash-indexer")
        observed: dict[str, float] = {}

        def recovered() -> list[dict]:
            hits = indexed(host)
            elapsed = time.monotonic() - recovery_started
            for hit in hits:
                observed.setdefault(hit["_id"], elapsed)
            return hits if len(hits) >= COUNT else []

        first = wait_for(recovered)
        if {hit["_id"] for hit in first} != expected or len(first) != COUNT:
            raise RuntimeError("Recovered Elasticsearch IDs do not match Kafka")
        p95 = sorted(observed.values())[math.ceil(0.95 * COUNT) - 1]
        print(f"Recovered {COUNT}/{COUNT} unique documents. Restart to search p95: {p95:.2f} s.", flush=True)

        versions = {hit["_id"]: hit["_version"] for hit in first}
        compose("stop", "logstash-indexer")
        kafka("consumer-groups", "--group", "sentinelops-indexer", "--topic", f"{TOPIC}:0",
              "--reset-offsets", "--to-offset", str(start), "--execute")
        compose("start", "logstash-indexer")

        def replayed() -> list[dict]:
            hits = indexed(host)
            if len(hits) == COUNT and all(hit["_version"] > versions.get(hit["_id"], 0) for hit in hits):
                return hits
            return []

        final = wait_for(replayed)
        if {hit["_id"] for hit in final} != expected:
            raise RuntimeError("Document IDs changed after replay")
        print(f"Replay updated the same {COUNT} documents. Duplicate documents: 0.", flush=True)
        check_upload(now)
    finally:
        compose("start", "logstash-indexer")


if __name__ == "__main__":
    os.environ.setdefault("WEB_PORT", "18057")
    main()
