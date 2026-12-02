# SCRUM-26 — pytest unit + integration test: CSV upload -> ES within 10 s (+ lint in CI, Postman collection)

Jira: https://mgharbi031.atlassian.net/browse/SCRUM-26 · Sprint S2 Backend · Requirement M1 / M2 (PDF p.20-21)
Branch: `feat/SCRUM-26-tests-ci` (from `develop` **after PRs #1-#12 are merged**: the integration test and the Postman collection exercise the upload, reconciler, search and stats code)

## Goal
Prove the pipeline end to end and keep it proven: an automated test uploads a CSV through the API and finds its documents in Elasticsearch within 10 s,
with the Mongo metadata present; GitHub Actions runs lint, unit tests with coverage and that integration test on every pull request; the API ships with a
tested Postman collection. The unit tests for the validators and the query builder already exist (SCRUM-21 and SCRUM-24); this story measures, completes and wires them.

## Measurements behind this brief (done on your stack, 2026-12-01)
- **Combined suite:** a throwaway merge of every open branch gives **212 tests passing, 96 % coverage** (lowest: `extensions.py` 47 %) and a clean `ruff` (0.17.6).
  The only merge conflicts are mechanical: `config.py` (several PRs add settings at the same place), `routes/health.py` (#3 vs #12), `__init__.py` (one blueprint each).
- **The 10 s target does not hold today.** A 100-row CSV handed to the watch folder became searchable after **4.3, 11.8, 24.1 and 14.6 s**: Logstash's file input looks for new
  files only every `discover_interval` = 15 s by default. With `discover_interval => 1` on the three file inputs, 8 runs gave **3.2 to 8.1 s (median 4.7 s)**, the slowest being the first run
  after a Logstash restart. So this story must include that one-line pipeline change, or the acceptance criterion can never pass.

## Decisions (proposed: change anything before approving)
1. **Base.** Start after #1-#12 are merged. If you would rather not wait, I can first prepare one integration branch that resolves the mechanical conflicts above and base this story on it.
2. **The integration test uses only the public API** (port 8000): upload with `POST /api/v1/files`, find the documents with `GET /api/v1/logs?file_id=<id>`, read the Mongo metadata through
   `GET /api/v1/files/<id>`. Elasticsearch and MongoDB are not published (ADR-6) and stay that way; the test needs no extra ports or drivers.
3. **`discover_interval => 1`** in `01-csv.conf`, `02-json.conf`, `03-txt.conf` (the only change under `elk/`).
4. **Integration test is opt-in locally, always on in CI.** Marker `integration`, excluded from a plain `pytest` run (so `make test` stays fast and needs no stack);
   it runs when `INTEGRATION_BASE_URL` is set (the CI job sets it; locally `make test-integration`).
5. **CI = four jobs** on every pull request and push to `main`/`develop`/`staging`: `lint` (ruff, version pinned), `test` (unit tests + coverage gate), `compose` (config validation of the three environments),
   `integration` (brings the stack up without Kibana, runs the integration test and the Postman collection, uploads logs on failure, always tears down).
6. **Coverage gate 85 %** (measured 96 %; the PDF asks for more than 70 %), HTML report uploaded as a CI artifact.
7. **Postman collection run by Newman in CI**, so the exported file is proven valid rather than just committed.
8. **Debts from earlier PRs are paid here** (they were deferred only because they would have conflicted): the `docs/JOURNAL.md` entries for SCRUM-19, 21, 23, 24, 25 and 26; the reconciler in
   `compose/staging.yml` and `compose/prod.yml`; the duplicated test fakes (`search_fakes.py`, local fakes in `test_files_api.py`) merged into the shared `tests/fakes.py`.

9. **Readiness no longer depends on the Logstash monitoring API** (amended 2026-12-02, after everything was merged). Logstash 8.15.3's API on port 9600 can be
   **unresponsive for several minutes after startup**: it accepts connections and returns nothing, while ingestion keeps working. Observed on this machine: about 5 and 8 minutes
   before recovering by itself; one instance was still unresponsive after about 25 minutes, when it was restarted. (A first version of this note said a broken instance never
   recovers: that was wrong.) Not caused by `discover_interval`, the data volume or system limits. Therefore:
   - the Docker healthcheck of Logstash is a **TCP check of the stream input** (`localhost:5044`), so `docker compose up --wait` (CI) and `docker compose ps` no longer depend on the API;
   - `/health` tries the API first and, if it fails, falls back to the same port: reachable => Logstash `degraded` ("monitoring API unresponsive; stream input accepting connections"), unreachable => `down`;
     it never reports a false `up` (pipelines cannot be verified) nor a false `down` (ingestion works);
   - the **functional** proof that file ingestion works is the integration test's warm-up upload below; if a tiny file is not indexed within 120 s the job fails with a clear message.
   Whether to also upgrade Logstash is decided separately, from a measurement (baseline versus candidate versions), not assumed.

## Integration test
`webapp/tests/integration/` (`conftest.py`, `test_upload_to_es.py`). Base URL from `INTEGRATION_BASE_URL` (default `http://localhost:8000`); standard library HTTP client only.
- **Session fixture (not timed):** wait until `/health` reports `healthy` (all four dependencies up, up to 120 s), then upload and fully index one tiny warm-up file so JVM, GeoIP and pipeline start-up
  costs are not charged to the timed tests.
- **Parametrised over the three formats** (csv, jsonl, txt). Each builds a file of **100 valid rows plus, for jsonl and txt, 1 deliberately malformed line**, with timestamps = now minus *i* minutes
  (inside the default 30-day search window) and private IPs (no GeoIP cost). Names/users carry a unique per-run marker, so runs never interfere.
- **Assertions:**
  1. `POST /api/v1/files` -> 202, `status: queued`, 32-hex `id`, `rows_total` = 100 (csv) or 101 (jsonl/txt), `rows_invalid` = 0 or 1.
  2. **Timed:** polling `GET /api/v1/logs?file_id=<id>` every 0.5 s, `total` equals `rows_total` **within 10 s of the 202** (`INTEGRATION_INGEST_TIMEOUT_S`, default 10). The measured time is printed.
  3. Documents are real: the first page has the expected `file.id`, `service.name`, a parseable `@timestamp`; for jsonl/txt exactly one document is tagged with the parse failure.
  4. **Mongo metadata present** (via `GET /api/v1/files/<id>`): `file_id`, `original_name`, `format`, `size_bytes` = the bytes sent, `sha256` = the SHA-256 of those bytes, `rows_total`, `created_at`, `queued_at`.
  5. **Reconciler end to end** (separate, looser deadline of 30 s): `status` becomes `indexed` with `rows_indexed` = `rows_total` and `rows_rejected` = 0 (csv) or 1 (jsonl/txt).
- **Negative case:** a CSV with the wrong header -> 400 and `GET /api/v1/logs?file_id=...` finds nothing.
- Test data stays in the stack's Elasticsearch (unique markers); CI stacks are ephemeral. Documented in the test module.

## CI (`.github/workflows/ci.yml`)
Triggers: `pull_request` (any base) and `push` to `main`, `develop`, `staging`. Concurrency group per ref, cancelling superseded runs.
- **lint:** Python 3.12, `pip install ruff==0.17.6`, `ruff check webapp`.
- **test:** `pip install -r webapp/requirements-dev.txt`, `pytest --cov=app --cov-report=term-missing --cov-report=html --cov-fail-under=85` in `webapp/`; HTML report uploaded as an artifact.
- **compose:** `make config-all` (dev, staging, prod).
- **integration** (`timeout-minutes: 25`): `cp .env.example .env`, `docker compose up -d --build --wait elasticsearch logstash mongodb redis webapp reconciler` (no Kibana: saves memory and a minute),
  (`--wait` relies on the Logstash TCP healthcheck, decision 9), then `pytest -m integration` with `INTEGRATION_BASE_URL=http://localhost:8000`, then `npx newman run docs/api/sentinelops.postman_collection.json ...`; on failure `docker compose logs` is uploaded as an artifact;
  `docker compose down -v` always runs.
- README badge for the CI status.
Dev dependencies live in **`webapp/requirements-dev.txt`** (`-r requirements.txt`, `pytest-cov`, `ruff==0.17.6`); the production image still installs only `requirements.txt`.

## Postman collection (`docs/api/`)
- `sentinelops.postman_collection.json` (Collection v2.1), `sentinelops.local.postman_environment.json` (`base_url` = `http://localhost:8000`), `fixtures/sample.csv` (10 valid rows, the file the upload request sends).
- Folders and requests, each with `pm.test` assertions on status code and body shape: **Health** (`GET /health`); **Files** (validate, upload and store `file_id`, get one, list); **Logs** (search, search with filters,
  detail using an id taken from the search, export CSV); **Stats** (`GET /api/v1/stats`); **Search history** (`GET /api/v1/search-history`). Requests run in order and share `file_id` / `log_id` through collection variables.
- `docs/api/README.md`: how to import it in Postman and how to run it with Newman.

## Other changes
- `elk/logstash/pipeline/01-csv.conf`, `02-json.conf`, `03-txt.conf`: `discover_interval => 1`.
- `webapp/pytest.ini`: register the `integration` marker, default `-m "not integration"`. `Makefile`: `test` unchanged, new `test-integration` and `test-cov`.
- `docs/JOURNAL.md`: one entry per story listed in decision 8. `compose/staging.yml`, `compose/prod.yml`: reconciler limits and log rotation (256 MB).
- No application code changes.

## Files (only these)
`.github/workflows/ci.yml`, `README.md` (badge), `Makefile`, `webapp/pytest.ini`, `webapp/requirements-dev.txt`, `webapp/tests/integration/*`, `webapp/tests/fakes.py` (+ removal of the duplicates),
`webapp/tests/test_files_api.py` and `test_logs_api.py` (import the shared fakes), `docs/api/*`, `docs/JOURNAL.md`, `compose/staging.yml`, `compose/prod.yml`, the three Logstash pipeline files.
Do **not** touch: application code under `webapp/app/`, the index template, `docker-compose.yml`.

## Done when
- [ ] unit tests cover the validators and the query builder; `pytest --cov` passes with the 85 % gate
- [ ] integration test: upload CSV -> documents searchable in Elasticsearch within 10 s, Mongo metadata present (csv, jsonl and txt)
- [ ] GitHub Actions runs lint, tests with coverage, compose validation and the integration test on every pull request, all green on this PR
- [ ] Postman collection exported to `docs/api/` and run successfully with Newman (locally and in CI)
- [ ] live evidence in the PR: (a) the measured timings before and after `discover_interval => 1`, and the integration test's printed times for the three formats (all at most 10 s);
      (b) the coverage figure and the HTML artifact; (c) the four CI jobs green with their run link; (d) the Newman summary (requests, assertions, 0 failures);
      (e) a deliberate break (a wrong header, a ruff violation) shown failing the right job, then reverted
- [ ] the deferred items of decision 8 are done and listed in the PR
- [ ] PR opened against `develop` with the template filled; Jira SCRUM-26 commented with the PR link

## Risks
- **Logstash monitoring API is unreliable** (decision 9): handled by the TCP healthcheck, the `/health` fallback and the warm-up upload; the integration test must never read the Logstash API.
- **Flakiness of the 10 s limit on a cold CI runner.** Mitigation: warm-up file, `discover_interval => 1`, timing starts at the 202. If CI still shows slow runs, I report the measured distribution before changing
  anything; the limit itself is the acceptance criterion and is not silently loosened (`INTEGRATION_INGEST_TIMEOUT_S` exists for diagnosis only).
- **CI duration:** about 6-9 min for the integration job (image pulls dominate); acceptable for a pull-request check.

## Out of scope
Load and stress tests (Locust, module K), SonarQube, image push and deployment (CD), multi-browser tests, Kibana in CI.
