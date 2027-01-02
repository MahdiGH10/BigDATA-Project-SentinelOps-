# SCRUM-33 · 2B Redis sessions

Store Flask-Login and CSRF state in Redis under session:<id>. The cookie holds
only a random opaque ID. Preserve the existing cookie flags and fixed eight-hour
lifetime from sign-in. Rotate the ID at login, delete it at logout and reject
expired or revoked IDs. A concurrent request must not recreate a revoked session.
Keep account checks and CSRF enforcement. Fail closed on Redis errors, returning
503 for session-dependent requests. Keep public health checks available.

Scope: this brief, webapp/app/{__init__,auth,config,sessions}.py,
webapp/tests/{conftest,test_sessions,test_pages}.py. Rate limiting follows separately.

## Done when

- [ ] Verify login rotation, logout replay, expiration and non-sliding TTL.
- [ ] Verify session access across app instances and failure behavior.
- [ ] Run the web suite, Compose validation and a disposable Redis check.
