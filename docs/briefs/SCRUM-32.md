# SCRUM-32 · Sign-in and role checks

## Scope

Add Flask-Login sign-in and sign-out with Argon2 password hashes in MongoDB's existing users collection. Use the signed-in user's immutable ID to scope search history. Review access across the Flask UI, REST API, exports, and live event subscriptions. Keep the worker's service access independent of browser sessions.

Inventory current routes before implementation and confirm the role permissions in review. Auditors can read and export authorized data and cannot edit alert rules. Analysts can investigate incidents. Administrators manage alert rules. Enforce checks on the server and deny sensitive requests when identity or permissions are missing. Protect browser writes and sign-out against CSRF.

## Verification

- Correct credentials establish a session, invalid credentials fail, and sign-out ends the session.
- Anonymous requests cannot read protected data. An auditor's direct request to edit a rule is rejected even if it bypasses the UI.
- Two signed-in users cannot see each other's search history.
- Exports and live data enforce the same access rules as their corresponding pages.

## Incident workflow dependency

After this work, use the authenticated user ID to attribute acknowledgment, analyst notes, and resolution in SCRUM-41. Test concurrent status changes and record actor and timestamp with the incident update so an audit entry cannot be lost after a successful change.

## Route inventory and role permissions (to confirm in review)

Every endpoint is listed in `webapp/app/access.py` (`ENDPOINT_RULES`). The check runs before every request and **denies by default**:
an endpoint with no rule answers 403 even to an administrator, and a test fails when a route is added without one. A snapshot test pins
the whole table, so changing who can do what is always a deliberate edit.

| Endpoint | Needs |
|---|---|
| `GET /` (SOC overview), `GET /api/v1/stats` | `stats:read` |
| `GET /search`, `GET /api/v1/logs`, `GET /api/v1/logs/{id}` | `logs:read` |
| `GET /api/v1/logs/export` | `logs:export` |
| `GET /history`, `GET /api/v1/search-history` | `history:read` (always the caller's own searches) |
| `GET /upload`, `GET /api/v1/files`, `GET /api/v1/files/{id}` | `uploads:read` |
| `POST /api/v1/files/validate`, `POST /api/v1/files` | `uploads:write` |
| `GET /incidents`, `GET /incidents/{id}` | `incidents:read` |
| `GET /kibana` | `kibana:view` |
| `POST /logout`, `POST /api/v1/auth/logout` | any signed-in user |
| `/login`, `/api/v1/auth/session`, `/api/v1/auth/login`, `/health`, `/apidocs`, `/api/openapi.json`, static files | public (no log data) |

| Permission | admin | analyst | auditor |
|---|:-:|:-:|:-:|
| `stats:read`, `logs:read`, `logs:export`, `history:read`, `uploads:read`, `incidents:read`, `rules:read`, `kibana:view` | ✔ | ✔ | ✔ |
| `uploads:write` (import files) | ✔ | ✔ | ✘ |
| `incidents:write` (acknowledge, note, resolve: SCRUM-41) | ✔ | ✔ | ✘ |
| `rules:write` (edit alert rules) | ✔ | ✘ | ✘ |

**Decisions to confirm.** The brief fixes auditor, analyst and administrator only in outline; these are my readings of it:
1. An analyst can export logs, not only read them. An analyst can import files; an auditor cannot (read-only).
2. `incidents:write` and `rules:write` exist in the table but no route uses them yet: the incident inbox is still read-only and there
   are no alert-rule routes. They are the permissions SCRUM-41 and the alert-rule API must demand. The "auditor cannot edit a rule"
   check is proven today on a probe route that demands `rules:write`.
3. "Live event subscriptions": there are none (no Flask-SocketIO in the code). A test fails if `flask_socketio` is ever imported, as a
   reminder that its connect handler must run this same check.
4. Search history entries written before sign-in existed have no owner and are visible to nobody. They are not migrated.

## How it works

- Accounts live in the existing `users` collection: `{_id (the immutable user ID), username, password_hash (Argon2id), role, active}`.
  There is no sign-up. An operator runs `flask --app app:create_app users create|set-password|set-role|deactivate|activate|list`;
  the password comes from a hidden prompt or stdin, never an argument.
- Flask-Login keeps a signed 8-hour session cookie (`HttpOnly`, `SameSite=Lax`, `Secure` with `SESSION_COOKIE_SECURE=1`). The account is
  re-read from MongoDB on each request, so deactivating a user or changing a role takes effect at once.
- Every POST, sign-in and sign-out included, must carry the session's CSRF token (`X-CSRF-Token` header, or the form field on the
  HTML forms). Sign-in starts a fresh session and a new token. Scripts call `GET /api/v1/auth/session` for a token, then
  `POST /api/v1/auth/login`.
- Failed sign-ins all look the same (unknown user, wrong password, disabled account) and cost the same time. Passwords never reach logs.
- Outside `APP_ENV=dev` the app refuses to start with a placeholder or short `FLASK_SECRET_KEY`.
- The worker and the reconciler do not use browser sessions and are unchanged.

## Known limits (not in this brief)

- **No rate limiting or lockout on sign-in yet** (SCRUM-33). Argon2 slows guessing but does not stop it.
- **Kibana on port 5601 and the data services are not behind this sign-in.** The `/kibana` page is protected; the Kibana port itself is
  open to whoever can reach it. Elasticsearch security is off in this stack.
- Sessions are signed cookies, not Redis sessions (`session:<id>`), so a stolen cookie works until it expires or the account is
  deactivated. Server-side session revocation is follow-up work.
- Uploads do not yet record who made them.
- Anything else that calls the API or `/kibana` must now sign in: the integration test, the Newman collection and the Kafka recovery
  check are updated here. The scripts on open PRs #33, #39 and #41 will need the same login before they merge.
