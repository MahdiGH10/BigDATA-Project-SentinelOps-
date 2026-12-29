"""Who may do what (SCRUM-32).

One place holds the whole policy so it can be reviewed at a glance:
  - ROLE_PERMISSIONS: what each role may do;
  - ENDPOINT_RULES: the permission every Flask endpoint demands (or PUBLIC / AUTHENTICATED).

The check itself lives in `auth.enforce_access`, a before_request hook that DENIES BY DEFAULT: an endpoint that is not
listed here answers 403 even to an administrator, and a test fails, so a new route can never be exposed by forgetting it.
"""
from __future__ import annotations

ADMIN, ANALYST, AUDITOR = "admin", "analyst", "auditor"
ROLES = (ADMIN, ANALYST, AUDITOR)

# Permissions are "<resource>:<action>". Alert-rule routes do not exist yet: `rules:write` is the permission they must demand.
ALL_PERMISSIONS = frozenset({
    "stats:read",
    "logs:read", "logs:export",
    "uploads:read", "uploads:write",
    "incidents:read", "incidents:write",
    "history:read",           # always the signed-in user's own searches, whatever the role
    "rules:read", "rules:write",
    "kibana:view",
    "alerts:read",            # alert health, statistics and notification history
    "alerts:test",            # send a test notification (it really reaches the configured channel)
    "ml:read",                # the ML monitoring page and its data (the model creates no alert)
    "reports:read",           # report page, figures preview and generation history
    "reports:generate",       # produce a PDF report (recorded in the audit trail)
})

ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    # Manages alert rules and everything an analyst can do.
    ADMIN: ALL_PERMISSIONS,
    # Investigates: reads and exports logs, imports files, works incidents. Reads rules, cannot change them.
    ANALYST: frozenset({
        "stats:read", "logs:read", "logs:export", "uploads:read", "uploads:write",
        "incidents:read", "incidents:write", "history:read", "rules:read", "kibana:view", "alerts:read", "ml:read", "reports:read", "reports:generate",
    }),
    # Reads and exports authorised data for compliance. Changes nothing: no import, no incident update, no rule edit.
    AUDITOR: frozenset({
        "stats:read", "logs:read", "logs:export", "uploads:read",
        "incidents:read", "history:read", "rules:read", "kibana:view", "alerts:read", "ml:read", "reports:read", "reports:generate",
    }),
}

PUBLIC = "public"                # no sign-in needed (it exposes no data)
AUTHENTICATED = "authenticated"  # any signed-in user, whatever the role

ENDPOINT_RULES: dict[str, str] = {
    # HTML pages
    "pages.index": "stats:read",
    "pages.upload": "uploads:read",
    "pages.search": "logs:read",
    "pages.search_history": "history:read",
    "pages.kibana": "kibana:view",
    "pages.incidents": "incidents:read",
    "pages.investigation": "incidents:read",
    # REST API
    "files.validate": "uploads:write",
    "files.create": "uploads:write",
    "files.list_files": "uploads:read",
    "files.get_file": "uploads:read",
    "logs.search_logs": "logs:read",
    "logs.get_one": "logs:read",
    "logs.export_logs": "logs:export",
    "logs.search_history": "history:read",
    "stats.stats": "stats:read",
    "reports.reports_page": "reports:read",
    "reports.generate": "reports:generate",
    "reports.monthly": "reports:generate",
    "reports.preview": "reports:read",
    "reports.history": "reports:read",
    "ml.ml_page": "ml:read",
    "ml.overview": "ml:read",
    "ml.window": "ml:read",
    "alerts.alerts_page": "alerts:read",
    "alerts.health": "alerts:read",
    "alerts.stats": "alerts:read",
    "alerts.notifications": "alerts:read",
    "alerts.notification": "alerts:read",
    "alerts.notification_test": "alerts:test",
    "alerts.incident_list": "incidents:read",
    "alerts.incident_get": "incidents:read",
    "alerts.incident_acknowledge": "incidents:write",
    "alerts.incident_resolve": "incidents:write",
    "alerts.incident_comment": "incidents:write",
    # Sign-in and sign-out
    "auth.login_page": PUBLIC,
    "auth.login_submit": PUBLIC,
    "auth.logout": AUTHENTICATED,
    "auth.api_session": PUBLIC,
    "auth.api_login": PUBLIC,
    "auth.api_logout": AUTHENTICATED,
    # Documentation, health and static files carry no log data
    "docs.swagger_ui": PUBLIC,
    "docs.docs_alias": PUBLIC,
    "docs.openapi_document": PUBLIC,
    "health.health": PUBLIC,
    "static": PUBLIC,
}


def permissions_for(role: str | None) -> frozenset[str]:
    return ROLE_PERMISSIONS.get(role or "", frozenset())


def allows(role: str | None, permission: str) -> bool:
    return permission in permissions_for(role)


def rule_for(endpoint: str | None) -> str | None:
    """The permission an endpoint demands, PUBLIC, AUTHENTICATED, or None when nobody classified it (=> denied)."""
    return ENDPOINT_RULES.get(endpoint or "")
