# SCRUM-21 — Upload API: validation, size limit, 10-row preview, atomic stage to watch folder

Jira: https://mgharbi031.atlassian.net/browse/SCRUM-21 · Sprint S2 Backend · Requirement M1 (PDF p.7-8, p.20)
Branch: `feat/SCRUM-21-upload-api` (from `develop`, after PRs #1-#3 are merged)

## Goal
A client can validate a log file (get a 10-row preview or a clear error), then submit it. The file is saved under a
random id, recorded in Mongo, and atomically moved into the folder Logstash watches (ADR-1). Backend only: no UI, no auth.

## Decisions (agreed)
1. Bad rows inside an otherwise valid file are **accepted** and reported as warnings. Logstash keeps and tags them
   (`_jsonparsefailure`, `_grokparsefailure`, `_invalid_ip`). A file is rejected only for structural problems (below).
2. **JSON Lines only** (`.jsonl`). A plain `.json` array is rejected with a clear message (the pipeline reads one object per line).

## Contracts

### Formats (derived from the filename extension)
| ext | format | watch subfolder | stored as |
|---|---|---|---|
| `.csv` | `csv` | `/data/watch/csv/` | `<file_id>.csv` |
| `.jsonl` | `jsonl` | `/data/watch/json/` | `<file_id>.jsonl` |
| `.txt` | `txt` | `/data/watch/txt/` | `<file_id>.txt` |

`file_id` = `uuid.uuid4().hex` (32 lowercase hex chars; the Logstash grok in `90-normalize.conf` requires exactly that).
The client filename is **never** used in a path; it is kept only as sanitized metadata (`werkzeug.utils.secure_filename`).
Optional form field `format`: if present it must match the extension, else 400.

### Structural validation (reject with 400 `{error, detail}`)
- extension not in the table above (message names the allowed ones; `.json` gets a "use JSON Lines" hint)
- empty file, invalid UTF-8, or NUL bytes (binary)
- **csv:** header must equal exactly `ts,level,service,host_name,action,outcome,src_ip,user,dst_port,url_path,msg`
  (same order); at least 1 data row
- **jsonl:** at least 1 line that is a JSON **object**
- **txt:** at least 1 line matching the pipeline format (`<ISO ts> <LEVEL> <service> <host> <action> <outcome> user=<u> ip=<ip> port=<n> path=<p> msg="<m>"`)
- larger than `MAX_UPLOAD_MB` → **413** (already produced by Flask `MAX_CONTENT_LENGTH` + the JSON error handler)

### Row-level warnings (accepted, reported)
- csv: row with a column count different from 11
- jsonl: line that is not valid JSON or not an object
- txt: line that does not match the format
Report `rows_total` (non-empty data lines, header excluded), `rows_invalid`, and at most the first **20** warnings as
`{line, problem}` (line numbers are 1-based, as in the file).

### Endpoints (all `multipart/form-data`, part name `file`)
**`POST /api/v1/files/validate`** → 200, nothing is stored
```json
{"filename":"auth.csv","format":"csv","size_bytes":123456,"rows_total":2011,"rows_invalid":0,
 "preview":[{"ts":"2026-11-21T23:45:54Z","level":"INFO", "...":"..."}],"warnings":[]}
```
`preview` = first 10 data rows: csv → objects keyed by header; jsonl → the parsed objects (invalid lines shown as
`{"_invalid_line": <n>, "raw": "<first 200 chars>"}`); txt → `{"line": <n>, "raw": "<line>"}`.

**`POST /api/v1/files`** → **202**
```json
{"id":"<file_id>","status":"queued","format":"csv","filename":"auth.csv","size_bytes":123456,
 "rows_total":2011,"rows_invalid":0,"warnings":[]}
```
Same validation as above. No upload with a structural error is ever stored or moved.

**`GET /api/v1/files?page=1&page_size=20&status=<s>`** → 200 `{items:[...uploads...], total, page, page_size}`,
newest first, `page_size` max 100, unknown `status` → 400. (Small read endpoint so uploads can be checked; the UI is SCRUM-29.)

Errors: JSON `{error, detail}` with 400 / 413 / 503 (Mongo or filesystem unavailable).

### Mongo collection `uploads` (one document per upload)
```json
{"file_id":"…32 hex…","original_name":"auth.csv","format":"csv","size_bytes":123456,"sha256":"…",
 "rows_total":2011,"rows_invalid":0,"status":"queued","error":null,
 "created_at":"ISO-8601 UTC","queued_at":"ISO-8601 UTC"}
```
Indexes (created lazily, idempotent): unique `file_id`; `created_at` descending; `status`.
`status` values used by this story: `validated` → `queued`, or `failed` (with `error`) if the move fails.
`indexed` / `partial` / `failed(indexing)` are set later by the reconciler (SCRUM-23) from real ES counts per `file.id`
(ADR-4). `rows_total` is the expected document count the reconciler will compare against.

### Save order (atomic, no orphans)
1. Stream the upload to `STAGING_DIR/<file_id>.<ext>` while computing SHA-256 and size (never read it all into memory).
2. Validate the staged file. On structural error: delete the staged file, return 400.
3. Insert the `uploads` document with `status: "validated"`.
4. `os.replace(staged, WATCH_DIR/<subfolder>/<file_id>.<ext>)` (same filesystem, so rename is atomic and Logstash never sees a partial file).
5. Update the document to `status: "queued"`, `queued_at`. If step 4 fails: set `failed` + `error`, return 503.

## Files (only these)
- `webapp/app/routes/files.py` (new): blueprint + 3 endpoints
- `webapp/app/services/__init__.py`, `webapp/app/services/validation.py` (new): pure validation/preview functions
- `webapp/app/services/uploads.py` (new): staging, atomic move, Mongo access
- `webapp/app/__init__.py`: register the blueprint (one line)
- `webapp/tests/test_validation.py`, `webapp/tests/test_files_api.py` (new)
- `docs/JOURNAL.md`: one entry

Do **not** touch: `elk/`, `docker-compose.yml`, `compose/`, existing routes, existing tests (except none needed).
No new dependencies. No new config keys (use `WATCH_DIR`, `STAGING_DIR`, `MAX_UPLOAD_MB`, `MONGO_*` already present).

## Tests (mock Mongo; use `tmp_path` for directories)
- validation: each format valid; csv wrong header / wrong order / header only; jsonl with a bad line (accepted, warning) /
  all bad lines (rejected) / JSON array file; txt valid + bad line; empty file; binary/NUL; invalid UTF-8; preview is capped at 10;
  warnings capped at 20
- API: validate returns preview and stores nothing; POST returns 202 with a 32-hex id; file lands in the right watch subfolder
  with that name and the staging copy is gone; Mongo document has the contract fields and `queued`; path-traversal filename
  (`../../etc/passwd.csv`) never escapes the folders; oversize → 413 JSON; bad extension → 400 JSON; `format` mismatch → 400;
  Mongo down → 503 and no file left in watch; move failure → document `failed`; GET pagination + status filter + bad status → 400
- `ruff check webapp` clean, `make test` green

## Done when
- [ ] `POST /api/v1/files/validate` returns the first 10 rows or a clear error
- [ ] content is checked (CSV columns, JSON syntax, TXT format), not only the extension; oversize → 413
- [ ] random 32-hex id, no path traversal, atomic move into the Logstash watch folder
- [ ] `POST /api/v1/files` returns 202 + id; metadata saved in Mongo `uploads`
- [ ] tests above pass, `ruff check` clean
- [ ] manual end-to-end: upload `data/samples/auth_sample.csv` through the API → `make count` rises by 2011 within ~30 s
      and ES docs carry the returned `file.id` (evidence pasted in the PR)
- [ ] PR opened against `develop` with the template filled; Jira SCRUM-21 commented with the PR link

## Out of scope
UI pages (SCRUM-29), auth/roles (SCRUM-32), rate limiting (SCRUM-33), the reconciler and final statuses (SCRUM-23),
duplicate-content policy and retention (SCRUM-53), Swagger (SCRUM-34).
