"""Staging, atomic hand-off to Logstash and Mongo bookkeeping for uploads (SCRUM-21).

Save order (no orphans, ADR-1): stream to STAGING_DIR -> validate -> insert Mongo doc (validated)
-> os.replace into WATCH_DIR (atomic, same filesystem) -> mark queued.
Final statuses (indexed / partial / failed-indexing) belong to the reconciler (SCRUM-23, ADR-4).
"""
from __future__ import annotations

import hashlib
import logging
import os
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, BinaryIO

from flask import current_app
from pymongo import ASCENDING, DESCENDING
from pymongo.errors import PyMongoError
from werkzeug.utils import secure_filename

from ..extensions import mongo
from .validation import EXT_BY_FORMAT, WATCH_SUBDIR, ValidationError, validate_stream

log = logging.getLogger(__name__)

STATUSES = ("validated", "queued", "processing", "indexed", "partial", "failed")
_CHUNK = 1024 * 1024
SORT_FIELDS = ("created_at", "size_bytes", "original_name", "status", "rows_total")


class StorageError(Exception):
    """Mongo or the filesystem is unavailable (HTTP 503)."""


def _now() -> datetime:
    return datetime.now(UTC)


def iso(value: datetime) -> str:
    if value.tzinfo is None:  # PyMongo returns naive UTC datetimes by default
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _collection():
    return mongo()["uploads"]


def _ensure_indexes() -> None:
    if current_app.extensions.get("uploads_indexes"):
        return
    col = _collection()
    col.create_index("file_id", unique=True)
    col.create_index([("created_at", DESCENDING)])
    col.create_index("status")
    current_app.extensions["uploads_indexes"] = True


def _stage(src: BinaryIO, dest: Path) -> tuple[int, str]:
    """Stream `src` to `dest`, returning (size_bytes, sha256). Never holds the whole file in memory."""
    digest, size = hashlib.sha256(), 0
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("wb") as out:
            while chunk := src.read(_CHUNK):
                out.write(chunk)
                digest.update(chunk)
                size += len(chunk)
    except OSError as exc:
        log.error("staging %s failed: %s", dest, exc)
        raise StorageError("Could not store the uploaded file") from exc
    return size, digest.hexdigest()


def _insert(doc: dict[str, Any]) -> None:
    try:
        _ensure_indexes()
        _collection().insert_one(dict(doc))
    except PyMongoError as exc:
        log.error("mongo insert failed: %s", exc)
        raise StorageError("MongoDB is unavailable") from exc


def _set_status(file_id: str, status: str, expect: str | None = None, **fields: Any) -> bool:
    """Set the status (only if it is currently `expect`, when given). True = Mongo answered, even if nothing matched."""
    flt: dict[str, Any] = {"file_id": file_id}
    if expect:
        flt["status"] = expect  # the reconciler may already have moved the upload on (SCRUM-23)
    try:
        _collection().update_one(flt, {"$set": {"status": status, **fields}})
        return True
    except PyMongoError as exc:
        log.error("mongo status update %s -> %s failed: %s", file_id, status, exc)
        return False


def accept_upload(stream: BinaryIO, client_name: str, fmt: str) -> dict[str, Any]:
    """Stage, validate, record and hand a file to Logstash. Raises ValidationError or StorageError."""
    cfg = current_app.config
    file_id = uuid.uuid4().hex  # 32 lowercase hex: required by the grok in 90-normalize.conf
    ext = EXT_BY_FORMAT[fmt]
    staged = Path(cfg["STAGING_DIR"]) / f"{file_id}{ext}"
    original_name = secure_filename(client_name) or f"upload{ext}"  # metadata only, never part of a path

    try:
        size, sha256 = _stage(stream, staged)
        with staged.open("rb") as fp:
            result = validate_stream(fp, fmt)
        doc = {
            "file_id": file_id, "original_name": original_name, "format": fmt, "size_bytes": size,
            "sha256": sha256, "rows_total": result.rows_total, "rows_invalid": result.rows_invalid,
            "status": "validated", "error": None, "created_at": _now(), "queued_at": None,
        }
        _insert(doc)
    except (ValidationError, StorageError):
        staged.unlink(missing_ok=True)
        raise

    dest = Path(cfg["WATCH_DIR"]) / WATCH_SUBDIR[fmt] / f"{file_id}{ext}"
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        os.replace(staged, dest)  # atomic: Logstash never sees a partial file
    except OSError as exc:
        log.error("hand-off %s -> %s failed: %s", staged, dest, exc)
        _set_status(file_id, "failed", error=f"hand-off to Logstash failed: {exc}")
        staged.unlink(missing_ok=True)
        raise StorageError("Could not hand the file to Logstash") from exc

    queued = _set_status(file_id, "queued", expect="validated", queued_at=_now())
    if not queued:  # the file is already being ingested; do not claim a state Mongo does not have
        log.warning("file %s is in the watch folder but its Mongo status is still 'validated'", file_id)
    return {
        "id": file_id, "status": "queued" if queued else "validated", "format": fmt,
        "filename": original_name, "size_bytes": size, "rows_total": result.rows_total,
        "rows_invalid": result.rows_invalid, "warnings": result.warnings,
    }


def _public(doc: dict[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in doc.items() if k != "_id"}
    for key in ("created_at", "queued_at", "progress_at", "indexed_at", "reconciled_at"):
        if isinstance(out.get(key), datetime):
            out[key] = iso(out[key])
    return out


def get_upload(file_id: str) -> dict[str, Any] | None:
    try:
        doc = _collection().find_one({"file_id": file_id})
    except PyMongoError as exc:
        log.error("mongo lookup failed: %s", exc)
        raise StorageError("MongoDB is unavailable") from exc
    return _public(doc) if doc else None


def list_uploads(page: int, page_size: int, status: str | None, *, start: datetime | None = None,
                 end: datetime | None = None, sort: str = "-created_at") -> dict[str, Any]:
    query: dict[str, Any] = {"status": status} if status else {}
    window = {op: value for op, value in (("$gte", start), ("$lte", end)) if value}
    if window:
        query["created_at"] = window
    field, direction = sort.lstrip("-"), DESCENDING if sort.startswith("-") else ASCENDING
    order = [(field, direction)]
    if field != "created_at":
        order.append(("created_at", DESCENDING))  # stable order between pages
    try:
        col = _collection()
        total = col.count_documents(query)
        cursor = col.find(query).sort(order).skip((page - 1) * page_size).limit(page_size)
        items = [_public(doc) for doc in cursor]
    except PyMongoError as exc:
        log.error("mongo list failed: %s", exc)
        raise StorageError("MongoDB is unavailable") from exc
    return {"items": items, "total": total, "page": page, "page_size": page_size}
