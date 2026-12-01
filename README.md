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

## Repo
| Path | What |
|---|---|
| `docker-compose.yml` | ES, Kibana, Logstash, MongoDB, Redis, webapp (+ worker, mailpit, generator later) |
| `elk/elasticsearch/security-logs-template.json` | strict ECS-style mapping |
| `elk/logstash/pipeline/` | `01-csv` `02-json` `03-txt` `04-stream` + shared `90-normalize` `99-output` |
| `webapp/` | Flask app + tests |
| `scripts/gen_logs.py` | synthetic auth logs with brute-force / foreign-login / SQLi scenarios |
| `compose/`, `env/` | dev / staging / prod overrides and env examples (`make up ENV=staging`) |
| `docs/PLAYBOOK.md` | day-by-day plan and workflow |
| `docs/ENVIRONMENTS.md`, `docs/GIT_WORKFLOW.md` | environments and branching model |

Only ports 8000 and 5601 are published (localhost). ES security is disabled for local development only.
