# SentinelOps — project brain for Claude Code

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
- Every change belongs to a Jira story `SCRUM-NN` (project "BigData project", board 1, cloud site mgharbi031.atlassian.net).
- Branch: `feat/SCRUM-NN-short-slug` (or `fix/`, `docs/`, `chore/`). Never commit directly to `main`.
- Commit message: `SCRUM-NN: imperative summary` (≤72 chars), body explains WHY.
- **No AI attribution anywhere**: no `Co-Authored-By`, no "Generated with Claude Code", no session links,
  in commits, PRs, code comments or docs. Mahdi is the author. The `.githooks/commit-msg` hook enforces this.
- Before committing: `make test` must pass; `docker compose config -q` must pass.
- PR via `gh pr create` using `.github/pull_request_template.md`. Mahdi reviews and merges himself.
- Jira via the Atlassian MCP: move story to *In Progress* when starting, comment the PR link,
  move to *Done* only after Mahdi merged (`/done`).
- Use the commands: `/story SCRUM-NN`, `/done SCRUM-NN`, `/standup`, `/explain <topic>`.

## Working with Mahdi
- He is the engineer; you are the implementer. Before coding a story, show a **≤10-line plan** and wait for "go".
- At real design decisions (schema change, rule logic, thresholds, UX choice) stop and ask with 2–3 options + your pick.
- Leave the core detection logic (`webapp/app/alerting/rules.py`, when created) for Mahdi to write or approve line by line.
- After each story append 3–5 lines to `docs/JOURNAL.md`: what was built, why, what Mahdi should be able to explain at the defense.
- Keep replies short. No essays.

## Coding conventions
Python: type hints, small functions, `ruff`-clean, no print (use `logging`). Flask blueprints per domain.
All API errors → JSON `{error, detail}` with proper status (400/401/403/404/413/429/503).
Tests next to features (`webapp/tests/test_<feature>.py`); mock ES/Mongo/Redis in unit tests.
