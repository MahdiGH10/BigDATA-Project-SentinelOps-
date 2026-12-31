# SCRUM-33 · Redis integration

## 2A · Authenticated search cache

Scope: webapp/app/routes/logs.py, webapp/app/services/search.py, webapp/tests/fakes.py
and webapp/tests/test_search_cache.py. Keep the existing 30-second stats cache.
Sessions and rate limiting require separate implementation briefs.

Cache successful GET /api/v1/logs responses for 60 seconds in Redis under
cache:search:<hash>. Hash canonical JSON containing the authenticated user ID,
role, validated Elasticsearch request (including index, filters, exact time
bounds, sort, offset and page size) and window_defaulted. Exclude record.
Preserve the requested time range. A moving default window can miss when its
bounds change. Do not round timestamps to manufacture hits.

Log hits and misses without raw queries or credentials. Redis errors and
invalid cached data fall back to Elasticsearch. Never cache backend errors,
timed-out searches or responses with failed shards. Keep history recording
in the route, including on hits, with the existing page and record conditions.
Leave exports and detail lookups outside this cache.

## Done when

- [ ] Identical requests reuse the result within 60 seconds and expire afterward.
- [ ] Different users, roles, filters, windows, sorts and pages remain isolated.
- [ ] Hits preserve history behavior and the response contract.
- [ ] Redis read/write failures and corrupt entries allow search to continue.
- [ ] Failed and partial searches bypass caching. Logs omit search content.
- [ ] Run focused tests, make test and docker compose config -q.

## Remaining Jira scope

2B: Redis sessions with an eight-hour TTL. 2C: per-IP and per-route rate
limits returning HTTP 429 on bursts. Keep SCRUM-33 open until all three pass.
