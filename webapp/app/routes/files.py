"""Upload API: POST /api/v1/files/validate, POST /api/v1/files, GET /api/v1/files (SCRUM-21)."""
import os
import re

from flask import Blueprint, jsonify, request
from werkzeug.datastructures import FileStorage
from werkzeug.utils import secure_filename

from ..services.search import SearchError, parse_instant
from ..services.uploads import (
    SORT_FIELDS,
    STATUSES,
    StorageError,
    accept_upload,
    get_upload,
    list_uploads,
)
from ..services.validation import ValidationError, detect_format, validate_stream

bp = Blueprint("files", __name__, url_prefix="/api/v1/files")

MAX_PAGE_SIZE = 100
_FILE_ID = re.compile(r"[0-9a-f]{32}")


def _error(status: int, name: str, detail: str):
    return jsonify(error=name, detail=detail), status


def _incoming() -> tuple[FileStorage, str]:
    file = request.files.get("file")
    if file is None or not file.filename:
        raise ValidationError("Missing file: send multipart/form-data with a 'file' part")
    fmt = detect_format(file.filename)
    declared = request.form.get("format")
    if declared and declared != fmt:
        raise ValidationError(f"format '{declared}' does not match the file extension (expected '{fmt}')")
    return file, fmt


def _size(stream) -> int:
    stream.seek(0, os.SEEK_END)
    size = stream.tell()
    stream.seek(0)
    return size


@bp.post("/validate")
def validate():
    try:
        file, fmt = _incoming()
        size = _size(file.stream)
        result = validate_stream(file.stream, fmt)
    except ValidationError as exc:
        return _error(400, "Bad Request", str(exc))
    return jsonify(
        filename=secure_filename(file.filename) or "upload", format=fmt, size_bytes=size,
        rows_total=result.rows_total, rows_invalid=result.rows_invalid,
        preview=result.preview, warnings=result.warnings,
    )


@bp.post("")
def create():
    try:
        file, fmt = _incoming()
        body = accept_upload(file.stream, file.filename, fmt)
    except ValidationError as exc:
        return _error(400, "Bad Request", str(exc))
    except StorageError as exc:
        return _error(503, "Service Unavailable", str(exc))
    return jsonify(body), 202


def _int_arg(name: str, default: int, low: int, high: int) -> int:
    raw = request.args.get(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ValidationError(f"'{name}' must be an integer") from None
    if not low <= value <= high:
        raise ValidationError(f"'{name}' must be between {low} and {high}")
    return value


def _date_range():
    """Optional upload-date filter: from / to (ISO-8601; a date-only 'to' includes the whole day)."""
    raw_from, raw_to = request.args.get("from"), request.args.get("to")
    start = parse_instant(raw_from, "from", end_of_day=False) if raw_from else None
    end = parse_instant(raw_to, "to", end_of_day=True) if raw_to else None
    if start and end and start > end:
        raise ValidationError("'from' must not be after 'to'")
    return start, end


@bp.get("")
def list_files():
    try:
        page = _int_arg("page", 1, 1, 1_000_000)
        page_size = _int_arg("page_size", 20, 1, MAX_PAGE_SIZE)
        status = request.args.get("status") or None
        if status and status not in STATUSES:
            raise ValidationError(f"'status' must be one of: {', '.join(STATUSES)}")
        start, end = _date_range()
        sort = request.args.get("sort") or "-created_at"
        if sort.removeprefix("-") not in SORT_FIELDS:
            raise ValidationError(f"'sort' must be one of {', '.join(SORT_FIELDS)} (optionally prefixed with '-')")
        return jsonify(list_uploads(page, page_size, status, start=start, end=end, sort=sort))
    except (ValidationError, SearchError) as exc:
        return _error(400, "Bad Request", str(exc))
    except StorageError as exc:
        return _error(503, "Service Unavailable", str(exc))


@bp.get("/<file_id>")
def get_file(file_id: str):
    if not _FILE_ID.fullmatch(file_id):
        return _error(404, "Not Found", "Unknown upload")
    try:
        doc = get_upload(file_id)
    except StorageError as exc:
        return _error(503, "Service Unavailable", str(exc))
    if doc is None:
        return _error(404, "Not Found", "Unknown upload")
    return jsonify(doc)
