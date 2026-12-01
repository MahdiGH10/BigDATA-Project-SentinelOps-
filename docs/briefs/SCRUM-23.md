# SCRUM-23 — Ingestion reconciler: update upload status from real ES counts

Jira: https://mgharbi031.atlassian.net/browse/SCRUM-23 · Sprint S2 Backend · Requirement M1 (PDF p.8) · ADR-4
Branch: `feat/SCRUM-23-reconciler` (from `develop`, **after PRs #1-#5 are merged**: it builds on the upload code of SCRUM-21)

## Goal
An upload is only ever called `indexed` because Elasticsearch really holds its documents. A background reconciler
compares, per upload, the number of rows the file contains (`rows_total`, recorded at upload) with the number of
documents ES holds for that `file.id`, and moves the Mongo status accordingly. "File moved" never means "indexed".

## Decisions (proposed: change anything before approving)
1. **Where it runs: its own small compose service `reconciler`** (same image as the webapp, command
   `python -m app.reconciler`). Not inside gunicorn (several workers would run it several times) and not waiting for the
   SCRUM-37 alert worker. When the worker exists it can call the same `run_once()`.
2. **Progress-based timeout, not a fixed deadline.** A big file takes minutes; a stuck one does not progress. An upload is
   declared `partial`/`failed` only when its ES count has not increased for `RECONCILE_STALL_S` (default 120 s).
3. **`partial`/`failed` self-heal:** they are re-checked for `RECONCILE_RECHECK_S` (default 1 h) after the stall verdict,
   so if Logstash was down and later reads the file, the upload becomes `indexed` by itself.
4. **More documents than rows** (e.g. `make reset` wiped the Logstash sincedb and files were read twice) is **not** `indexed`:
   it becomes `failed` with an explicit "possible duplicate ingestion" error.

## Status model (Mongo `uploads.status`)
```
validated ──(API moved the file)──► queued ──(first docs seen)──► processing ──► indexed
   │                                  │                              │
   └────────────── no progress for RECONCILE_STALL_S ────────────────┴──► partial (0 < docs < rows) / failed (0 docs)
                          partial / failed ──(late documents arrive, within RECHECK window)──► processing / indexed
```
Decision rule, evaluated per active upload with `n` = ES documents for its `file.id`, `rows_total` = expected rows:

| situation | new status | `error` |
|---|---|---|
| `n == rows_total` | `indexed` (sets `indexed_at` once) | null |
| `n > rows_total` | `failed` | "ES holds n documents for a file of rows_total rows (possible duplicate ingestion)" |
| `0 < n < rows_total`, progress seen within the stall window | `processing` | null |
| `0 < n < rows_total`, stalled | `partial` | "only n of rows_total rows indexed" |
| `n == 0`, within the stall window | unchanged (`validated` / `queued`) | null |
| `n == 0`, stalled | `failed` | "no document indexed within RECONCILE_STALL_S s (is Logstash running?)" |

"Stalled" = `now - progress_at > RECONCILE_STALL_S`, where `progress_at` is set whenever `n` increases and starts at
`queued_at` (or `created_at` if the API could not set `queued`). **ES unreachable is never a verdict**: if the count
query fails the pass is skipped and no status changes.

## Fields added to the `uploads` document
`rows_indexed` (= ES count for that `file.id`), `rows_rejected` (see below), `progress_at`, `indexed_at`, `reconciled_at`
(last pass that looked at it). Existing fields unchanged.
`rows_rejected` = documents of that `file.id` tagged `_jsonparsefailure`, `_grokparsefailure`, `_csvparsefailure` or
`_dateparsefailure`. They are indexed (so they count in `rows_indexed`) and an upload with rejected rows is still `indexed`
when every row made it to ES; the UI shows the rejected count.

## Reconciler behaviour
- Loop every `RECONCILE_INTERVAL_S` (default 5): select uploads in `validated`, `queued`, `processing`, plus `partial`/`failed`
  inside the recheck window; oldest first; at most `RECONCILE_BATCH` (default 200) per pass.
- **One ES request per pass:** `terms` query on `file.id` for the selected ids, `size: 0`, a `terms` aggregation on `file.id`
  (size = number of ids; counts are exact because the aggregation is restricted to exactly those terms) with a sub-aggregation
  filtering the reject tags. Index pattern `security-logs-*` (`INDEX_PATTERN`).
- Writes only what changed (idempotent: a second pass over unchanged data issues no update). Updates use a filter on the
  expected previous status so a concurrent writer cannot be overwritten.
- Never crashes: ES/Mongo errors are logged and the next pass retries. Clean exit on SIGTERM. `--once` runs a single pass (debugging, tests).
- Heartbeat: touches `/tmp/reconciler.heartbeat` after every completed loop; the compose healthcheck fails if it is older than 60 s.
- Runs inside `create_app().app_context()` to reuse config and clients (`extensions.py`).

## Race fix in the SCRUM-21 code (required)
`accept_upload` ends with `_set_status(file_id, "queued", ...)`. If the reconciler already moved the upload to `processing`,
that unconditional update would put it back to `queued`. Make that update conditional on the previous status being `validated`
(`update_one({"file_id": id, "status": "validated"}, ...)`).

## API
Existing `GET /api/v1/files` already returns whatever fields the document has, so the new fields appear with no change.
One small addition for the progress UI of SCRUM-29: **`GET /api/v1/files/<file_id>`** → 200 with the document, 404
`{error, detail}` for an unknown id or an id that is not 32 lowercase hex chars. (Easy to drop if you prefer.)

## Files (only these)
- `webapp/app/reconciler.py` (new): `decide()`, `run_once()`, `main()`
- `webapp/app/services/uploads.py`: conditional `queued` update, `get_upload(file_id)`
- `webapp/app/routes/files.py`: `GET /<file_id>`
- `webapp/app/config.py`: `RECONCILE_INTERVAL_S`, `RECONCILE_STALL_S`, `RECONCILE_RECHECK_S`, `RECONCILE_BATCH`
- `docker-compose.yml`: `reconciler` service (no published ports, `depends_on` ES + Mongo healthy, heartbeat healthcheck);
  `compose/staging.yml` and `compose/prod.yml`: add it to the memory-limit and log-rotation lists (256 MB)
- `webapp/tests/fakes.py` (new): move `FakeCollection`/`FakeCursor` out of `test_files_api.py` and extend them (shared by both suites);
  `webapp/tests/test_files_api.py`: import from `fakes`
- `webapp/tests/test_reconciler.py` (new); `docs/JOURNAL.md`: one entry

Do **not** touch: `elk/`, the index template, existing routes other than `files`, no new dependencies.

## Tests (fake ES + fake Mongo, injectable clock)
- `decide()` table: every row of the decision table, including exact boundaries (stall exactly at the limit), `validated` treated as `queued`
- `run_once()`: `queued` → `processing` → `indexed` over successive passes with growing counts; `rows_rejected` taken from the tagged aggregation;
  `progress_at` moves only when the count increases; 0 docs after the stall → `failed`; partial after the stall → `partial`;
  `partial` → `indexed` when late documents arrive; `partial`/`failed` older than the recheck window are not queried; second pass over unchanged data issues no writes;
  batch limit respected; `n > rows_total` → `failed` with the duplicate message
- ES down (exception) → no status changes and no crash; Mongo update error → logged, loop continues
- the conditional `queued` update does not overwrite `processing`
- API: `GET /api/v1/files/<id>` 200 / 404 (unknown id, malformed id)
- `ruff check webapp` clean, `make test` green, `docker compose config -q` and `make config-all` pass

## Done when
- [ ] status moves `validated/queued` → `processing` → `indexed` / `partial` / `failed` from real ES counts
- [ ] `rows_indexed` equals the ES count for that `file.id`; `rows_rejected` equals the parse-failure-tagged count
- [ ] an upload is never `indexed` merely because the file moved (proven with Logstash stopped)
- [ ] tests above pass, `ruff` clean
- [ ] live evidence pasted in the PR: (a) upload `auth_sample.csv`: status goes `queued` → `processing` → `indexed`, `rows_indexed` 2011, `rows_rejected` 0;
      (b) `auth_sample.jsonl` → `indexed`, `rows_indexed` 2012, `rows_rejected` 1; (c) `docker compose stop logstash`, upload, wait past a short
      `RECONCILE_STALL_S` (set to 20 for the demo) → `failed`; start Logstash → the same upload becomes `indexed`; (d) with ES stopped, no status changes and the reconciler stays up
- [ ] reconciler container healthy in `make ps`
- [ ] PR opened against `develop` with the template filled; Jira SCRUM-23 commented with the PR link

## Out of scope
Progress bar and upload list UI (SCRUM-29), alerting on failed uploads (S4), metrics, re-ingest/replay of a failed file and
retention (SCRUM-53), the alert worker (SCRUM-37).
