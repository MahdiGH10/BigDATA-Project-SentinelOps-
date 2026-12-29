"""Measure upload-to-search timing through the public API on an opt-in stack."""
import csv
import hashlib
import io
import json
import os
import re
import time
from datetime import UTC, datetime
from http.cookiejar import CookieJar
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPCookieProcessor, Request, build_opener
from uuid import uuid4

import pytest

BASE = os.getenv("INTEGRATION_BASE_URL")
USERNAME, PASSWORD = os.getenv("INTEGRATION_USERNAME"), os.getenv("INTEGRATION_PASSWORD")
pytestmark = pytest.mark.skipif(not BASE, reason="Set INTEGRATION_BASE_URL to run against a scratch stack")
FIELDS = "ts level service host_name action outcome src_ip user dst_port url_path msg".split()


_session = build_opener(HTTPCookieProcessor(CookieJar()))  # keeps the session cookie between calls
_csrf = {"token": ""}


def sign_in():
    """Sign in through the public API like any client: session first (for a CSRF token), then the credentials."""
    assert USERNAME and PASSWORD, "Set INTEGRATION_USERNAME and INTEGRATION_PASSWORD (an account made with `flask users create`)"
    with _session.open(Request(f"{BASE}/api/v1/auth/session"), timeout=5) as response:
        token = json.load(response)["csrf_token"]
    login = Request(f"{BASE}/api/v1/auth/login", data=json.dumps({"username": USERNAME, "password": PASSWORD}).encode(),
                    headers={"Content-Type": "application/json", "X-CSRF-Token": token})
    with _session.open(login, timeout=5) as response:
        _csrf["token"] = json.load(response)["csrf_token"]


def request(path, *, data=None, headers=None):
    headers = dict(headers or {})
    if data is not None:  # every write carries the CSRF token
        headers["X-CSRF-Token"] = _csrf["token"]
    with _session.open(Request(f"{BASE}{path}", data=data, headers=headers), timeout=5) as response:
        return response.status, json.load(response)


def upload(fmt, rows, *, messages=None):
    boundary = uuid4().hex
    filename = f"timing-{boundary}.{fmt}"
    ts = datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
    records = [[ts, "WARN", "timing", "lab", "login", "failure", "192.0.2.26",
                f"user{i}", "443", "/login", messages[i] if messages else filename] for i in range(rows)]
    output = io.StringIO()
    if fmt == "csv":
        writer = csv.writer(output)
        writer.writerow(FIELDS)
        writer.writerows(records)
    elif fmt == "jsonl":
        for record in records:
            output.write(json.dumps(dict(zip(FIELDS, record, strict=True))) + "\n")
    else:
        for row in records:
            output.write(
                f'{ts} WARN timing lab login failure user={row[7]} ip=192.0.2.26 '
                f'port=443 path=/login msg="{filename}"\n'
            )
    rejected = int(fmt != "csv")
    if rejected:
        output.write("invalid log line\n")
    content = output.getvalue().encode()
    body = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\n'
            "Content-Type: application/octet-stream\r\n\r\n").encode()
    status, receipt = request("/api/v1/files", data=body + content + f"\r\n--{boundary}--\r\n".encode(),
                              headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    start = time.monotonic()
    assert status == 202 and receipt["status"] == "queued"
    assert receipt["rows_total"] == rows + rejected and receipt["rows_invalid"] == rejected
    assert re.fullmatch(r"[0-9a-f]{32}", receipt["id"])
    return receipt["id"], start, filename, content


def until(fetch, ready, deadline, *, warming=False):
    last = None
    while time.monotonic() < deadline:
        try:
            _, last = fetch()
        except HTTPError as exc:
            if not warming or exc.code != 503:
                raise
            with exc:
                last = {"status": "search not ready"}
        if ready(last) and time.monotonic() <= deadline:
            return last
        time.sleep(0.25)
    pytest.fail(f"Deadline exceeded; last total/status: {(last or {}).get('total', (last or {}).get('status'))}")


@pytest.fixture(scope="module", autouse=True)
def warm_up():
    sign_in()
    upload_id, start, _, _ = upload("csv", 1)
    until(lambda: request(f"/api/v1/logs?file_id={upload_id}"),
          lambda body: body.get("total") == 1, start + 120, warming=True)


@pytest.mark.parametrize("fmt", ["csv", "jsonl", "txt"])
def test_upload_search_and_metadata(fmt):
    upload_id, start, filename, content = upload(fmt, 100)
    rejected = int(fmt != "csv")
    total = 100 + rejected
    result = until(lambda: request(f"/api/v1/logs?file_id={upload_id}"),
                   lambda body: body["total"] == total, start + 10)
    print(f"{fmt}: {total} documents searchable in {time.monotonic() - start:.2f} s")
    assert result["items"] and all(item["file"]["id"] == upload_id for item in result["items"])
    assert any(item.get("service", {}).get("name") == "timing" for item in result["items"])
    metadata = until(lambda: request(f"/api/v1/files/{upload_id}"),
                     lambda body: body["status"] == "indexed", start + 30)
    assert metadata["rows_indexed"] == total and metadata["rows_rejected"] == rejected
    assert metadata["original_name"] == filename and metadata["format"] == fmt
    assert metadata["size_bytes"] == len(content)
    assert metadata["sha256"] == hashlib.sha256(content).hexdigest()

def test_reject_csv_with_wrong_header():
    boundary = uuid4().hex
    body = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="invalid.csv"\r\n'
        f"Content-Type: text/csv\r\n\r\nwrong,header\r\n1,2\r\n--{boundary}--\r\n"
    ).encode()
    with pytest.raises(HTTPError) as failure:
        request("/api/v1/files", data=body, headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    with failure.value as response:
        assert response.status == 400 and "CSV header" in json.load(response)["detail"]


def test_search_matches_typos_and_prefixes_with_exact_results_first():
    exact = "gateway login success"
    approximate = "gateway logon failure"
    fixture = [approximate, exact, "database login success"]
    file_id, start, _, _ = upload("csv", len(fixture), messages=fixture)

    def find(**params):
        query = urlencode({"file_id": file_id, "record": "false", **params})
        return request(f"/api/v1/logs?{query}")

    until(find, lambda result: result["total"] == len(fixture), start + 30)
    _, plain = find(q="gateway login")
    assert [item["message"] for item in plain["items"]] == [exact, approximate]
    for q in ("gateway logn", "gateway logi"):
        _, result = find(q=q)
        assert exact in [item["message"] for item in result["items"]]
        assert all("gateway" in item["message"] for item in result["items"])
    assert find(q='"gateway logn"')[1]["total"] == 0
    assert find(q="gateway login", ip="192.0.2.27")[1]["total"] == 0
