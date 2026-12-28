"""Run the upload, streaming, scoring, alerting, monitoring, report and dashboard checks on the scratch stack."""
import json
import os
import secrets
from datetime import UTC, datetime
from ipaddress import IPv6Address
from pathlib import Path
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen
from uuid import uuid4

from check_kafka_recovery import COMPOSE, compose, signed_in_opener, wait_for

BASE = "http://127.0.0.1:18062"
MAILPIT = "http://127.0.0.1:8025"
SESSION = None  # the signed-in opener, set by sign_in()
KIBANA = "http://127.0.0.1:15662"
EXPORT = Path("kibana/exports/security-dashboards.ndjson")


def sign_in():
    """Create a throwaway administrator in the scratch stack and sign in through the public API, like any client."""
    global SESSION
    password = secrets.token_hex(16)
    compose("exec", "-T", "webapp", "flask", "--app", "app:create_app", "users", "create", "--username", "pipeline-check",
            "--role", "admin", "--password-stdin", data=password + "\n")
    os.environ.update(CHECK_USERNAME="pipeline-check", CHECK_PASSWORD=password)
    SESSION = signed_in_opener(BASE)


def get(path):
    with SESSION.open(BASE + path, timeout=15) as response:
        return json.load(response)


def get_html(path):
    with SESSION.open(BASE + path, timeout=15) as response:
        return response.read().decode()


def post(path, body, timeout=30):
    request = Request(BASE + path, data=json.dumps(body).encode(),
                      headers={"Content-Type": "application/json", "X-CSRF-Token": SESSION.csrf})
    with SESSION.open(request, timeout=timeout) as response:
        return response.status, dict(response.headers), response.read()


def upload(marker, ip, timestamp, *, success_only=False):
    header = "ts,level,service,host_name,action,outcome,src_ip,user,dst_port,url_path,msg"
    rows = [f"{timestamp},WARN,auth,{marker},login,failure,{ip},user{i},443,/login,test row {i}"
            for i in range(5)]
    if success_only:
        rows = [f"{timestamp},INFO,auth,{marker},login,success,{ip},user0,443,/login,test success"]
    content = "\r\n".join([
        f"--{marker}", f'Content-Disposition: form-data; name="file"; filename="{marker}.csv"',
        "Content-Type: text/csv", "", header, *rows, f"--{marker}--", "",
    ])
    request = Request(BASE + "/api/v1/files", data=content.encode(), headers={
        "Content-Type": f"multipart/form-data; boundary={marker}", "X-CSRF-Token": SESSION.csrf})
    with SESSION.open(request, timeout=10) as response:
        if response.status != 202:
            raise RuntimeError("Expected the upload API to queue the file")
        return json.load(response)["id"]


def stored(ip):
    code = """
import json, os, sys
from pymongo import MongoClient
with MongoClient(os.environ['MONGO_URL'], tz_aware=True) as client:
    db = client[os.environ['MONGO_DB']]
    query = {'source_ip': sys.argv[1]}
    scores = list(db.ml_shadow_scores.find(query))
    beat = db.service_status.find_one({'_id': 'ml-shadow'})
    model = db.ml_model.find_one({'_id': scores[0]['model_version']}) if scores else None
    cycle = beat['details']['last_cycle'] if beat else {}
    print(json.dumps({
        'loaded_at': model['loaded_at'].timestamp() if model else 0,
        'scored_at': beat['heartbeat_at'].timestamp() if cycle.get('windows_scored') and not cycle.get('error') else 0,
        'scores': scores,
        'incidents': list(db.incidents.find(query, {'event_ids': 1})),
        'blocks': db.blocked_ips.count_documents(query),
    }, default=str))
"""
    return json.loads(compose("exec", "-T", "ml-shadow", "python", "-c", code, ip))


def check_kibana(*, overwrite=True):
    imported = json.loads(compose(
        "exec", "-T", "kibana", "curl", "-fsS", "-H", "kbn-xsrf: true",
        "-F", "file=@-;filename=security-dashboards.ndjson",
        f"http://localhost:5601/api/saved_objects/_import?overwrite={str(overwrite).lower()}", data=EXPORT.read_text(),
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


def check_notifications(ip, incident):
    """The incident must reach both channels: a real e-mail in Mailpit and a real webhook at the sink."""
    def emailed():
        with urlopen(f"{MAILPIT}/api/v1/messages", timeout=10) as response:
            return [m for m in json.load(response)["messages"] if ip in m["Subject"]]

    def hooked():
        code = "from urllib.request import urlopen; print(urlopen('http://127.0.0.1:9000/received').read().decode())"
        return [p for p in json.loads(compose("exec", "-T", "webhook-sink", "python", "-c", code)) if p.get("source_ip") == ip]

    mail, hook = wait_for(emailed), wait_for(hooked)
    if len(mail) != 1 or len(hook) != 1:
        raise RuntimeError(f"Expected exactly one e-mail and one webhook, got {len(mail)} and {len(hook)}")
    if incident["_id"] not in hook[0]["links"]["incident"]:
        raise RuntimeError(f"The webhook does not link the incident: {hook[0]['links']}")


def check_alert_health():
    def healthy():
        health = get("/api/v1/alerts/health")
        checks = {c["id"]: c["status"] for c in health["checks"]}
        wanted = ("detector", "rules", "notifier", "channels", "delivery")
        return health if all(checks[name] == "ok" for name in wanted) else None

    wait_for(healthy)
    status, _, body = post("/api/v1/alerts/notifications/test", {"channel": "webhook"})
    row = json.loads(body)["id"]
    if status != 202:
        raise RuntimeError("The test notification was not accepted")
    wait_for(lambda: get(f"/api/v1/alerts/notifications/{quote(row, safe='')}")["status"] == "sent" or None)


def check_incident_workflow(incident):
    base = "/api/v1/incidents/" + quote(incident["_id"], safe=":")
    post(base + "/acknowledge", {})
    post(base + "/comments", {"text": "checked by the pipeline"})
    post(base + "/resolve", {"note": "synthetic"})
    final = get(base)
    if final["status"] != "resolved" or [e["type"] for e in final["timeline"]] != ["acknowledged", "comment", "resolved"]:
        raise RuntimeError(f"Unexpected incident after the workflow: {final}")


def check_ml_monitor():
    data = get("/api/v1/ml/overview?hours=6")
    if data["model"] is None or data["scorer"]["status"] != "ok" or data["kpis"]["windows"] < 1:
        raise RuntimeError(f"The ML monitor does not see the running model: {data['scorer']}, {data['kpis']}")
    if not data["benchmark"] or data["benchmark"]["rule"]["incidents"] < 1:
        raise RuntimeError("The offline benchmark measured at image build is missing")


def check_report(day, file_ip):
    preview = get(f"/api/v1/reports/compliance/preview?kind=daily&period={day}")
    figures = preview["figures"]
    if figures["auth"]["failure"] < 5 or figures["incidents"]["total"] < 1:
        raise RuntimeError(f"The report figures miss the tested traffic: {figures['auth']['failure']}, {figures['incidents']['total']}")
    status, headers, pdf = post("/api/v1/reports/compliance", {"kind": "daily", "period": day})
    if status != 200 or not pdf.startswith(b"%PDF") or int(headers["X-Report-Pages"]) < 3:
        raise RuntimeError(f"The PDF report was not produced correctly: {status}, {headers.get('X-Report-Pages')}")
    if get("/api/v1/reports")["items"][0]["report_id"] != headers["X-Report-Id"]:
        raise RuntimeError("The generation was not recorded in the audit trail")
    return headers["X-Report-Id"]


def send_raw_failures(event):
    records = [dict(event, outcome="failure", user=f"user{i}", msg=f"raw failure {i}") for i in range(5)]
    compose("exec", "-T", "kafka", "/opt/kafka/bin/kafka-console-producer.sh",
            "--bootstrap-server", "kafka:9092", "--topic", "security-raw.v1",
            "--producer-property", "acks=all", data="".join(json.dumps(row) + "\n" for row in records))


def main():
    if os.getenv("CHECK_RAW_KAFKA") == "1":
        run_raw_check()
        return
    COMPOSE[3] = "sentinelops-shadow-check"
    COMPOSE.extend(("-f", "compose/detection.yml", "-f", "compose/alerting.yml", "-f", "compose/ml-shadow.yml", "--profile", "ml-shadow"))
    sign_in()
    exercise()


def run_raw_check():
    """Exercise the prepared local test stack using an existing test administrator."""
    global BASE, KIBANA, SESSION
    COMPOSE[3] = "sentinelops-test"
    COMPOSE[5] = ".env.test"
    COMPOSE.extend(("-f", "compose/detection.yml", "-f", "compose/alerting.yml",
                    "-f", "compose/ml-shadow.yml", "--profile", "ml-shadow"))
    BASE = "http://127.0.0.1:18000"
    KIBANA = "http://127.0.0.1:15601"
    SESSION = signed_in_opener(BASE)
    with urlopen(KIBANA + "/api/saved_objects/_find?type=dashboard", timeout=10) as response:
        if json.load(response)["total"] == 0:
            check_kibana(overwrite=False)
    exercise(raw=True)


def exercise(*, raw=False):

    marker = uuid4().hex
    ip = str(IPv6Address(int(IPv6Address("2001:db8::")) | (int(marker, 16) & ((1 << 96) - 1))))
    now = int(datetime.now(UTC).timestamp())
    timestamp = datetime.fromtimestamp(now - now % 300 - 10, tz=UTC).isoformat()
    file_id = upload(marker, ip, timestamp, success_only=raw)
    event = {
        "ts": timestamp, "level": "INFO", "service": "auth", "host_name": marker,
        "action": "login", "outcome": "success", "src_ip": ip, "user": "user0", "msg": "live validation",
    }
    if raw:
        send_raw_failures(event)
    else:
        compose("exec", "-T", "logstash", "bash", "-c", "cat >/dev/tcp/127.0.0.1/5044",
                data=json.dumps(event) + "\n")
    query = urlencode({"ip": ip, "record": "false"})

    def ready(*, after=None):
        meta = get(f"/api/v1/files/{file_id}")
        logs = get(f"/api/v1/logs?{query}")
        if meta["status"] != "indexed" or logs["total"] != 6:
            return None
        if meta["rows_indexed"] != (1 if raw else 5) or meta["rows_rejected"]:
            raise RuntimeError(f"Unexpected upload metadata: {meta}")
        if raw and sum(row["event"]["dataset"] == "sentinelops.kafka_raw" for row in logs["items"]) != 5:
            raise RuntimeError("Expected five events from the raw Kafka input")
        result = stored(ip)
        if after is not None and not (after < result["loaded_at"] <= result["scored_at"]):
            return None
        if len(result["incidents"]) != 1 or result["blocks"] != 1 or not result["scores"]:
            return None
        if len(result["scores"]) != 1:
            raise RuntimeError(f"Unexpected score count: {result}")
        score = result["scores"][0]
        expected = [6, 5, 5 / 6, 5]
        return score if score["features"] == expected else None

    initial = wait_for(ready)
    restarted_at = datetime.now(UTC).timestamp()
    compose("restart", "ml-shadow")
    wait_for(lambda: ready(after=restarted_at))
    final = stored(ip)
    if len(final["scores"]) != 1 or final["scores"][0]["_id"] != initial["_id"] or len(final["incidents"]) != 1:
        raise RuntimeError(f"Unexpected state after scorer restart: {final}")
    get("/api/v1/stats?days=7")
    if not get("/api/v1/stats?days=7")["cached"]:
        raise RuntimeError("The second stats request did not hit Redis")
    check_incident_views(ip, final["incidents"][0])
    check_notifications(ip, final["incidents"][0])
    check_alert_health()
    check_ml_monitor()
    report = check_report(timestamp[:10], ip)
    check_incident_workflow(final["incidents"][0])
    if raw:
        if "sentinelops-security-authentication" not in get_html("/kibana?period=15m"):
            raise RuntimeError("The authentication dashboard is missing from the test stack")
        print("CSV: 1 indexed row. Raw Kafka: 5 indexed rows. One rule incident and simulated block.")
    else:
        check_kibana()
        print("CSV: 5 indexed rows. TCP: 1 indexed row. One rule incident and simulated block.")
    print("Shadow score: one document after restart, with features [6, 5, 5/6, 5].")
    print("Incident inbox, five evidence links, Redis cache hit and Kibana embed verified.")
    print("E-mail and webhook delivered once; alert health green; test notification sent.")
    print(f"ML monitor sees the running model; report {report} produced and audited; incident acknowledged and resolved.")


if __name__ == "__main__":
    main()
