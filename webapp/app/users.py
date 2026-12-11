"""User accounts in MongoDB's `users` collection (SCRUM-32).

Document: {_id: ObjectId (the immutable user ID), username (unique, lower case), password_hash (Argon2id), role, active,
created_at, password_changed_at}. There is no self-service sign-up: accounts are created by an operator with the `flask users`
commands (see cli.py), so the password never travels through the web interface or a shell argument.
"""
from __future__ import annotations

import logging
import re
from datetime import UTC, datetime
from typing import Any

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from bson import ObjectId
from bson.errors import InvalidId
from pymongo.errors import DuplicateKeyError, PyMongoError

from .access import ROLES
from .extensions import mongo

log = logging.getLogger(__name__)

USERNAME_RE = re.compile(r"[a-z0-9][a-z0-9._-]{2,63}")
MIN_PASSWORD_LEN = 12
MAX_PASSWORD_LEN = 256  # longer inputs are refused before hashing so a huge body cannot burn CPU

_hasher = PasswordHasher()  # Argon2id with the library's current recommended parameters
_dummy_hash: str | None = None


class UserError(ValueError):
    """The request cannot be honoured (bad username, weak password, unknown user...). The message is safe to show."""


class UsersUnavailable(RuntimeError):
    """MongoDB could not be reached."""


def _users():
    return mongo()["users"]


def normalize_username(raw: Any) -> str:
    username = raw.strip().lower() if isinstance(raw, str) else ""
    if not USERNAME_RE.fullmatch(username):
        raise UserError("username must be 3-64 characters: letters, digits, '.', '_' or '-', starting with a letter or digit")
    return username


def validate_password(password: Any) -> str:
    if not isinstance(password, str) or len(password) < MIN_PASSWORD_LEN:
        raise UserError(f"password must have at least {MIN_PASSWORD_LEN} characters")
    if len(password) > MAX_PASSWORD_LEN:
        raise UserError(f"password must have at most {MAX_PASSWORD_LEN} characters")
    return password


def validate_role(role: Any) -> str:
    if role not in ROLES:
        raise UserError(f"role must be one of: {', '.join(ROLES)}")
    return role


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(stored_hash: str, password: str) -> bool:
    """True only when the password matches. A damaged or foreign hash is simply a mismatch, never an exception."""
    try:
        return _hasher.verify(stored_hash, password)
    except (VerificationError, InvalidHashError):
        return False


def burn_equivalent_time(password: str) -> None:
    """Verify against a throwaway hash so an unknown username takes as long as a wrong password (no user enumeration)."""
    global _dummy_hash
    if _dummy_hash is None:
        _dummy_hash = _hasher.hash("not-a-real-account-password")
    verify_password(_dummy_hash, password)


def find_by_username(username: str) -> dict[str, Any] | None:
    try:
        return _users().find_one({"username": username})
    except PyMongoError as exc:
        log.error("user lookup failed: %s", type(exc).__name__)
        raise UsersUnavailable("MongoDB is unavailable") from exc


def find_by_id(user_id: str) -> dict[str, Any] | None:
    try:
        oid = ObjectId(user_id)
    except (InvalidId, TypeError):
        return None
    try:
        return _users().find_one({"_id": oid})
    except PyMongoError as exc:
        log.error("user lookup failed: %s", type(exc).__name__)
        raise UsersUnavailable("MongoDB is unavailable") from exc


def list_all() -> list[dict[str, Any]]:
    try:
        return list(_users().find({}).sort("username", 1))
    except PyMongoError as exc:
        raise UsersUnavailable("MongoDB is unavailable") from exc


def create_user(username: str, password: str, role: str) -> dict[str, Any]:
    username, role = normalize_username(username), validate_role(role)
    now = datetime.now(UTC)
    doc = {"username": username, "password_hash": hash_password(validate_password(password)), "role": role,
           "active": True, "created_at": now, "password_changed_at": now}
    try:
        users = _users()
        users.create_index("username", unique=True)
        users.insert_one(doc)
    except DuplicateKeyError as exc:
        raise UserError(f"user '{username}' already exists") from exc
    except PyMongoError as exc:
        raise UsersUnavailable("MongoDB is unavailable") from exc
    return doc


def _update(username: str, changes: dict[str, Any]) -> None:
    try:
        result = _users().update_one({"username": normalize_username(username)}, {"$set": changes})
    except PyMongoError as exc:
        raise UsersUnavailable("MongoDB is unavailable") from exc
    if result.matched_count == 0:
        raise UserError(f"unknown user '{username}'")


def set_password(username: str, password: str) -> None:
    _update(username, {"password_hash": hash_password(validate_password(password)),
                       "password_changed_at": datetime.now(UTC)})


def set_active(username: str, active: bool) -> None:
    _update(username, {"active": active})


def set_role(username: str, role: str) -> None:
    _update(username, {"role": validate_role(role)})


def upgrade_hash_if_needed(user_id: str, stored_hash: str, password: str) -> None:
    """Re-hash after a successful sign-in when the Argon2 parameters have been strengthened. Best effort."""
    try:
        if _hasher.check_needs_rehash(stored_hash):
            _users().update_one({"_id": ObjectId(user_id)}, {"$set": {"password_hash": hash_password(password)}})
    except (PyMongoError, InvalidId):
        log.warning("could not upgrade a password hash")
