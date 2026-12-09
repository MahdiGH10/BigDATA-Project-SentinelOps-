"""The Scenario C simulator (SCRUM-20): determinism, scenario properties, files and manifest."""
import io
import json
import socket
import sys
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
if not (SCRIPTS / "simulator").is_dir():
    pytest.skip("repository root not mounted", allow_module_level=True)
pytest.importorskip("faker")
sys.path.insert(0, str(SCRIPTS))

from simulator import events, output, scenarios, stream
from simulator.__main__ import main

from app.services.validation import validate_stream

END = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)
ALL = scenarios.NAMES
FORMATS = {"authentication_events.csv": "csv", "firewall_ids_events.jsonl": "jsonl", "system_audit.txt": "txt"}


def build(names, count=1500, seed=7, days=7):
    return output.build(list(names), count, days, seed, END)


def one(incidents, kind):
    return next(i for i in incidents if i["type"] == kind)


def test_same_seed_gives_byte_identical_files(tmp_path):
    for name in ("a", "b"):
        output.write(tmp_path / name, ALL, 500, 3, 11, END)
    for path in (tmp_path / "a").iterdir():
        assert path.read_bytes() == (tmp_path / "b" / path.name).read_bytes(), path.name
    output.write(tmp_path / "c", ALL, 500, 3, 12, END)
    assert (tmp_path / "c" / "system_audit.txt").read_bytes() != (tmp_path / "a" / "system_audit.txt").read_bytes()


def test_baseline_has_all_five_log_types_and_no_incident():
    found, incidents = build(["baseline"])
    assert len(found) == 1500 and incidents == []
    assert {e["category"] for e in found} == set(events.DATASET)
    assert {events.DATASET[e["category"]] for e in found} == {"auth", "network", "audit"}
    assert all(END - timedelta(days=7) <= e["ts"] <= END for e in found)


def test_nothing_is_ever_in_the_future():
    for seed in range(15):
        found, _ = build(ALL, count=50, seed=seed, days=1)
        assert max(e["ts"] for e in found) <= END


def test_brute_force_really_has_five_failures_within_five_minutes():
    found, incidents = build(["brute_force"])
    incident = one(incidents, "brute_force")
    mine = [e for e in found if e["src_ip"] == incident["ip"] and e["user"] == incident["user"]]
    failures = sorted(e["ts"] for e in mine if e["outcome"] == "failure")
    assert len(failures) >= 5 and failures[4] - failures[0] <= timedelta(minutes=5)
    assert mine[-1]["outcome"] == "success" and mine[-1]["ts"] > failures[-1]


def test_each_scenario_plants_what_it_says():
    found, incidents = build(ALL)
    by_ip = lambda kind: [e for e in found if e["src_ip"] == one(incidents, kind)["ip"]]
    assert any("UNION" in e["url_path"] and e["level"] == "CRITICAL" for e in by_ip("sqli"))
    assert len({e["dst_port"] for e in by_ip("port_scan") if e["action"] == "firewall_deny"}) >= 30
    geo = one(incidents, "forbidden_country")
    assert any(geo["ip"].startswith(p) for p in events.FOREIGN_IPS)
    sensitive = one(incidents, "sensitive_access")
    assert sensitive["from"].hour == 2 and sensitive["from"] <= END
    assert "log_disable" in {e["action"] for e in by_ip("admin_abuse")}
    assert one(incidents, "volume_spike")["events"] == 600
    assert {i["type"] for i in incidents} == set(ALL) - {"baseline"}


def test_silence_leaves_a_real_gap():
    found, incidents = build(ALL, count=4000, days=1)
    gap = one(incidents, "silence")
    assert not [e for e in found if e["service"] == gap["service"] and gap["from"] <= e["ts"] <= gap["to"]]
    assert any(e["service"] == gap["service"] for e in found)


def test_events_carry_no_attack_marker():
    found, _ = build(ALL)
    allowed = set(events.FIELDS) | {"category", "dst_ip"}
    assert all(set(e) <= allowed for e in found)


def test_files_pass_the_upload_validator_and_match_the_manifest(tmp_path):
    manifest = output.write(tmp_path, ALL, 800, 5, 3, END)
    for name, fmt in FORMATS.items():
        for variant in (name, name.replace(".", "_malformed.")):
            info = manifest["files"][variant]
            result = validate_stream(io.BytesIO((tmp_path / variant).read_bytes()), fmt)
            assert (result.rows_total, result.rows_invalid) == (info["events"] + info["malformed"], info["malformed"]), variant
    assert json.loads((tmp_path / "manifest.json").read_text()) == manifest


def test_reference_manifest_is_up_to_date(tmp_path):
    reference = SCRIPTS.parent / "datasets" / "expected-incidents" / "reference-seed42.json"
    expected = json.loads(reference.read_text())
    end = datetime.fromisoformat(expected["end"])
    actual = output.write(tmp_path, expected["scenarios"], expected["count"], expected["days"], expected["seed"], end)
    assert actual == expected


@pytest.mark.parametrize("argv", [["generate", "--scenario", "nope"], ["generate", "--end", "2999-01-01"],
                                  ["generate", "--days", "0"]])
def test_bad_arguments_fail_cleanly(argv, tmp_path):
    assert main([*argv, "--out", str(tmp_path / "x")]) == 2


@pytest.mark.parametrize("count", [None, 1, 3])
def test_stream_sends_json_lines_over_tcp(count):
    received = bytearray()
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen()

    def accept():
        conn, _ = server.accept()
        with conn:
            while chunk := conn.recv(65536):
                received.extend(chunk)

    thread = threading.Thread(target=accept)
    thread.start()
    sent = stream.run("127.0.0.1", server.getsockname()[1], ["baseline", "forbidden_country"], 20, 1.0, 5, count=count)
    thread.join(5)
    server.close()
    lines = [json.loads(line) for line in received.decode().splitlines()]
    assert len(lines) == sent
    if count is None:
        assert 10 <= sent <= 30
    else:
        assert sent == count
    assert any(line["msg"] == "VPN login successful" for line in lines)
