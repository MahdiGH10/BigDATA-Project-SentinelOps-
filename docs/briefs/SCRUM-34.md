# SCRUM-34 — Swagger / OpenAPI docs for API v1

Jira: https://mgharbi031.atlassian.net/browse/SCRUM-34 · Branch: `feat/SCRUM-34-swagger` (from `develop`)
Approach approved by Mahdi on 2026-12-02 ("Swagger first"); recorded here so the work has its brief.

## Scope
- OpenAPI 3.0 description written in `webapp/app/openapi.py`; enums and limits imported from the code that enforces them.
  No new runtime dependency.
- Swagger UI (pinned `swagger-ui-dist`, CDN, `validatorUrl: null`) at `/apidocs` (the Jira path); `/api/docs` redirects there.
  The document is served at `/api/openapi.json` and exported to `docs/api/openapi.json`.
- README: endpoint table and how to open the docs.
- Tests fail when a route, method or search parameter is missing from the document, or the exported file is stale.

## Honest limit
Jira asks for 401/403/429 and authentication to be documented. None of them exists yet (SCRUM-32, SCRUM-33), so the document states
that instead of listing responses the API cannot produce. Those lines get added by the stories that introduce them.

## Not counted yet
Whether Swagger counts as an intermediate module is the teacher's decision (SCRUM-51).

## Done when
- [ ] every `/api/v1` route and `/health` documented with examples, error responses and pagination
- [ ] `/apidocs` renders and "Try it out" works; schema exported; README updated
- [ ] tests pass, `ruff` clean, the document passes an OpenAPI validator, live responses match the documented schemas
