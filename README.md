# SentinelOps

Security-log monitoring for authentication events — **ELK 8 · Flask 3 · MongoDB 7 · Redis 7 · Docker**.
Mini-Projet ELK (ITBS, Oct 2026) · Scenario C: Sécurité et Authentification · Author: **Mahdi Gharbi**.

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
The pages load Tailwind, Chart.js, jQuery and DataTables from CDNs, so the browser needs internet access. No login yet.

## Kibana security dashboard

1. Start the stack and ingest the demo logs using the Quick start commands above.
2. Open Kibana at `http://localhost:5601` in the **Default** space. Go to **Stack Management → Saved Objects → Import** and select [`security-authentication.ndjson`](kibana/exports/security-authentication.ndjson). For updates, select **Automatically overwrite conflicts** to keep the dashboard link stable.
3. In SentinelOps, open **Kibana / ELK**. The timeline, top ten source IPs and GeoIP map share the selected time range. The default is **Last 30 days** with a **1-minute** refresh. Use **Ouvrir dans Kibana** for the full-screen dashboard.

The bundle contains the dashboard, two Lens charts, a map and the `security-logs-*` data view. The map groups failed logins that have coordinates from Logstash and uses Elastic Maps Service for its basemap. Use a browser with WebGL for the map.

[Desktop screenshot](docs/screenshots/kibana.jpg) · [Mobile screenshot](docs/screenshots/kibana-mobile.jpg)

## Simulator (Scenario C)
Fictional traffic of all five log types, with attacks on demand. Nothing is sent to any real machine.
```bash
make sim SCENARIO=baseline,brute_force,sqli ARGS="--count 2000 --seed 42"   # files + manifest.json in data/sim/
make sim-stream SCENARIO=baseline,port_scan ARGS="--rate 5 --duration 60"   # live into Logstash
```
Scenarios: `baseline brute_force sqli port_scan forbidden_country sensitive_access admin_abuse volume_spike silence`.
Upload the files on the Importer page. `manifest.json` says what was planted and which alerts should fire
(the data itself carries no attack marker). `silence` removes events from files, or from the stream while it runs.

## API
Interactive documentation (Swagger UI): **http://localhost:8000/apidocs** · OpenAPI file: [`docs/api/openapi.json`](docs/api/openapi.json)

| Endpoint | What it does |
|---|---|
| `POST /api/v1/files/validate` | Check a log file and preview 10 rows; stores nothing |
| `POST /api/v1/files` | Upload CSV / JSONL / TXT; Logstash ingests it (202 + id) |
| `GET /api/v1/files` | Uploads, newest first (`page`, `page_size`, `status`) |
| `GET /api/v1/files/{file_id}` | One upload and its real ingestion progress |
| `GET /api/v1/logs` | Search events (`q`, `level`, `service`, `from`, `to`, `ip`, `user`, `outcome`, `file_id`, `sort`, `page`) |
| `GET /api/v1/logs/export` | Same filters, as CSV |
| `GET /api/v1/logs/{log_id}` | One event |
| `GET /api/v1/search-history` | Recent searches |
| `GET /api/v1/stats` | Overview KPIs and chart series (`days`) |
| `GET /health` | Elasticsearch, MongoDB, Redis and Logstash status with latency |

Errors are JSON `{error, detail}`. There is **no authentication or rate limiting yet** (SCRUM-32 / SCRUM-33); only run this locally.
After changing the API: `cd webapp && python -m app.openapi > ../docs/api/openapi.json`.

## Repo
| Path | What |
|---|---|
| `docker-compose.yml` | ES, Kibana, Logstash, MongoDB, Redis, webapp (+ worker, mailpit, generator later) |
| `elk/elasticsearch/security-logs-template.json` | strict ECS-style mapping |
| `elk/logstash/pipeline/` | `01-csv` `02-json` `03-txt` `04-stream` + shared `90-normalize` `99-output` |
| `kibana/exports/` | Importable Kibana security dashboard and its dependencies |
| `webapp/` | Flask app + tests |
| `scripts/gen_logs.py` | synthetic auth logs with brute-force / foreign-login / SQLi scenarios |
| `compose/`, `env/` | dev / staging / prod overrides and env examples (`make up ENV=staging`) |
| `docs/PLAYBOOK.md` | day-by-day plan and workflow |
| `docs/ENVIRONMENTS.md`, `docs/GIT_WORKFLOW.md` | environments and branching model |

Only ports 8000 and 5601 are published (localhost). ES security is disabled for local development only.
