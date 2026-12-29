"""Sign-in and sign-out: HTML form (/login, /logout) and JSON API (/api/v1/auth/...) (SCRUM-32).

Every failed sign-in gets the same answer, whatever the reason (unknown account, wrong password, disabled account).
"""
import logging

from flask import Blueprint, jsonify, redirect, render_template, request, url_for
from flask_login import current_user

from .. import auth
from ..users import UsersUnavailable

bp = Blueprint("auth", __name__)
log = logging.getLogger(__name__)

BAD_CREDENTIALS = "Identifiant ou mot de passe incorrect."
UNAVAILABLE = "Service d’authentification indisponible. Réessayez dans un instant."


def _attempt(username: object, password: object) -> auth.User | None:
    user = auth.authenticate(username, password)
    shown = username[:64] if isinstance(username, str) else "?"
    if user is None:
        log.warning("sign-in failed: username=%r ip=%s", shown, request.remote_addr)
    else:
        log.info("sign-in: user=%s role=%s ip=%s", user.id, user.role, request.remote_addr)
    return user


# ---- HTML -----------------------------------------------------------------------------------------------------
@bp.get("/login")
def login_page():
    if current_user.is_authenticated:
        return redirect(url_for("pages.index"))
    return render_template("login.html", next=auth.safe_next(request.args.get("next")))


@bp.post("/login")
def login_submit():
    nxt = auth.safe_next(request.form.get("next"))
    try:
        user = _attempt(request.form.get("username"), request.form.get("password"))
    except UsersUnavailable:
        return render_template("login.html", next=nxt, error=UNAVAILABLE), 503
    if user is None:
        return render_template("login.html", next=nxt, error=BAD_CREDENTIALS,
                               username=request.form.get("username", "")[:64]), 401
    auth.sign_in(user)
    return redirect(nxt or url_for("pages.index"))


@bp.post("/logout")
def logout():
    auth.sign_out()
    return redirect(url_for("auth.login_page"))


# ---- JSON API -------------------------------------------------------------------------------------------------
@bp.get("/api/v1/auth/session")
def api_session():
    """Who is signed in, plus the CSRF token to send as X-CSRF-Token on every write (it also starts the session cookie)."""
    user = current_user.public() if current_user.is_authenticated else None
    return jsonify(authenticated=user is not None, user=user, csrf_token=auth.csrf_token())


@bp.post("/api/v1/auth/login")
def api_login():
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or not isinstance(body.get("username"), str) or not isinstance(body.get("password"), str):
        return jsonify(error="Bad Request", detail="Send JSON with string fields 'username' and 'password'"), 400
    try:
        user = _attempt(body["username"], body["password"])
    except UsersUnavailable:
        return jsonify(error="Service Unavailable", detail="Sign-in service unavailable"), 503
    if user is None:
        return jsonify(error="Unauthorized", detail="Invalid username or password"), 401
    token = auth.sign_in(user)
    return jsonify(user=user.public(), csrf_token=token)


@bp.post("/api/v1/auth/logout")
def api_logout():
    auth.sign_out()
    return jsonify(signed_out=True)
