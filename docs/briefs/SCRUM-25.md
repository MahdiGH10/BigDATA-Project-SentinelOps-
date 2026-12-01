# SCRUM-25 — Stats API (4 KPIs) + /health with real dependency checks

Jira: https://mgharbi031.atlassian.net/browse/SCRUM-25 · Sprint S2 Backend · Requirement M3 / M4 (PDF p.9-10; health: module L, p.16)
Branch: `feat/SCRUM-25-stats-health` (from `develop`; see "Merge note" about PR #3)

## Goal
1. `GET /api/v1/stats`: the numbers and chart series the overview page (SCRUM-28) needs, computed from Elasticsearch and Mongo.
2. `GET /health`: an honest status for Elasticsearch, MongoDB, Redis **and Logstash**, with the latency of each check. A dependency that is
   down is reported as such; the service never answers "healthy" while something is broken, and never invents zeros when it cannot count.

## Decisions (proposed: change anything before approving)
1. **States.** Per dependency: `up` | `degraded` | `down` (the words `/health` already uses). Overall: `healthy` | `degraded` | `down`.
   - **Elasticsearch or MongoDB down => overall `down`** (search, stats, uploads and history cannot work).
   - **Redis or Logstash down, or any dependency `degraded` => overall `degraded`** (the app still serves, but sessions/cache or ingestion are impaired).
   - Today the overall state is `down` only when *every* dependency is down; that was too optimistic.
2. **HTTP codes.** `healthy` and `degraded` => **200** (the body says `degraded`); `down` => **503**. Today `degraded` is a 503, which makes the Docker
   healthcheck mark the webapp unhealthy whenever, say, Logstash restarts. The Docker healthcheck keeps calling `/health` and now fails only when the
   app really cannot do its job; external monitors read the JSON `status`.
3. **Checks run in parallel** (a thread pool): the slowest one bounds the response (worst case about 3 s) instead of their sum. Today they run one after
   another and can exceed the 5 s Docker healthcheck timeout when several dependencies are down.
4. **Stats time basis.** KPIs are all-time plus "today" (UTC day). The chart series cover the last `days` (default 30, max 90) in daily buckets, zero-filled.
5. **Extra Scenario C numbers** in the same call (cheap, same query): `auth_success_rate`, top failing IPs, countries. Droppable.
6. **Redis cache for stats, 30 s** (`cache:stats:v1:days=<n>`, the key and TTL already in the project contract), best effort: Redis down => compute directly.
   Droppable (SCRUM-33 would add it later).
7. **Honest partial failures for stats.** Elasticsearch down => 503, never zeros. MongoDB down => 200 with `files_uploaded: null` and a `warnings` entry;
   such a response is not cached.

## `GET /health`
Existing shape kept (`status`, `dependencies` name -> state) because the home page and the Docker healthcheck read it; details are added next to it.
```json
{"status":"degraded","checked_at":"2026-12-01T22:50:00Z","took_ms":212.4,
 "dependencies":{"elasticsearch":"up","mongodb":"up","redis":"up","logstash":"down"},
 "checks":{
  "elasticsearch":{"status":"up","latency_ms":4.1,"detail":"cluster green"},
  "mongodb":{"status":"up","latency_ms":2.3,"detail":null},
  "redis":{"status":"up","latency_ms":0.9,"detail":"used_memory 1.2M"},
  "logstash":{"status":"down","latency_ms":2003.7,"detail":"unreachable (timeout)"}}}
```
| dependency | probe | `up` | `degraded` | `down` |
|---|---|---|---|---|
| elasticsearch | `ping()` + `cluster.health` | ping ok, cluster green/yellow (`detail`: "cluster green") | cluster `red` | ping fails or raises |
| mongodb | `ping` command | ok | - | fails or times out |
| redis | `PING` + `INFO memory` | ok (`detail`: used memory) | - | fails or times out |
| logstash | `GET {LOGSTASH_URL}/` + `/_node/pipelines` | status green/yellow and the four pipelines `csv json txt stream` all loaded | status red, or a pipeline missing (`detail` names it) | unreachable / timeout |

`detail` for `degraded`/`down` is a short fixed phrase (error class or "unreachable (timeout)"), never an exception message, so connection strings and
credentials cannot leak. Full errors go to the log. `latency_ms` is the time the probe took, also when it failed. Timeouts: ES 3 s, Mongo 2 s, Redis 2 s, Logstash 2 s.
`dependency_status() -> {name: state}` stays as a function (the startup connectivity check in PR #3 uses it) and is now a view over the detailed checks.

## `GET /api/v1/stats?days=30`
`days` integer 1..90, default 30, otherwise 400. One Elasticsearch request (filter and terms/date_histogram aggregations, `size: 0`) plus Mongo counts on `uploads`.
```json
{"generated_at":"2026-12-01T22:50:00Z","cached":false,
 "window":{"days":30,"from":"2026-11-01","to":"2026-12-01"},
 "kpis":{"total_logs":22129,"logs_today":0,"logs_with_errors":0,"logs_with_errors_today":0,
         "files_uploaded":12,"auth_success_rate":0.8537},
 "files":{"by_status":{"indexed":10,"queued":1,"failed":1}},
 "series":{
   "logs_per_day":[{"date":"2026-11-21","total":2011,"failures":401}],
   "by_level":[{"key":"INFO","count":18887},{"key":"WARN","count":3234}],
   "by_outcome":[{"key":"success","count":18887},{"key":"failure","count":3234},{"key":"unknown","count":8}],
   "top_failing_ips":[{"ip":"45.155.205.176","count":88}],
   "top_countries":[{"country":"TN","count":14861}]},
 "warnings":[]}
```
- `total_logs`: all documents in `security-logs-*`. `logs_today`: `@timestamp` from the start of today UTC. `logs_with_errors`: `log.level` in `ERROR`, `CRITICAL`
  (all time) and `..._today`.
- `files_uploaded`: number of documents in Mongo `uploads`; `files.by_status` from a Mongo group-by.
- `auth_success_rate` = success / (success + failure) over events with a known outcome; `null` when there are none (the KPI definition of the analysis document; never 0 or 1 by default).
- `series.logs_per_day`: one bucket per day of the window, zero-filled, `total` and `failures` (`event.outcome = failure`).
- `top_failing_ips`: top 10 `source.ip` among failures; `top_countries`: top 10 `source.geo.country_iso_code` (events without a country are not counted, never labelled).
- Errors: JSON `{error, detail}`: 400 bad `days`, 503 Elasticsearch unavailable.
- Cache: `cache:stats:v1:days=<days>` for 30 s; `cached: true` and the original `generated_at` on a hit.

## New config keys (`config.py`)
`LOGSTASH_URL` (default `http://logstash:9600`, the compose service name, so no compose change), `LOGSTASH_PIPELINES` (`csv,json,txt,stream`),
`STATS_CACHE_TTL_S=30`, `STATS_DEFAULT_DAYS=30`, `STATS_MAX_DAYS=90`.

## Files (only these)
- `webapp/app/routes/health.py`: detailed parallel checks, new overall rule, `dependency_status()` kept
- `webapp/app/services/stats.py` (new), `webapp/app/routes/stats.py` (new)
- `webapp/app/__init__.py`: register the stats blueprint; `webapp/app/config.py`: the keys
- `webapp/tests/test_health.py` (updated for the new rule and details), `webapp/tests/test_stats.py` (new)
- `docs/JOURNAL.md`: one entry (batched with the pending ones after the ingestion-fix PR is merged)

Do **not** touch: `elk/`, `docker-compose.yml`, `compose/`, the home page template, the upload / reconciler / search code. No new dependencies
(Logstash is probed with the standard library).

## Tests (stubs for ES, Mongo, Redis and the Logstash HTTP call; injectable clock)
- health: every row of the table (up, degraded, down per dependency); overall rule for each combination of ES/Mongo/Redis/Logstash failures; HTTP 200 for
  healthy and degraded, 503 for down; latency present and non-negative also on failure; checks really run in parallel (total time near the slowest stub, not the sum);
  `detail` never contains the exception message or a URL with credentials; existing keys `status` and `dependencies` unchanged; `dependency_status()` returns name -> state
- stats: all KPIs and series from a canned ES response; today boundary (UTC); zero-filled days; success rate with no known outcome => `null`; `days` bounds; ES down => 503
  (no body of zeros); Mongo down => 200 with `files_uploaded: null` and a warning and no cache write; cache hit returns `cached: true`; Redis down => still answers; partial results not cached
- `ruff check webapp` clean, `make test` green

## Done when
- [ ] `GET /api/v1/stats` returns total logs, logs today, ERROR/CRITICAL count, files uploaded and the chart series
- [ ] `GET /health` reports `up/degraded/down` for ES, Mongo, Redis and Logstash with a latency per check
- [ ] a dependency that is down gives an honest `degraded` / `down`, never a fake green; stats never invents zeros
- [ ] tests above pass, `ruff` clean
- [ ] live evidence in the PR: (a) stats numbers equal direct Elasticsearch counts and the Mongo `uploads` count/by-status; (b) `/health` with everything up (four `up`, latencies);
      (c) Logstash stopped => `degraded`, HTTP 200; Redis stopped => `degraded`, 200; MongoDB stopped => `down`, 503; Elasticsearch stopped => `down`, 503 and `/api/v1/stats` 503;
      (d) with every dependency stopped `/health` answers in about 3 s or less (parallel checks); (e) second stats call `cached: true`, Redis key TTL at most 30 s;
      (f) the container's own Docker healthcheck command succeeds while degraded and fails while down
- [ ] PR opened against `develop` with the template filled; Jira SCRUM-25 commented with the PR link

## Merge note
PR #3 (startup connectivity check) also edits `routes/health.py` (it extracts `dependency_status()`). This branch keeps that function name and return type, so the
two fit together; whichever merges second gets a small conflict in that file, which I resolve.

## Out of scope
Overview page and charts (SCRUM-28), alert and incident KPIs (alerts by severity, MTTR: S4 once incidents exist), Prometheus metrics and Grafana (module L), the general
Redis cache and rate limiting layer (SCRUM-33), Kibana dashboards (SCRUM-31).
