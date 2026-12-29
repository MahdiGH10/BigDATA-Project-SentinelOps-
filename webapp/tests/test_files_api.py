import io
import re
from datetime import UTC, datetime, timedelta

import pytest
from fakes import FakeCollection, signed_in

from app import create_app
from app.config import Config
from app.services import uploads as uploads_mod
from app.services.validation import CSV_HEADER

HEADER = ",".join(CSV_HEADER)
CSV_ROW = "2026-11-21T23:45:54Z,INFO,ssh,web-01,login,success,10.0.1.153,charlie,22,/ssh,Login successful"
GOOD_CSV = f"{HEADER}\n{CSV_ROW}\n{CSV_ROW}\nbad,row\n".encode()


@pytest.fixture
def env(tmp_path, monkeypatch):
    class Cfg(Config):
        TESTING = True
        WATCH_DIR = str(tmp_path / "watch")
        STAGING_DIR = str(tmp_path / "staging")
        MAX_CONTENT_LENGTH = 8 * 1024

    col = FakeCollection()
    monkeypatch.setattr(uploads_mod, "mongo", lambda: {"uploads": col})
    app = create_app(Cfg)
    return signed_in(app.test_client(), monkeypatch), col, tmp_path


def post(client, url, data=GOOD_CSV, name="auth.csv", **fields):
    return client.post(url, data={"file": (io.BytesIO(data), name), **fields}, content_type="multipart/form-data")


def files_under(path):
    return sorted(p.relative_to(path).as_posix() for p in path.rglob("*") if p.is_file())


# ---- validate ---------------------------------------------------------------------------------------------
def test_validate_returns_preview_and_stores_nothing(env):
    client, col, tmp = env
    r = post(client, "/api/v1/files/validate")
    assert r.status_code == 200
    body = r.get_json()
    assert (body["format"], body["rows_total"], body["rows_invalid"]) == ("csv", 3, 1)
    assert body["size_bytes"] == len(GOOD_CSV)
    assert body["preview"][0]["user"] == "charlie"
    assert body["warnings"] == [{"line": 4, "problem": "expected 11 columns, got 2"}]
    assert col.docs == [] and files_under(tmp) == []


def test_validate_clear_error_on_bad_content(env):
    client, _, _ = env
    r = post(client, "/api/v1/files/validate", data=b"a,b\n1,2\n")
    assert r.status_code == 400
    assert r.get_json()["error"] == "Bad Request" and "CSV header" in r.get_json()["detail"]


def test_missing_file_part_is_400(env):
    client, _, _ = env
    r = client.post("/api/v1/files/validate", data={}, content_type="multipart/form-data")
    assert r.status_code == 400 and "Missing file" in r.get_json()["detail"]


@pytest.mark.parametrize("name,hint", [("logs.json", "JSON Lines"), ("virus.exe", "Unsupported file type")])
def test_bad_extension_is_400_json(env, name, hint):
    client, col, tmp = env
    r = post(client, "/api/v1/files", name=name)
    assert r.status_code == 400 and hint in r.get_json()["detail"]
    assert col.docs == [] and files_under(tmp) == []


def test_declared_format_must_match_extension(env):
    client, col, _ = env
    r = post(client, "/api/v1/files", format="jsonl")
    assert r.status_code == 400 and "does not match" in r.get_json()["detail"]
    assert col.docs == []


def test_oversize_is_413_json(env):
    client, col, tmp = env
    r = post(client, "/api/v1/files", data=b"x" * 20_000)
    assert r.status_code == 413
    assert r.get_json()["error"] == "Request Entity Too Large"
    assert col.docs == [] and files_under(tmp) == []


# ---- create -----------------------------------------------------------------------------------------------
def test_create_returns_202_and_hands_file_to_logstash(env):
    client, col, tmp = env
    r = post(client, "/api/v1/files")
    assert r.status_code == 202
    body = r.get_json()
    assert re.fullmatch(r"[0-9a-f]{32}", body["id"])
    assert (body["status"], body["format"], body["rows_total"], body["rows_invalid"]) == ("queued", "csv", 3, 1)

    # atomic hand-off: only the watch file exists, under the right subfolder and name; staging is empty
    assert files_under(tmp) == [f"watch/csv/{body['id']}.csv"]
    assert (tmp / "watch" / "csv" / f"{body['id']}.csv").read_bytes() == GOOD_CSV

    (doc,) = col.docs
    assert doc["file_id"] == body["id"] and doc["status"] == "queued" and doc["error"] is None
    assert doc["original_name"] == "auth.csv" and doc["format"] == "csv"
    assert doc["size_bytes"] == len(GOOD_CSV) and len(doc["sha256"]) == 64
    assert doc["rows_total"] == 3 and doc["rows_invalid"] == 1
    assert isinstance(doc["created_at"], datetime) and isinstance(doc["queued_at"], datetime)


@pytest.mark.parametrize("name,subdir,ext", [("a.jsonl", "json", "jsonl"), ("a.txt", "txt", "txt")])
def test_other_formats_go_to_their_watch_subfolder(env, name, subdir, ext):
    client, _, tmp = env
    line = {
        "a.jsonl": b'{"ts": "2026-11-21T23:45:54Z", "user": "x"}\n',
        "a.txt": (b'2026-11-21T23:45:54Z INFO ssh web-01 login success user=a ip=10.0.0.1 '
                  b'port=22 path=/ssh msg="ok"\n'),
    }[name]
    r = post(client, "/api/v1/files", data=line, name=name)
    assert r.status_code == 202
    assert files_under(tmp) == [f"watch/{subdir}/{r.get_json()['id']}.{ext}"]


def test_path_traversal_filename_never_escapes(env):
    client, col, tmp = env
    r = post(client, "/api/v1/files", name="../../etc/passwd.csv")
    assert r.status_code == 202
    (path,) = files_under(tmp)
    assert re.fullmatch(r"watch/csv/[0-9a-f]{32}\.csv", path)
    assert "/" not in col.docs[0]["original_name"] and ".." not in col.docs[0]["original_name"]


def test_structural_error_stores_nothing(env):
    client, col, tmp = env
    r = post(client, "/api/v1/files", data=b"")
    assert r.status_code == 400
    assert col.docs == [] and files_under(tmp) == []


def test_mongo_down_is_503_and_nothing_reaches_logstash(env):
    client, col, tmp = env
    col.down = True
    r = post(client, "/api/v1/files")
    assert r.status_code == 503 and r.get_json()["error"] == "Service Unavailable"
    assert files_under(tmp) == []


def test_move_failure_marks_the_upload_failed(env, monkeypatch):
    client, col, tmp = env

    def boom(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(uploads_mod.os, "replace", boom)
    r = post(client, "/api/v1/files")
    assert r.status_code == 503
    assert col.docs[0]["status"] == "failed" and "disk full" in col.docs[0]["error"]
    assert files_under(tmp) == []


# ---- list -------------------------------------------------------------------------------------------------
def seed(col, n, statuses=("queued",)):
    base = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    for i in range(n):
        col.docs.append({"file_id": f"{i:032x}", "status": statuses[i % len(statuses)],
                         "created_at": base + timedelta(minutes=i), "queued_at": None})


def test_list_is_paginated_newest_first(env):
    client, col, _ = env
    seed(col, 5)
    body = client.get("/api/v1/files?page=2&page_size=2").get_json()
    assert (body["total"], body["page"], body["page_size"]) == (5, 2, 2)
    assert [i["file_id"] for i in body["items"]] == [f"{2:032x}", f"{1:032x}"]
    assert body["items"][0]["created_at"] == "2026-12-01T10:02:00Z" and "_id" not in body["items"][0]


def test_list_filters_by_status(env):
    client, col, _ = env
    seed(col, 4, statuses=("queued", "indexed"))
    body = client.get("/api/v1/files?status=indexed").get_json()
    assert body["total"] == 2 and {i["status"] for i in body["items"]} == {"indexed"}


@pytest.mark.parametrize("qs", ["status=bogus", "page=0", "page=abc", "page_size=101"])
def test_list_rejects_bad_params(env, qs):
    client, _, _ = env
    r = client.get(f"/api/v1/files?{qs}")
    assert r.status_code == 400 and r.get_json()["error"] == "Bad Request"


def test_list_mongo_down_is_503(env):
    client, col, _ = env
    col.down = True
    assert client.get("/api/v1/files").status_code == 503


# ---- get one + race with the reconciler (SCRUM-23) --------------------------------------------------------
def test_get_one_returns_the_upload(env):
    client, _, _ = env
    fid = post(client, "/api/v1/files").get_json()["id"]
    r = client.get(f"/api/v1/files/{fid}")
    assert r.status_code == 200
    body = r.get_json()
    assert body["file_id"] == fid and body["status"] == "queued" and "_id" not in body
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", body["created_at"])


@pytest.mark.parametrize("file_id", ["0" * 32, "ABC", "not-an-id", "validate", "G" * 32])
def test_get_one_unknown_or_malformed_id_is_404_json(env, file_id):
    client, _, _ = env
    r = client.get(f"/api/v1/files/{file_id}")
    assert r.status_code == 404 and r.get_json()["error"] == "Not Found"


def test_get_one_mongo_down_is_503(env):
    client, col, _ = env
    col.down = True
    assert client.get(f"/api/v1/files/{'a' * 32}").status_code == 503


def test_queued_update_does_not_overwrite_a_later_status(env, monkeypatch):
    client, col, _ = env
    real_replace = uploads_mod.os.replace

    def replace_then_reconciler_moves_on(src, dst):
        real_replace(src, dst)
        col.docs[0]["status"] = "processing"  # the reconciler got there before the API's final update

    monkeypatch.setattr(uploads_mod.os, "replace", replace_then_reconciler_moves_on)
    assert post(client, "/api/v1/files").status_code == 202
    assert col.docs[0]["status"] == "processing"
