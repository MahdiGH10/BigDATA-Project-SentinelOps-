"""Sign-in, sessions, CSRF and the access check applied to every request (SCRUM-32).

Flow of `enforce_access` (a before_request hook):
  1. the endpoint's rule comes from access.ENDPOINT_RULES; an endpoint nobody classified is refused (deny by default);
  2. PUBLIC endpoints skip the identity check; everything else needs a signed-in user whose role holds the permission:
     no identity => 401 (JSON) or a redirect to /login (HTML pages); missing permission => 403;
  3. unsafe methods (POST/PUT/PATCH/DELETE) must carry the session's CSRF token, login and logout included.
The identity is re-read from MongoDB on every request, so deactivating an account or changing its role applies at once.
"""
from __future__ import annotations

import hmac
import logging
import secrets
from urllib.parse import quote

from flask import Flask, Response, g, jsonify, redirect, render_template, request, session, url_for
from flask_login import LoginManager, UserMixin, current_user, login_user, logout_user
from redis.exceptions import RedisError

from . import access, users
from .users import UsersUnavailable

log = logging.getLogger(__name__)

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
CSRF_HEADER = "X-CSRF-Token"
CSRF_FIELD = "csrf_token"

login_manager = LoginManager()


class User(UserMixin):
    """A signed-in person. `id` is the immutable MongoDB _id as a string: it is what scopes search history."""

    def __init__(self, doc: dict) -> None:
        self.id = str(doc["_id"])
        self.username: str = doc["username"]
        self.role: str = doc["role"]

    def can(self, permission: str) -> bool:
        return access.allows(self.role, permission)

    def public(self) -> dict:
        return {"id": self.id, "username": self.username, "role": self.role,
                "permissions": sorted(access.permissions_for(self.role))}


def _usable(doc: dict | None) -> bool:
    return bool(doc) and doc.get("active") is True and doc.get("role") in access.ROLES and "username" in doc


@login_manager.user_loader
def load_user(user_id: str) -> User | None:
    try:
        doc = users.find_by_id(user_id)
    except UsersUnavailable:
        g.auth_unavailable = True  # enforce_access turns this into a 503 instead of pretending nobody is signed in
        return None
    return User(doc) if _usable(doc) else None


def authenticate(username: object, password: object) -> User | None:
    """The account when the credentials are right and the account is usable, else None (one answer for every failure)."""
    if not isinstance(password, str) or not password or len(password) > users.MAX_PASSWORD_LEN:
        users.burn_equivalent_time("x")
        return None
    try:
        name = users.normalize_username(username)
    except users.UserError:
        users.burn_equivalent_time(password)
        return None
    doc = users.find_by_username(name)  # may raise UsersUnavailable
    if doc is None:
        users.burn_equivalent_time(password)
        return None
    if not users.verify_password(doc.get("password_hash", ""), password) or not _usable(doc):
        return None
    users.upgrade_hash_if_needed(str(doc["_id"]), doc["password_hash"], password)
    return User(doc)


# ---- CSRF ---------------------------------------------------------------------------------------------------
def csrf_token() -> str:
    token = session.get("csrf_token")
    if not token:
        token = session["csrf_token"] = secrets.token_urlsafe(32)
    return token


def _csrf_valid() -> bool:
    expected = session.get("csrf_token")
    sent = request.headers.get(CSRF_HEADER)
    if sent is None and request.mimetype == "application/x-www-form-urlencoded":
        sent = request.form.get(CSRF_FIELD)  # multipart uploads must use the header: never parse a large body for this
    if not expected or not sent:
        return False
    return hmac.compare_digest(expected.encode(), sent.encode())


def sign_in(user: User) -> str:
    """Start a fresh session (no fixation) for the user and return the new CSRF token."""
    session.revoke()
    login_user(user, remember=False)
    session.permanent = True
    return csrf_token()


def sign_out() -> None:
    logout_user()
    session.revoke()


# ---- redirects ----------------------------------------------------------------------------------------------
def safe_next(target: str | None) -> str | None:
    """Only a path on this site: never an absolute URL, a scheme-relative '//host', a backslash trick, or control characters
    (browsers drop tabs and newlines inside a URL, so '/<TAB>/evil.example' would become '//evil.example')."""
    if not target or len(target) > 512 or not target.startswith("/") or target.startswith("//") or "\\" in target:
        return None
    if any(ord(char) < 32 or ord(char) == 127 for char in target):
        return None
    return target


def _wants_html() -> bool:
    if request.path.startswith("/api/") or request.path == "/health":
        return False
    accept = request.accept_mimetypes
    return accept["text/html"] > accept["application/json"]


def _json_error(status: int, name: str, detail: str) -> Response:
    response = jsonify(error=name, detail=detail)
    response.status_code = status
    return response


def _unauthenticated() -> Response:
    if _wants_html() and request.method in ("GET", "HEAD"):
        target = request.path + (f"?{request.query_string.decode(errors='replace')}" if request.query_string else "")
        nxt = safe_next(target)
        return redirect(url_for("auth.login_page") + (f"?next={quote(nxt, safe='/')}" if nxt and nxt != "/" else ""))
    return _json_error(401, "Unauthorized", "Sign in required")


_FRENCH = {
    "Your role does not allow this action": "Votre rôle ne permet pas cette action",
    "CSRF token missing or invalid": "Session expirée ou jeton de sécurité invalide : rechargez la page",
    "This resource has no access rule": "Cette ressource n’a pas de règle d’accès",
}


def _forbidden(detail: str) -> Response:
    if _wants_html():
        return Response(render_template("errors/403.html", detail=_FRENCH.get(detail, detail)), status=403)
    return _json_error(403, "Forbidden", detail)


def enforce_access() -> Response | None:
    endpoint = request.endpoint
    if endpoint is None:
        return None  # no such route: the 404 handler answers
    rule = access.rule_for(endpoint)
    if rule is None:
        log.error("endpoint %s has no access rule: refused", endpoint)
        return _forbidden("This resource has no access rule")
    if rule != access.PUBLIC:
        if not current_user.is_authenticated:
            if g.get("auth_unavailable"):
                return _json_error(503, "Service Unavailable", "Sign-in service unavailable")
            return _unauthenticated()
        if rule != access.AUTHENTICATED and not current_user.can(rule):
            log.warning("access denied: user=%s role=%s needs %s on %s", current_user.id, current_user.role, rule, endpoint)
            return _forbidden("Your role does not allow this action")
    if request.method not in SAFE_METHODS and not _csrf_valid():
        return _forbidden("CSRF token missing or invalid")
    return None


def no_store(response: Response) -> Response:
    """Pages and data of a signed-in user must not be kept by the browser or a proxy (nor shown again after sign-out)."""
    if access.rule_for(request.endpoint) not in (None, access.PUBLIC) or request.endpoint in (
        "auth.login_page", "auth.login_submit", "auth.api_session", "auth.api_login",
    ):
        response.headers["Cache-Control"] = "no-store"
    return response


def can_access_endpoint(endpoint: str) -> bool:
    """Used by the menu: show only what the signed-in user may open."""
    rule = access.rule_for(endpoint)
    if rule is None or not current_user.is_authenticated:
        return False
    return rule in (access.PUBLIC, access.AUTHENTICATED) or current_user.can(rule)


def init_app(app: Flask) -> None:
    cfg = app.config
    insecure = {"", "dev-only-change-me", "change-me-long-random-string"}
    if cfg["APP_ENV"] != "dev" and (cfg["SECRET_KEY"] in insecure or len(cfg["SECRET_KEY"]) < 32):
        raise RuntimeError("FLASK_SECRET_KEY must be a random value of at least 32 characters outside APP_ENV=dev")
    login_manager.init_app(app)
    login_manager.session_protection = "basic"
    @app.before_request
    def check_session_store():
        if session.unavailable and request.endpoint != "health.health":
            return jsonify(error="Service Unavailable", detail="Session store unavailable"), 503

    @app.errorhandler(RedisError)
    def session_store_error(exc):
        return jsonify(error="Service Unavailable", detail="Session store unavailable"), 503

    app.before_request(enforce_access)
    app.after_request(no_store)

    @app.context_processor
    def template_helpers():
        return {
            "csrf_token": csrf_token,
            "can": lambda permission: current_user.is_authenticated and current_user.can(permission),
        }
