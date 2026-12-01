# SentinelOps — project brain for coding agents (opencode)

Read this file fully before any work. Owner and sole author: **Mahdi Gharbi** (ITBS, Mini-Projet ELK, Scenario C).
Deadline: **Mon 30 Nov 2026** (hard). Today's plan is in `docs/PLAYBOOK.md`.

## What we build
A security-log monitoring platform for the **authentication** domain (Scenario C):
users upload auth logs (CSV / JSONL / TXT) or stream them live → Logstash parses and normalizes →
Elasticsearch stores (`security-logs-YYYY.MM.DD`) → Flask web app searches, charts, alerts →
Kibana for dashboards. MongoDB keeps app state; Redis does cache, sessions, rate limits, cooldowns, queues.

Scenario C KPIs: failed logins per IP, geo of suspicious logins, auth success rate, alerts by severity, incident MTTR.
Use cases: 5 failed logins from one IP → **simulated** block (stored in `blocked_ips`, never iptables);
login from a non-allowed country → SOC alert (real GeoIP only, never invented); monthly compliance report.

## Imposed stack (professor's PDF — do not change)
Elasticsearch / Logstash / Kibana **8.x**, MongoDB **7**, Redis **7**, Docker + Compose, **Flask 3**, Python 3.12.
Frontend: Jinja2 + Tailwind (CDN) + Chart.js. Real-time: Flask-SocketIO with Redis message queue.

## Architecture rules (ADRs — break none without asking Mahdi)
1. Files ALWAYS go through Logstash: webapp writes to a private tmp dir, then **atomic move** into
   `/data/watch/<format>/<file_id>.<ext>`. Flask never bulk-indexes uploaded files.
2. One event schema for every source (ECS-inspired, `dynamic: strict`) — see
   `elk/elasticsearch/security-logs-template.json`. New field ⇒ update template + all pipelines + tests.
3. Pipelines: `01-csv`, `02-json`, `03-txt`, `04-stream`, all share `90-normalize.conf` and `99-output.conf`.
4. Upload status comes from **real ES counts per `file.id`** (reconciler), never from "file moved".
5. Alert evaluation runs only in the **worker** container (never inside gunicorn).
6. Only ports 8000 (web) and 5601 (Kibana) are published. ES, Mongo, Redis stay on the internal network.
7. Secrets only in `.env` (never committed). Demo notifications go to Mailpit / local webhook.

## Data contracts (source of truth)
- ES template: `elk/elasticsearch/security-logs-template.json`
- Mongo collections: uploads, search_history, users, alert_rules, incidents, notifications, blocked_ips
- Redis keys: `cache:stats:*` (30s), `cache:search:<hash>` (60s), `session:<id>` (8h), `rl:<ip>:<route>` (60s),
  `cooldown:<rule>:<dedup_key>`, `rq:queue:ingest|notify`, pub/sub `events.live`
- REST: `/api/v1/...` (files, logs, stats, search-history, alert-rules, incidents, reports/compliance), `/health`

## Repo map
```
docker-compose.yml        all services
elk/elasticsearch/        index template
elk/logstash/             pipelines.yml + pipeline/*.conf
webapp/app/               Flask app (factory in __init__.py, blueprints in routes/)
webapp/tests/             pytest
scripts/gen_logs.py       synthetic auth logs (csv/jsonl/txt + attack scenarios)
docs/                     PLAYBOOK, architecture, journal
```

## Commands
`make up` · `make down` · `make ps` · `make logs s=logstash` · `make test` · `make seed` · `make hooks`

## Workflow (mandatory)
- Work arrives as a **task brief** (`docs/briefs/SCRUM-NN.md`) written by the tech lead. Implement exactly that brief:
  only the files it lists, the contracts it gives, and make its tests pass. Do not refactor unrelated code.
- If the brief is unclear or contradicts this file, STOP and ask. Never invent fields, endpoints or services.
- Branch: `feat/SCRUM-NN-short-slug`. Never commit to `main`.
- Commit: Conventional Commits, e.g. `feat(upload): add validation service` (types: feat, fix, docs, style, refactor,
  perf, test, build, ci, chore, revert; hook-enforced). No Jira key in commit messages: the key lives in the branch name
  and the PR description. No AI attribution lines anywhere.
- Done = `make test` passes + `docker compose config -q` passes + every checkbox in the brief's "Done when".
- Finish by printing: files changed, test output, anything you could not do.

## Coding conventions
Python: type hints, small functions, `ruff`-clean, no print (use `logging`). Flask blueprints per domain.
All API errors → JSON `{error, detail}` with proper status (400/401/403/404/413/429/503).
Tests next to features (`webapp/tests/test_<feature>.py`); mock ES/Mongo/Redis in unit tests.
