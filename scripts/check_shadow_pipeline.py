"""Run the upload, streaming, scoring and dashboard checks on the scratch stack."""
import json
from datetime import UTC, datetime
from ipaddress import IPv6Address
from pathlib import Path
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen
from uuid import uuid4

from check_kafka_recovery import COMPOSE, compose, wait_for

BASE = "http://127.0.0.1:18062"
KIBANA = "http://127.0.0.1:15662"
EXPORT = Path("kibana/exports/security-dashboards.ndjson")


def get(path):
    with urlopen(BASE + path, timeout=10) as response:
        return json.load(response)


def get_html(path):
    with urlopen(BASE + path, timeout=10) as response:
        return response.read().decode()


def upload(marker, ip, timestamp):
    header = "ts,level,service,host_name,action,outcome,src_ip,user,dst_port,url_path,msg"
    rows = [f"{timestamp},WARN,auth,{marker},login,failure,{ip},user{i},443,/login,test row {i}"
            for i in range(5)]
    content = "\r\n".join([
        f"--{marker}", f'Content-Disposition: form-data; name="file"; filename="{marker}.csv"',
        "Content-Type: text/csv", "", header, *rows, f"--{marker}--", "",
    ])
    request = Request(BASE + "/api/v1/files", data=content.encode(),
                      headers={"Content-Type": f"multipart/form-data; boundary={marker}"})
    with urlopen(request, timeout=10) as response:
        if response.status != 202:
            raise RuntimeError("Expected the upload API to queue the file")
        return json.load(response)["id"]


def stored(ip):
    code = """
import json, os, sys
from pymongo import MongoClient
with MongoClient(os.environ['MONGO_URL']) as client:
    db = client[os.environ['MONGO_DB']]
    query = {'source_ip': sys.argv[1]}
    scores = list(db.ml_shadow_scores.find(query))
    print(json.dumps({
        'scores': scores,
        'incidents': list(db.incidents.find(query, {'event_ids': 1})),
        'blocks': db.blocked_ips.count_documents(query),
    }, default=str))
"""
    return json.loads(compose("exec", "-T", "ml-shadow", "python", "-c", code, ip))


def check_kibana():
    imported = json.loads(compose(
        "exec", "-T", "kibana", "curl", "-fsS", "-H", "kbn-xsrf: true",
        "-F", "file=@-;filename=security-dashboards.ndjson",
        "http://localhost:5601/api/saved_objects/_import?overwrite=true", data=EXPORT.read_text(),
    ))
    if not imported["success"]:
        raise RuntimeError(f"Kibana import failed: {imported}")
    html = get_html("/kibana")
    if "sentinelops-security-authentication" not in html or f"{KIBANA}/app/dashboards" not in html:
        raise RuntimeError("The app did not render the imported authentication dashboard embed")


def check_incident_views(ip, incident):
    incident_path = "/incidents/" + quote(incident["_id"], safe=":")
    inbox = get_html("/incidents")
    if incident_path not in inbox or ip not in inbox:
        raise RuntimeError("The worker incident is missing from the inbox")
    evidence = get_html(incident_path)
    ids = incident["event_ids"]
    if len(ids) != 5 or len(set(ids)) != 5:
        raise RuntimeError(f"Expected five distinct evidence IDs: {ids}")
    for event_id in ids:
        path = "/api/v1/logs/" + quote(event_id, safe="")
        if path not in evidence:
            raise RuntimeError(f"The investigation page did not link evidence {event_id}")
        if get(path)["source"]["ip"] != ip:
            raise RuntimeError(f"Evidence {event_id} does not belong to the tested source")


def main():
    COMPOSE[3] = "sentinelops-shadow-check"
    COMPOSE.extend(("-f", "compose/detection.yml", "-f", "compose/ml-shadow.yml", "--profile", "ml-shadow"))

    marker = uuid4().hex
    ip = str(IPv6Address(int(IPv6Address("2001:db8::")) | (int(marker, 16) & ((1 << 96) - 1))))
    now = int(datetime.now(UTC).timestamp())
    timestamp = datetime.fromtimestamp(now - now % 300 - 10, tz=UTC).isoformat()
    file_id = upload(marker, ip, timestamp)
    event = {
        "ts": timestamp, "level": "INFO", "service": "auth", "host_name": marker,
        "action": "login", "outcome": "success", "src_ip": ip, "user": "user0", "msg": "live validation",
    }
    compose("exec", "-T", "logstash", "bash", "-c", "cat >/dev/tcp/127.0.0.1/5044",
            data=json.dumps(event) + "\n")
    query = urlencode({"ip": ip, "record": "false"})

    def ready():
        meta = get(f"/api/v1/files/{file_id}")
        logs = get(f"/api/v1/logs?{query}")
        if meta["status"] != "indexed" or logs["total"] != 6:
            return None
        if meta["rows_indexed"] != 5 or meta["rows_rejected"]:
            raise RuntimeError(f"Unexpected upload metadata: {meta}")
        result = stored(ip)
        if len(result["incidents"]) != 1 or result["blocks"] != 1 or not result["scores"]:
            return None
        if len(result["scores"]) != 1:
            raise RuntimeError(f"Unexpected score count: {result}")
        score = result["scores"][0]
        expected = [6, 5, 5 / 6, 5]
        return score if score["features"] == expected else None

    initial = wait_for(ready)
    restarted_at = datetime.now(UTC).isoformat()
    compose("restart", "ml-shadow")
    wait_for(lambda: "Scored" in compose("logs", "--since", restarted_at, "ml-shadow") and ready())
    final = stored(ip)
    if len(final["scores"]) != 1 or final["scores"][0]["_id"] != initial["_id"] or len(final["incidents"]) != 1:
        raise RuntimeError(f"Unexpected state after scorer restart: {final}")
    get("/api/v1/stats?days=7")
    if not get("/api/v1/stats?days=7")["cached"]:
        raise RuntimeError("The second stats request did not hit Redis")
    check_incident_views(ip, final["incidents"][0])
    check_kibana()
    print("CSV: 5 indexed rows. TCP: 1 indexed row. One rule incident and simulated block.")
    print("Shadow score: one document after restart, with features [6, 5, 5/6, 5].")
    print("Incident inbox, five evidence links, Redis cache hit and Kibana embed verified.")


if __name__ == "__main__":
    main()
