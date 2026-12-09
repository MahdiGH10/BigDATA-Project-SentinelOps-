# SCRUM-48 · Monthly compliance report

Generate a monthly UTC report from Elasticsearch and MongoDB. Include successful
and failed authentications, sensitive-resource accesses, administrative actions
and incidents by severity. Use a closed-open UTC month range. Output aggregate
counts only. A dependency error must fail the report.

The first entry point is a Flask CLI command for operators. It reuses the app's
database clients and requires access to the application container. Adding a
browser export requires authenticated auditor access under SCRUM-32.

Scope: Flask CLI registration, report aggregation, focused tests and this brief.
Run with `docker compose exec -T webapp flask --app app compliance-report 2026-12`.
