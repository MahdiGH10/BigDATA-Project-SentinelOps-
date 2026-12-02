# SCRUM-27 to 30 — Web interface: layout, overview, upload, search/results/history

Jira: SCRUM-27, SCRUM-28, SCRUM-29, SCRUM-30 (and the log-level part of SCRUM-20) · Requirement M3, M1, M4 (PDF p.7-10, p.21-22)
Source of the look: your wireframes, `03Conception_Interfaces_Architecture.pdf`, pages 2-6 and 17.

## Goal
The professor can open `http://localhost:8000` and do the whole mandatory path in the browser: see the overview, upload a log file with preview and progress,
follow it until it is really indexed, search and filter the events, open one, export CSV, and see the search history.

## Decisions (proposed: change anything before approving)
1. **Interface language: French**, as in your wireframes (Vue SOC, Importer, Explorer, Historique). Code, comments and API stay in English.
2. **Light theme from your wireframes:** navy top bar `#112a3d`, sidebar `#172d3b`, teal accent, page background `#f8fafb`, white cards. It replaces today's dark placeholder.
3. **Three pull requests, in order**, so each is reviewable: (A) layout + the small API additions + sample-data levels; (B) overview + upload; (C) search + results + history.
4. **DataTables** (the PDF names it) with jQuery for the two tables, in server-side mode. Everything else is plain JavaScript. All libraries from CDNs with pinned versions
   (Tailwind 3.4.10, Chart.js 4.4.4, jQuery 3.7.1, DataTables 2.1.8; all verified reachable). No build step.
5. **Small API additions the pages need** (details below). Nothing else in the backend changes.
6. **Only pages that exist appear in the menu.** Incidents, Live logs, Rules and Reports come with S4; the "Incidents" quick link of SCRUM-28 is shown disabled and labelled "S4".
   "Kibana" is a plain link to port 5601 until SCRUM-31.

## API additions (documented in OpenAPI, tested)
| change | why |
|---|---|
| `GET /api/v1/files` gains `from`, `to` (upload date, ISO-8601) and `sort` (`created_at`, `size_bytes`, `original_name`, `status`, `rows_total`; `-` = descending; default `-created_at`) | SCRUM-29 requires filtering by date and sorting; only status and pagination exist today |
| `GET /api/v1/logs` gains `record` (`true` by default; `false` = do not save to search history) | the overview's "latest logs", sorting and paging must not fill the history with non-searches; only the Search button records |
| `GET /api/v1/stats` gains `series.by_service` (top 50 service names with counts) | the service filter needs the list of services |

## Pages
**Layout (SCRUM-27)** — `base.html` used by every page: top bar with a dependency indicator ("ELK 4/4" from `/health`, colour by status), sidebar menu (collapses to a button on small screens),
breadcrumb, flash/notification area (success, error, warning; used both by Flask `flash` and by page scripts), footer (project, ITBS mini-projet, Scenario C, author, links to `/apidocs` and `/health`).
Custom **404 page** for browser requests; `/api/...` and non-HTML clients keep today's JSON error.

**Vue SOC `/` (SCRUM-28)** — four cards from `/api/v1/stats`: logs indexed, logs today, ERROR/CRITICAL, files received (`—` with an explanation if null). Chart.js: successes and failures per day
(`series.logs_per_day`), and a level distribution. Table of the 10 latest logs (`/api/v1/logs?record=false`). Quick links: Importer, Explorer, Incidents (disabled, S4). Refresh every 30 s (pausable).

**Importer `/upload` (SCRUM-29, M1)** — drag and drop plus file picker; type selector (Auto, CSV, JSONL, TXT); client-side checks of extension and size **before sending** (the server limit stays the authority);
"Prévisualiser" calls `/api/v1/files/validate` and shows the first 10 rows and warnings; "Importer" uploads with a real progress bar (`XMLHttpRequest` upload progress); then the row follows the real status
(`queued → processing → indexed / partial / failed`) by polling `GET /api/v1/files/{id}`. The page never says "success" before the status is `indexed`.
History table: name, date, size, status, log count (`rows_indexed` / `rows_total`, rejected rows shown), filter by status and date, sort, pagination, link "voir les logs" (search filtered by `file_id`).

**Explorer `/search` (SCRUM-30)** — free text; level (DEBUG, INFO, WARNING, ERROR, CRITICAL); service; date range with native calendar pickers (defaults to the last 30 days, maximum 90, stated on screen);
"Rechercher" and "Réinitialiser"; loading spinner; total count. Results: date/time, level (colour), service, message, actions; 50 per page; sort by date, level, service (level sorts alphabetically, as the index
does); paging stops at 10,000 results with a visible note. "Détails" opens a modal with every stored field; clicking an IP or user filters on it. "Export CSV" downloads the current filters.
The filters live in the URL, so a search can be bookmarked and reopened from the history.

**Historique `/history`** — the recent searches (`/api/v1/search-history`): date, text, filters, hits, duration, "relancer".

**States on every page:** loading, empty (with what to do next), API error (message + retry), partial data (the API's `warnings`).
**Responsive:** desktop (1920x1080), tablet, phone (cards stack, tables scroll horizontally, menu collapses). Keyboard-usable filters, buttons and modal (Escape closes).

## Security rule (mandatory)
Log content is attacker-controlled (user names, URLs, SQL-injection and script payloads). **Nothing from the API is ever inserted as HTML**: text nodes only, DataTables columns rendered through its text
renderer, no `innerHTML` with data. Proven by uploading a line containing `<img src=x onerror=...>` and `<script>` and seeing it displayed as text on overview, results and modal.

## Sample data levels (part of SCRUM-20)
Today `scripts/gen_logs.py` only produces INFO and WARN, so the ERROR/CRITICAL card would always read 0. Add: account lockout after repeated failures = `ERROR`, SQL-injection probe = `CRITICAL`,
and about 2 % `ERROR` "authentication backend timeout". Same seed gives the same data. The rest of SCRUM-20 (Faker, expected-incident files) is not in this brief.

## Files (only these)
- `webapp/app/templates/`: `base.html`, `overview.html` (replaces `index.html`), `upload.html`, `search.html`, `history.html`, `errors/404.html`
- `webapp/app/static/`: `css/app.css`, `js/common.js`, `js/overview.js`, `js/upload.js`, `js/search.js`, `js/history.js`
- `webapp/app/routes/pages.py`, `webapp/app/__init__.py` (404 handling)
- API additions: `services/uploads.py`, `routes/files.py`, `services/search.py`, `routes/logs.py`, `services/stats.py`, `openapi.py`, `docs/api/openapi.json`
- `scripts/gen_logs.py`; tests under `webapp/tests/` (and the shared fakes); `README.md` (pages, screenshots); `docs/screenshots/`
Do **not** touch: `elk/`, `docker-compose.yml`, `compose/`, the reconciler. No new Python dependencies.

## Tests and proof
- Python tests: every page returns 200 with the layout (menu, breadcrumb, footer); `/apidocs` unaffected; HTML 404 for browsers and JSON 404 for the API and non-HTML clients; the three API additions
  (valid, invalid, combined with existing filters; `record=false` saves nothing); `by_service`; static files referenced by templates exist; the generator emits all of INFO, WARN, ERROR, CRITICAL deterministically.
- `ruff` clean, OpenAPI drift tests green.
- There is no JavaScript test runner in the project; the pages are verified **in the browser** with screenshots at three widths and no console errors. This is stated in the PR, not hidden.

## Done when
- [ ] SCRUM-27: shared layout on every page; breadcrumb, notifications, footer, custom 404; no console errors
- [ ] SCRUM-28: four cards equal `/api/v1/stats`; trend chart; latest 10 logs; quick links
- [ ] SCRUM-29: drag and drop, type select, client-side checks, progress, 10-row preview, success/error messages; history with status/date filters, sort, pagination, log count
- [ ] SCRUM-30: all filters, spinner, reset; 50 per page, column sort, total; detail modal; CSV export; history page
- [ ] the injection test above passes
- [ ] desktop, tablet and phone screenshots in the PRs; upload of a freshly generated sample followed in the UI from preview to `indexed`
- [ ] each PR opened against `develop`, template filled, Jira commented

## Things to know before approving
- The search window is at most 90 days and defaults to 30. Sample data older than that is not shown by default: **generate fresh samples (`make seed`) shortly before the demo.**
- Authentication is not part of this brief (SCRUM-32): every page is open.

## Out of scope
Login and roles (SCRUM-32), Redis result cache and rate limiting (SCRUM-33), Kibana dashboards and the embedded Kibana page (SCRUM-31), incidents, alert rules, live tail, compliance report (S4/S5).
