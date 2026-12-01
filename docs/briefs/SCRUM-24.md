# SCRUM-24 — Search API: Query DSL builder, filters, 50/page, sort, CSV export

Jira: https://mgharbi031.atlassian.net/browse/SCRUM-24 · Sprint S2 Backend · Requirement M3 / M4 (PDF p.9-10, p.20)
Branch: `feat/SCRUM-24-search-api` (from `develop`; independent of the upload and reconciler PRs)

## Goal
Read access to the indexed logs: a safe, whitelisted search with filters, sorting, 50 results per page and an exact total,
a single-log detail endpoint, a CSV export of the same filters, and every search recorded in Mongo `search_history`.
Backend only (the search and results pages are SCRUM-30). No auth yet (SCRUM-32), no Redis cache yet (SCRUM-33).

## Decisions (proposed: change anything before approving)
1. **Time window.** `from`/`to` are optional. Without them the search covers the **last 30 days**
   (`LOGS_DEFAULT_WINDOW_DAYS`); a window longer than **90 days** (`LOGS_MAX_WINDOW_DAYS`) is rejected. The response echoes the window that was
   really applied, so a default is never silent.
2. **Deep paging is capped** at Elasticsearch's 10,000-result window (page ≤ 200 at 50 per page). Beyond that: 400 with a hint to narrow the filters or export.
3. **`search_history` records a search only for `page == 1`** (a new query), not for every page click or export.
4. **Four extra exact-match filters** beyond the Jira list, needed by the drill-down in the design (click an IP/user) and by the upload detail
   page: `ip`, `user`, `outcome`, `file_id`. Easy to drop.
5. **Two small extra endpoints**, easy to drop: `GET /api/v1/logs/<id>` (the PDF's "details of a log" button) and `GET /api/v1/search-history`
   (otherwise the saved history cannot be seen or tested through the API).
6. **Export cap = 10,000 rows** (`LOGS_EXPORT_MAX_ROWS`), signalled in response headers.

## Contracts

### `GET /api/v1/logs`
Query parameters (anything else is **ignored**; nothing is ever passed to Elasticsearch as a raw query):

| param | meaning | validation |
|---|---|---|
| `q` | free text | ≤ 200 chars; `simple_query_string` on `message`, `user.name`, `service.name`, `host.name`, `url.path`, `default_operator: and`, `lenient: true` (no wildcards-first, no field targeting from user input) |
| `level` | `log.level` | comma list of `DEBUG,INFO,WARN,ERROR,CRITICAL` (`WARNING` accepted as `WARN`), case-insensitive, max 5 → 400 otherwise |
| `service` | `service.name` | comma list, each `[A-Za-z0-9._-]{1,64}`, max 10 |
| `from`, `to` | `@timestamp` range | ISO-8601 date or datetime; no offset = UTC; a date-only `to` means the end of that day; `from > to` → 400; window > max → 400 |
| `ip` | `source.ip` | must parse as an IPv4/IPv6 address |
| `user` | `user.name` | ≤ 64 chars, exact |
| `outcome` | `event.outcome` | `success` or `failure` |
| `file_id` | `file.id` | 32 lowercase hex |
| `page` | page number | integer 1..200; page size is fixed at **50** |
| `sort` | order | one of `timestamp`, `level`, `service`, optionally prefixed `-` for descending; default `-timestamp`; unknown value → 400 |

Sorting maps to `@timestamp`, `log.level`, `service.name`; `event.id` is always appended as a tie-breaker so pages never overlap.

Response 200:
```json
{"items":[{"id":"<es _id>","@timestamp":"2026-11-21T23:45:54Z","log":{"level":"INFO"},"service":{"name":"ssh"},"...":"..."}],
 "total":882,"page":1,"page_size":50,"took_ms":7,
 "window":{"from":"2026-11-01T00:00:00Z","to":"2026-12-01T22:00:00Z","defaulted":true}}
```
`items` = the stored `_source` plus `id`. `total` is exact (`track_total_hits: true`). Errors: JSON `{error, detail}` with 400 (bad parameter, message names the parameter) and 503 (Elasticsearch unavailable or timing out).

### `GET /api/v1/logs/<id>`
200 with the same item shape, or 404 `{error, detail}` for an unknown id or an id that is not `[A-Za-z0-9_-]{10,64}`. Looked up with an `ids` query on `security-logs-*`.

### `GET /api/v1/logs/export`
Same parameters as the search except `page` (ignored). Streams **CSV** (`text/csv; charset=utf-8`, `Content-Disposition: attachment; filename="logs-<UTC yyyymmdd-HHMMSS>.csv"`).
- Header row, then one row per hit in the chosen sort order, **at most `LOGS_EXPORT_MAX_ROWS` (10,000)**.
- Columns: `timestamp, level, service, host, user, source_ip, country, event_action, event_outcome, url_path, message, file_id, event_id`.
- Headers: `X-Total-Hits: <exact total>`, and `X-Export-Truncated: true` when the total exceeds the cap.
- **CSV injection guard:** logs contain attacker-controlled text (user names, URLs, SQL-injection payloads). A cell starting with `=`, `+`, `-`, `@`, tab or CR is prefixed with `'` so a spreadsheet never executes it.
- The export is not written to `search_history`.

### `GET /api/v1/search-history?limit=20`
200 `{items:[...]}` newest first, `limit` 1..100. Each item as stored (below), `created_at` as ISO-8601 UTC.

### Mongo collection `search_history`
```json
{"user":null,"query":"failed password","filters":{"level":["ERROR"],"service":[],"ip":null,"user":null,"outcome":null,"file_id":null,
 "from":"2026-11-01T00:00:00Z","to":"2026-12-01T22:00:00Z"},"sort":"-timestamp","page":1,"hits":882,"took_ms":7,"created_at":"..."}
```
`user` stays `null` until auth exists (SCRUM-32), then holds the user id. The write is **best effort**: a Mongo failure is logged and never fails or delays
the search response. Index (created lazily, idempotent): `created_at` descending.

## Query shape (the contract for the builder)
`bool.filter` only (no scoring needed except `q`): `range` on `@timestamp`; `terms` for `log.level`, `service.name`; `term` for `source.ip`, `user.name`,
`event.outcome`, `file.id`; `simple_query_string` for `q` goes in `bool.must`. `size: 50`, `from: (page-1)*50`, `sort` as above, `track_total_hits: true`,
index pattern `security-logs-*` (`INDEX_PATTERN`). Elasticsearch client timeout raised to 30 s for the export only.

## New config keys (`config.py`, env-overridable)
`LOGS_DEFAULT_WINDOW_DAYS=30`, `LOGS_MAX_WINDOW_DAYS=90`, `LOGS_EXPORT_MAX_ROWS=10000`.

## Files (only these)
- `webapp/app/services/search.py` (new): parameter parsing/validation, query builder, search, detail, export rows, history save/list
- `webapp/app/routes/logs.py` (new): the 4 endpoints
- `webapp/app/__init__.py`: register the blueprint (two lines)
- `webapp/app/config.py`: the three keys
- `webapp/tests/test_search_params.py`, `webapp/tests/test_search_query.py`, `webapp/tests/test_logs_api.py` (new; small local fakes for ES and Mongo,
  to be merged into the shared `tests/fakes.py` once the reconciler PR is in)
- `docs/JOURNAL.md`: one entry (added together with the pending SCRUM-21/23 entries after the ingestion-fix PR is merged, to avoid a conflict)

Do **not** touch: `elk/`, `docker-compose.yml`, `compose/`, the upload and reconciler code, no new dependencies.

## Tests (fake ES records the request it receives; fake Mongo)
- params: every table row, valid and invalid; `WARNING`→`WARN`; comma lists; bad IP; date-only `to`; `from > to`; window over max; default window applied and echoed; page 0 / 201; unknown sort; unknown parameters ignored; `q` over 200 chars
- query builder: exact DSL for a full filter set and for no filters; sort mapping + tie-breaker; `from_` offset for page 3; only whitelisted fields appear; `q` never becomes `query_string`
- API: 200 shape and `window.defaulted`; ES down → 503; detail 200/404/malformed id; history saved for page 1 with `took_ms`/`hits`/filters, **not** saved for page 2 or export, Mongo down does not break the search; history list order and limit
- export: header row + rows in order; cap and both headers; `'` prefix for `=cmd`, `+1`, `-1`, `@SUM`; quotes and newlines in `message` are properly CSV-escaped; filters respected
- `ruff check webapp` clean, `make test` green

## Done when
- [ ] `GET /api/v1/logs` supports `q, level, service, from, to, page (50), sort` and returns the total hits
- [ ] only whitelisted filter fields; max window, deep-paging cap and export cap enforced
- [ ] `GET /api/v1/logs/export` returns CSV matching the filters
- [ ] each search (page 1) saved to Mongo `search_history` with user, query, filters, hits, took_ms
- [ ] tests above pass, `ruff` clean
- [ ] live evidence in the PR on the real index (~12k docs): (a) `level=ERROR` total equals a direct Elasticsearch `_count` for the same filter;
      (b) a `q` search and an `ip` filter return plausible hits; (c) page 2 differs from page 1 and respects `sort`; (d) the export row count equals
      `min(total, cap)` with the right headers; (e) the `search_history` document exists after a page-1 search and no new one after page 2;
      (f) `level=FOO`, a 120-day window and `page=201` each give a 400 with a clear message; (g) with Elasticsearch stopped the API answers 503
- [ ] PR opened against `develop` with the template filled; Jira SCRUM-24 commented with the PR link

## Out of scope
Search and results pages (SCRUM-30), Redis result cache `cache:search:<hash>` and rate limiting (SCRUM-33), per-user history and auth (SCRUM-32),
Swagger (SCRUM-34), the stats API (SCRUM-25), saved searches / dashboards (SCRUM-56).
