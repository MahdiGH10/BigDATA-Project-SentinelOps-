# SentinelOps

Security-log monitoring for authentication events — **ELK 8 · Flask 3 · MongoDB 7 · Redis 7 · Docker**.
Mini-Projet ELK (ITBS, Oct 2026) · Scenario C: Sécurité et Authentification · Author: **Mahdi Gharbi**.

## Business problem and solution

Security and IT teams need to turn scattered authentication and infrastructure logs into searchable evidence and actionable alerts. SentinelOps demonstrates an incident-oriented dashboard, log importing, investigation views and operational reporting. Its included screenshots and synthetic datasets provide a reproducible portfolio demo, not evidence of monitoring a customer's live systems.

**Demo walkthrough:** [SOC overview](docs/screenshots/vue-soc.jpg) · [Log import](docs/screenshots/importer.jpg) · [Investigation](docs/screenshots/explorer.jpg) · [Kibana dashboards](docs/screenshots/kibana.jpg).

## How it works
```
 upload (csv/jsonl/txt) ─► webapp ─► staging ─atomic mv─► /data/watch/<fmt> ─► Logstash ─┐
 live stream (json) ──────────────────────────────────────► Logstash tcp:5044 ──────────┤
                                                                                       ▼
                       normalize (one schema, GeoIP on public IPs only)  ─►  Elasticsearch security-logs-YYYY.MM.DD
                                                                                       │
        browser ◄── Flask (search, stats, alerts UI, Socket.IO) ◄──────────────────────┤
        Kibana dashboards ◄────────────────────────────────────────────────────────────┘
        MongoDB: uploads, history, users, rules, incidents · Redis: cache, sessions, rate limits, queues
```

## Quick start
```bash
make setup
make up                     # http://localhost:8000  ·  http://localhost:5601
make seed && make ingest-sample && make count
```

## Interface web (http://localhost:8000)
| Page | Ce qu'on y fait |
|---|---|
| **Vue SOC** `/` | 4 indicateurs, succès/échecs par jour, répartition par niveau, 10 derniers événements |
| **Importer** `/upload` | glisser-déposer CSV / JSONL / TXT, aperçu de 10 lignes, progression, statut réel, historique des fichiers |
| **Explorer** `/search` | recherche libre, niveau, service, dates ; 50 par page, détail d'un événement, export CSV |
| **Historique** `/history` | les recherches enregistrées, à relancer |
| **Kibana / ELK** `/kibana` | tableau de bord des échecs de connexion, avec période et actualisation réglables |

![Vue SOC](docs/screenshots/vue-soc.jpg)
![Importer](docs/screenshots/importer.jpg)
![Explorer](docs/screenshots/explorer.jpg)
<img src="docs/screenshots/explorer-mobile.jpg" alt="Explorer sur téléphone" width="280">

Searches default to the last 30 days (90 at most): run `make seed` and upload fresh samples shortly before a demo.
The pages load Tailwind, Chart.js, jQuery and DataTables from CDNs, so the browser needs internet access. For account setup and role-based access, see Accounts and roles below.

## Kibana security dashboards

1. Start the stack and ingest the demo logs using the Quick start commands above.
2. Open Kibana at `http://localhost:5601` in the **Default** space. Go to **Stack Management → Saved Objects → Import** and select [`security-dashboards.ndjson`](kibana/exports/security-dashboards.ndjson). For updates, select **Automatically overwrite conflicts** to keep the dashboard links stable.
3. In SentinelOps, open **Kibana / ELK** and select a dashboard. The default period is the last **15 minutes**, with automatic refresh every **0.5 seconds** so new events appear while the dashboard is open. **Actualiser** still refreshes it on demand. The display updates after Logstash and Elasticsearch ingest each event; this refresh setting cannot guarantee a 0.5-second end-to-end ingestion delay.

The bundle contains five dashboards and their panels using the shared `security-logs-*` data view.

To see all five dashboards respond to an upload, import [`soc-demo.csv`](data/examples/soc-demo.csv) from **Importer**. The file contains 317 synthetic events dated December 2, 2026. Wait for **Indexé** and **317 / 317**, then open **Kibana / ELK**, select a period covering the sample, and click **Actualiser**. The authentication ranking gains 155 failures from `192.0.2.181`.

Importer shows the file format and the confirmed Elasticsearch count as ingestion progresses. MongoDB stores the upload metadata and status in `uploads`. Supported formats are CSV, JSON Lines and TXT.

| Dashboard | What to look for |
|---|---|
| Authentification | Successful and failed authentication over time, recurring source IPs, and failures with real GeoIP coordinates |
| Intrusions | Detection volume, types such as SQL injection attempts, and source IPs with login failures to investigate |
| Accès sensibles | File and database access, frequently accessed paths, and accounts that accessed confidential paths in the demo |
| Pare-feu et IDS | Allowed and denied connections, IDS alerts, and destination ports associated with those refusals or alerts |
| Audit | Configuration and account changes, types of administrative action, and which accounts performed them |

The GeoIP map uses Elastic Maps Service for its basemap and requires WebGL.

[Desktop screenshot](docs/screenshots/kibana.jpg) · [Mobile screenshot](docs/screenshots/kibana-mobile.jpg)

## Simulator (Scenario C)
Fictional traffic of all five log types, with attacks on demand. Nothing is sent to any real machine.
```bash
make sim SCENARIO=baseline,brute_force,sqli ARGS="--count 2000 --seed 42"   # files + manifest.json in data/sim/
make sim-stream SCENARIO=baseline,port_scan ARGS="--rate 5 --duration 60"   # live into Logstash
make sim-stream ARGS="--rate 2 --count 10000"  # one event every 0.5 s, then stop at 10,000
```

Press **Ctrl+C** in the stream terminal to stop early. In **Kibana / ELK**, select **15 min** and click **Actualiser** to see the new events.
Scenarios: `baseline brute_force sqli port_scan forbidden_country sensitive_access admin_abuse volume_spike silence`.
Upload the files on the Importer page. `manifest.json` says what was planted and which alerts should fire
(the data itself carries no attack marker). `silence` removes events from files, or from the stream while it runs.

## API
Interactive documentation (Swagger UI): **http://localhost:8000/apidocs** · OpenAPI file: [`docs/api/openapi.json`](docs/api/openapi.json)

| Endpoint | What it does |
|---|---|
| `GET /api/v1/auth/session` | Who is signed in, plus the CSRF token to send on writes |
| `POST /api/v1/auth/login` | Sign in (JSON `username`, `password`); sets the session cookie |
| `POST /api/v1/auth/logout` | Sign out |
| `POST /api/v1/files/validate` | Check a log file and preview 10 rows; stores nothing |
| `POST /api/v1/files` | Upload CSV / JSONL / TXT; Logstash ingests it (202 + id) |
| `GET /api/v1/files` | Uploads, newest first (`page`, `page_size`, `status`) |
| `GET /api/v1/files/{file_id}` | One upload and its real ingestion progress |
| `GET /api/v1/logs` | Search events (`q`, `level`, `service`, `from`, `to`, `ip`, `user`, `outcome`, `file_id`, `sort`, `page`) |
| `GET /api/v1/logs/export` | Same filters, as CSV |
| `GET /api/v1/logs/{log_id}` | One event |
| `GET /api/v1/search-history` | Recent searches |
| `GET /api/v1/stats` | Overview KPIs and chart series (`days`) |
| `GET /api/v1/alerts/health` | Is alerting working: checks, channels, delivery, what is missing (`summary=1` for the badge) |
| `GET /api/v1/alerts/stats` | Incidents per day, top rules, MTTA and MTTR (`days`) |
| `GET /api/v1/alerts/notifications` | Recent notifications with attempts and errors |
| `GET /api/v1/alerts/notifications/{notification_id}` | One notification |
| `POST /api/v1/alerts/notifications/test` | Send a test through the real delivery path (admin) |
| `GET /api/v1/incidents` | Incidents, newest first (`status`, `severity`) |
| `GET /api/v1/incidents/{incident_id}` | One incident with its timeline |
| `POST /api/v1/incidents/{incident_id}/acknowledge` | Take it in charge |
| `POST /api/v1/incidents/{incident_id}/resolve` | Resolve it, with an optional note |
| `POST /api/v1/incidents/{incident_id}/comments` | Add a comment |
| `GET /api/v1/ml/overview` | Is the model doing its job: verdict, checks, charts (`hours`) |
| `GET /api/v1/ml/window` | Drill down into one scored window (`ip`, `start`) |
| `GET /api/v1/reports` | Reports generated so far (audit trail) |
| `GET /api/v1/reports/compliance/preview` | The figures a report would contain (`kind`, `period`) |
| `GET /api/v1/reports/compliance` | Monthly compliance PDF (`month=YYYY-MM`) |
| `POST /api/v1/reports/compliance` | Generate the PDF (`kind` daily or monthly, `period`) |
| `GET /health` | Elasticsearch, MongoDB, Redis and Logstash status with latency |

Errors are JSON `{error, detail}`. Everything except `/health`, the documentation and the sign-in calls needs a session (401 without
one, 403 when the role lacks the permission or the CSRF token is missing). There is **no rate limiting yet** (SCRUM-33).
After changing the API: `cd webapp && python -m app.openapi > ../docs/api/openapi.json`.

## Accounts and roles
There is no sign-up. An operator creates accounts; the password is typed at a hidden prompt (or piped with `--password-stdin`), never
passed as an argument:

```sh
docker compose exec webapp flask --app app:create_app users create --username alice --role admin
docker compose exec webapp flask --app app:create_app users --help     # set-password, set-role, deactivate, activate, list
```

| Role | Can |
|---|---|
| `admin` | Everything an analyst can, plus manage alert rules |
| `analyst` | Search and export logs, import files, read stats and Kibana, work incidents; reads alert rules |
| `auditor` | Read and export logs, read stats, uploads, incidents and Kibana; changes nothing |

Search history is private: each user sees only their own. Sessions last 8 hours; deactivating an account or changing its role applies on
its next request. Set `SESSION_COOKIE_SECURE=1` once the app is served over HTTPS. Outside `APP_ENV=dev` the app refuses to start with
a placeholder or short `FLASK_SECRET_KEY`. Kibana on port 5601 and the data services are **not** behind this sign-in (they stay on the
local network); the full policy is in [`docs/briefs/SCRUM-32.md`](docs/briefs/SCRUM-32.md).

## Alerting, ML monitoring and reports
The full pipeline with alerting and the shadow model is the base stack plus four overlay files:

```sh
dc="docker compose --env-file .env -f docker-compose.yml -f compose/dev.yml -f compose/kafka.yml -f compose/detection.yml -f compose/alerting.yml -f compose/ml-shadow.yml --profile ml-shadow"
$dc up -d --build
```

| Page | What it answers |
|---|---|
| `/alerts` | Does alerting work? Detector and notifier heartbeats, Kafka lag, channels, delivery, response time, and what is still missing. Administrators can send a test e-mail or webhook. |
| `/incidents` | Acknowledge, resolve and comment; every action records who and when. |
| `/ml` | Is the model doing its job? Verdict, agreement with the rule engine, drift, offline benchmark, anomalies with drill-down. The model creates no alert. |
| `/reports` | Daily or monthly PDF (aggregates only), with an audit trail. Also: `flask --app app:create_app reports generate --kind monthly --period 2026-11 --out r.pdf`. |

Notifications: by default e-mail goes to Mailpit (inbox at http://127.0.0.1:8025, this machine only) and webhooks to a local sink, so
nothing leaves your machine. Set `NOTIFY_SMTP_*`, `NOTIFY_WEBHOOK_URL` and `NOTIFY_WEBHOOK_FORMAT` (generic, slack, discord, teams) in
`.env` for real channels; `NOTIFY_COOLDOWN_SECONDS` (900) silences repeats for the same rule and IP.

## Repo
| Path | What |
|---|---|
| `docker-compose.yml` | ES, Kibana, Logstash, MongoDB, Redis, webapp (+ worker, mailpit, generator later) |
| `elk/elasticsearch/security-logs-template.json` | strict ECS-style mapping |
| `elk/logstash/pipeline/` | `01-csv` `02-json` `03-txt` `04-stream` + shared `90-normalize` `99-output` |
| `kibana/exports/` | Importable Kibana security dashboards and their dependencies |
| `webapp/` | Flask app + tests |
| `scripts/gen_logs.py` | synthetic auth logs with brute-force / foreign-login / SQLi scenarios |
| `compose/`, `env/` | dev / staging / prod overrides and env examples (`make up ENV=staging`) |
| `docs/PLAYBOOK.md` | day-by-day plan and workflow |
| `docs/ENVIRONMENTS.md`, `docs/GIT_WORKFLOW.md` | environments and branching model |

Only ports 8000 and 5601 are published (localhost). ES security is disabled for local development only.

## Optional Kafka streaming and replay

Add `-f compose/kafka.yml` to the normal Compose arguments to route the four
normalized Logstash inputs through `security-events.v1`. A separate
`logstash-indexer` service reads that topic and writes the existing
`security-logs-*` indices. It uses the event ID generated before Kafka as the
Elasticsearch document ID so replay updates the same document. The upload
reconciler still verifies progress from Elasticsearch.

For an isolated recovery demo, run the following from the repository root.
Keep traffic generators off the scratch project while the check runs.

```bash
mkdir -p data/staging data/watch/{csv,json,txt}
ES_HEAP=512m LS_HEAP=384m WEB_PORT=18057 docker compose \
  -p sentinelops-kafka-check --env-file .env.example \
  -f docker-compose.yml -f compose/kafka.yml \
  up -d --build --wait --wait-timeout 240 logstash logstash-indexer webapp reconciler

python3 scripts/check_kafka_recovery.py
```

The script stops the scratch indexer, sends 1,000 events, waits for Kafka to
hold them and then starts the indexer. It checks Elasticsearch IDs against
Kafka and measures restart to search visibility. It rewinds the scratch
consumer group and confirms Elasticsearch updates those same documents.
Stop the scratch services with the same Compose prefix and
`stop` to keep the volumes and offsets for inspection.

The local broker has one partition and one replica. Events are retained for
up to about 24 hours or 256 MiB per partition, subject to segment cleanup.
Recovery covers events already accepted by Kafka while data still exists in
that topic. The simulator's TCP input has no end-to-end acknowledgement.

## Optional authentication detection worker

Add `-f compose/detection.yml` after the Kafka overlay. The worker listens to
`security-events.v1` in its own Kafka consumer group. Five distinct failed
`login` events for one IP in a fixed UTC window create one simulated incident
in MongoDB, with the five Elasticsearch event IDs as evidence. Windows default
to 300 seconds and can be changed with `DETECTION_WINDOW_SECONDS`
(1–3600). A burst split across two windows can fall below the threshold in both.

The worker retains short-term counting state for 48 hours after each window
ends and ignores events older than 48 hours. Incidents persist independently.
The detector commits its Kafka offset after MongoDB acknowledges the writes.
Replay neither adds evidence twice nor resets an incident's status. The worker
has no access to firewall controls.

To try the rule in an isolated Kafka and MongoDB project using synthetic
normalized events, run from the repo root:

```bash
docker compose -p sentinelops-detection-check --env-file .env.example \
  -f docker-compose.yml -f compose/kafka.yml -f compose/detection.yml \
  up -d --build --wait --wait-timeout 180 auth-detector
python3 scripts/check_auth_detection.py
```

The check deliberately stops the scratch worker and rewinds its consumer
group twice. Run it without other producers on the scratch project.
