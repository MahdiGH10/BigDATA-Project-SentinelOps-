"""Validation and 10-row preview of uploaded log files (SCRUM-21).

Pure functions: no Flask, Mongo or filesystem layout in here. A file is *rejected* only for structural
problems (wrong type, empty, not UTF-8, wrong CSV header, no usable row at all). Bad rows inside an otherwise
usable file are *accepted* and reported as warnings: Logstash keeps and tags them (_jsonparsefailure, ...).
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from typing import Any, BinaryIO

CSV_HEADER = ["ts", "level", "service", "host_name", "action", "outcome", "src_ip", "user", "dst_port",
              "url_path", "msg"]
PREVIEW_ROWS = 10
MAX_WARNINGS = 20

FORMAT_BY_EXT = {".csv": "csv", ".jsonl": "jsonl", ".txt": "txt"}
EXT_BY_FORMAT = {fmt: ext for ext, fmt in FORMAT_BY_EXT.items()}
# format -> subfolder of the Logstash watch dir (see elk/logstash/pipeline/0*-*.conf)
WATCH_SUBDIR = {"csv": "csv", "jsonl": "json", "txt": "txt"}

# Approximates the grok in 03-txt.conf; Logstash stays the source of truth for what gets parsed.
_TXT_LINE = re.compile(
    r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})? "  # ISO timestamp
    r"[A-Za-z]+ \S+ \S+ \w+ \w+ "                                                   # level service host action outcome
    r'user=\S+ ip=[0-9A-Fa-f:.]+ port=\d+ path=\S+ msg=".*"$'
)


class ValidationError(ValueError):
    """The file is structurally unusable (rejected with HTTP 400)."""


@dataclass
class ValidationResult:
    format: str
    rows_total: int = 0
    rows_invalid: int = 0
    preview: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[dict[str, Any]] = field(default_factory=list)
    rows_valid: int = 0

    def add(self, line: int, item: dict[str, Any], problem: str | None = None) -> None:
        self.rows_total += 1
        if problem is None:
            self.rows_valid += 1
        else:
            self.rows_invalid += 1
            if len(self.warnings) < MAX_WARNINGS:
                self.warnings.append({"line": line, "problem": problem})
        if len(self.preview) < PREVIEW_ROWS:
            self.preview.append(item)


def detect_format(filename: str) -> str:
    """Map a client filename to one of csv / jsonl / txt, or raise ValidationError."""
    ext = os.path.splitext(filename or "")[1].lower()
    if ext in FORMAT_BY_EXT:
        return FORMAT_BY_EXT[ext]
    if ext == ".json":
        raise ValidationError("JSON arrays are not supported: upload JSON Lines (.jsonl), one JSON object per line")
    shown = ext or "(none)"
    raise ValidationError(f"Unsupported file type {shown}: allowed extensions are .csv, .jsonl, .txt")


def _bad(line: int, raw: str) -> dict[str, Any]:
    return {"_invalid_line": line, "raw": raw[:200]}


def _checked_lines(text: io.TextIOBase) -> Iterator[str]:
    for line in text:
        if "\x00" in line:
            raise ValidationError("File contains NUL bytes: it looks binary, not a text log")
        yield line


def _scan_csv(lines: Iterable[str]) -> ValidationResult:
    reader = csv.reader(lines)
    try:
        header = next(reader)
    except StopIteration:
        raise ValidationError("File is empty") from None
    if header != CSV_HEADER:
        raise ValidationError(
            f"CSV header must be exactly: {','.join(CSV_HEADER)} (got: {','.join(header)[:200]})"
        )
    result = ValidationResult("csv")
    for row in reader:
        if not row or all(not cell.strip() for cell in row):
            continue
        line = reader.line_num
        if len(row) == len(CSV_HEADER):
            result.add(line, dict(zip(CSV_HEADER, row, strict=True)))
        else:
            result.add(line, _bad(line, ",".join(row)), f"expected {len(CSV_HEADER)} columns, got {len(row)}")
    return result


def _scan_jsonl(lines: Iterable[str]) -> ValidationResult:
    result = ValidationResult("jsonl")
    for number, raw in enumerate(lines, start=1):
        line = raw.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except (ValueError, RecursionError):
            result.add(number, _bad(number, line), "invalid JSON")
            continue
        if isinstance(obj, dict):
            result.add(number, obj)
        else:
            result.add(number, _bad(number, line), "JSON line is not an object")
    return result


def _scan_txt(lines: Iterable[str]) -> ValidationResult:
    result = ValidationResult("txt")
    for number, raw in enumerate(lines, start=1):
        line = raw.rstrip("\r\n")
        if not line.strip():
            continue
        if _TXT_LINE.match(line):
            result.add(number, {"line": number, "raw": line})
        else:
            result.add(number, {"line": number, "raw": line[:200]}, "line does not match the expected log format")
    return result


_SCANNERS = {"csv": _scan_csv, "jsonl": _scan_jsonl, "txt": _scan_txt}


def validate_stream(fp: BinaryIO, fmt: str) -> ValidationResult:
    """Scan a binary stream (read once, line by line) and return rows/preview/warnings, or raise ValidationError."""
    text = io.TextIOWrapper(fp, encoding="utf-8", errors="strict", newline="")
    try:
        result = _SCANNERS[fmt](_checked_lines(text))
    except UnicodeDecodeError as exc:
        raise ValidationError(f"File is not valid UTF-8 text (invalid byte at position {exc.start})") from exc
    except csv.Error as exc:
        raise ValidationError(f"Malformed CSV: {exc}") from exc
    finally:
        text.detach()  # leave the caller's stream open

    if result.rows_total == 0:
        raise ValidationError("File has a header but no data rows" if fmt == "csv" else "File is empty")
    if result.rows_valid == 0:
        first = result.warnings[0]["problem"] if result.warnings else "unknown"
        raise ValidationError(f"No valid {fmt} rows found in the file (first problem: {first})")
    return result
