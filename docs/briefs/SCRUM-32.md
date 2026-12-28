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
