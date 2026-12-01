import io
import json

import pytest

from app.services.validation import (
    CSV_HEADER,
    MAX_WARNINGS,
    PREVIEW_ROWS,
    ValidationError,
    detect_format,
    validate_stream,
)

HEADER = ",".join(CSV_HEADER)
CSV_ROW = "2026-11-21T23:45:54Z,INFO,ssh,web-01,login,success,10.0.1.153,charlie,22,/ssh,Login successful"
TXT_ROW = ('2026-11-21T23:45:54Z INFO ssh web-01 login success user=charlie ip=10.0.1.153 '
           'port=22 path=/ssh msg="Login successful"')
JSON_ROW = json.dumps(dict(zip(CSV_HEADER, CSV_ROW.split(","), strict=True)))


def run(text: str | bytes, fmt: str):
    data = text.encode() if isinstance(text, str) else text
    return validate_stream(io.BytesIO(data), fmt)


# ---- format detection -------------------------------------------------------------------------------------
@pytest.mark.parametrize("name,fmt", [("a.csv", "csv"), ("A.JSONL", "jsonl"), ("x.y.txt", "txt")])
def test_detect_format(name, fmt):
    assert detect_format(name) == fmt


def test_json_array_extension_gets_a_hint():
    with pytest.raises(ValidationError, match="JSON Lines"):
        detect_format("logs.json")


@pytest.mark.parametrize("name", ["logs.exe", "noextension", ""])
def test_unsupported_extension(name):
    with pytest.raises(ValidationError, match="Unsupported file type"):
        detect_format(name)


# ---- csv --------------------------------------------------------------------------------------------------
def test_csv_valid():
    r = run(f"{HEADER}\n{CSV_ROW}\n{CSV_ROW}\n", "csv")
    assert (r.rows_total, r.rows_invalid, r.warnings) == (2, 0, [])
    assert r.preview[0]["src_ip"] == "10.0.1.153" and r.preview[0]["msg"] == "Login successful"


def test_csv_crlf_and_blank_lines():
    r = run(f"{HEADER}\r\n{CSV_ROW}\r\n\r\n{CSV_ROW}\r\n", "csv")
    assert r.rows_total == 2


def test_csv_wrong_header_is_rejected():
    with pytest.raises(ValidationError, match="CSV header must be exactly"):
        run("a,b,c\n1,2,3\n", "csv")


def test_csv_header_in_wrong_order_is_rejected():
    swapped = ",".join(["level", "ts", *CSV_HEADER[2:]])
    with pytest.raises(ValidationError, match="header"):
        run(f"{swapped}\n{CSV_ROW}\n", "csv")


def test_csv_header_only_is_rejected():
    with pytest.raises(ValidationError, match="no data rows"):
        run(f"{HEADER}\n", "csv")


def test_csv_bad_row_is_a_warning_not_a_rejection():
    r = run(f"{HEADER}\n{CSV_ROW}\nonly,three,cols\n{CSV_ROW}\n", "csv")
    assert (r.rows_total, r.rows_invalid) == (3, 1)
    assert r.warnings == [{"line": 3, "problem": "expected 11 columns, got 3"}]
    assert r.preview[1]["_invalid_line"] == 3


# ---- jsonl ------------------------------------------------------------------------------------------------
def test_jsonl_valid():
    r = run(f"{JSON_ROW}\n{JSON_ROW}\n", "jsonl")
    assert (r.rows_total, r.rows_invalid) == (2, 0)
    assert r.preview[0]["user"] == "charlie"


def test_jsonl_bad_line_is_a_warning():
    r = run(f"{JSON_ROW}\n{{not valid json\n[1, 2]\n\n{JSON_ROW}\n", "jsonl")
    assert (r.rows_total, r.rows_invalid) == (4, 2)
    assert [w["line"] for w in r.warnings] == [2, 3]
    assert r.warnings[1]["problem"] == "JSON line is not an object"


def test_jsonl_all_lines_bad_is_rejected():
    with pytest.raises(ValidationError, match="No valid jsonl rows"):
        run("{nope\nstill nope\n", "jsonl")


def test_json_array_content_is_rejected():
    with pytest.raises(ValidationError, match="No valid jsonl rows"):
        run(json.dumps([json.loads(JSON_ROW)]), "jsonl")


# ---- txt --------------------------------------------------------------------------------------------------
def test_txt_valid_and_bad_line():
    r = run(f"{TXT_ROW}\nthis is not a log line\n{TXT_ROW}\n", "txt")
    assert (r.rows_total, r.rows_invalid) == (3, 1)
    assert r.warnings[0]["line"] == 2
    assert r.preview[0] == {"line": 1, "raw": TXT_ROW}


def test_txt_no_matching_line_is_rejected():
    with pytest.raises(ValidationError, match="No valid txt rows"):
        run("hello\nworld\n", "txt")


# ---- structural problems for every format -----------------------------------------------------------------
@pytest.mark.parametrize("fmt", ["csv", "jsonl", "txt"])
def test_empty_file_is_rejected(fmt):
    with pytest.raises(ValidationError, match="empty"):
        run("", fmt)


@pytest.mark.parametrize("fmt,line", [("csv", CSV_ROW), ("jsonl", JSON_ROW), ("txt", TXT_ROW)])
def test_binary_nul_bytes_are_rejected(fmt, line):
    body = f"{HEADER}\n" if fmt == "csv" else ""
    with pytest.raises(ValidationError, match="NUL"):
        run(body.encode() + line.encode() + b"\x00\x01\n", fmt)


@pytest.mark.parametrize("fmt", ["csv", "jsonl", "txt"])
def test_invalid_utf8_is_rejected(fmt):
    with pytest.raises(ValidationError, match="UTF-8"):
        run(b"\xff\xfe\xfa not utf-8 \x80\n", fmt)


def test_utf8_bom_in_csv_header_is_rejected_clearly():
    with pytest.raises(ValidationError, match="header"):
        run(b"\xef\xbb\xbf" + f"{HEADER}\n{CSV_ROW}\n".encode(), "csv")


# ---- caps -------------------------------------------------------------------------------------------------
def test_preview_is_capped_at_ten_rows():
    r = run(f"{HEADER}\n" + (CSV_ROW + "\n") * 50, "csv")
    assert r.rows_total == 50 and len(r.preview) == PREVIEW_ROWS == 10


def test_warnings_are_capped_but_counted():
    r = run(f"{HEADER}\n{CSV_ROW}\n" + "bad\n" * 50, "csv")
    assert r.rows_invalid == 50 and len(r.warnings) == MAX_WARNINGS == 20


def test_stream_is_left_open_for_the_caller():
    fp = io.BytesIO(f"{HEADER}\n{CSV_ROW}\n".encode())
    validate_stream(fp, "csv")
    assert not fp.closed
