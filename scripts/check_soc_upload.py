"""Measure a synthetic five-family CSV upload against a local SentinelOps stack."""

import argparse
import csv
import io
import json
import time
from datetime import UTC, datetime
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from uuid import uuid4

FIELDS = "ts level service host_name action outcome src_ip user dst_port url_path msg".split()
FAMILIES = (
    ("authentication", "login", "authentication"),
    ("intrusion", "brute_force", "intrusion_detection"),
    ("sensitive-access", "file_read", "file"),
    ("firewall", "firewall_deny", "network"),
    ("compliance-audit", "config_change", "configuration"),
)
ROWS_PER_FAMILY = 1000


def request(base: str, path: str, **kwargs) -> dict:
    with urlopen(Request(base + path, **kwargs), timeout=10) as response:
        return json.load(response)


def upload(base: str) -> dict:
    marker = uuid4().hex
    now = datetime.now(UTC).isoformat(timespec="seconds")
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(FIELDS)
    for service, action, _ in FAMILIES:
        for number in range(ROWS_PER_FAMILY):
            writer.writerow([
                now, "INFO", service, "soc-acceptance", action,
                "failure" if action in {"login", "brute_force", "firewall_deny"} else "success",
                "192.0.2.54", f"synthetic-{number}", 443, "/demo", f"Acceptance fixture {marker}",
            ])
    prefix = (
        f"--{marker}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"soc-{marker}.csv\"\r\n"
        "Content-Type: text/csv\r\n\r\n"
    )
    return request(
        base, "/api/v1/files",
        data=(prefix + output.getvalue() + f"\r\n--{marker}--\r\n").encode(),
        headers={"Content-Type": f"multipart/form-data; boundary={marker}"},
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://localhost:8000")
    args = parser.parse_args()
    base = args.base_url.rstrip("/")
    submitted = time.monotonic()
    receipt = upload(base)
    accepted = time.monotonic()
    total = len(FAMILIES) * ROWS_PER_FAMILY
    if receipt["rows_total"] != total or receipt["rows_invalid"] != 0:
        raise RuntimeError(f"Unexpected upload counts: {receipt}")
    file_id = receipt["id"]
    query = urlencode({"file_id": file_id, "record": "false"})
    while time.monotonic() - accepted < 120:
        result = request(base, f"/api/v1/logs?{query}")
        if result["total"] == total:
            break
        time.sleep(0.25)
    else:
        raise RuntimeError(f"Upload {file_id} did not reach {total} searchable rows in 120 seconds")
    searchable = time.monotonic()
    while time.monotonic() - accepted < 150:
        metadata = request(base, f"/api/v1/files/{file_id}")
        if metadata["status"] == "indexed":
            break
        if metadata["status"] in {"failed", "partial"}:
            raise RuntimeError(f"Upload did not finish cleanly: {metadata}")
        time.sleep(0.25)
    else:
        raise RuntimeError(f"Upload {file_id} did not reach indexed status in 150 seconds")
    reconciled = time.monotonic()
    if (metadata["rows_indexed"], metadata["rows_rejected"], metadata["format"]) != (total, 0, "csv"):
        raise RuntimeError(f"Unexpected indexed metadata: {metadata}")

    for service, action, category in FAMILIES:
        params = urlencode({"file_id": file_id, "service": service, "record": "false"})
        family = request(base, f"/api/v1/logs?{params}")
        if family["total"] != ROWS_PER_FAMILY or any(
            (row["event"]["action"], row["event"]["category"]) != (action, category)
            for row in family["items"]
        ):
            raise RuntimeError(f"Unexpected counts or sampled events for {service}")
    print(json.dumps({
        "file_id": file_id, "accepted_rows": total, "searchable_rows": result["total"],
        "rejected_rows": metadata["rows_rejected"], "families": len(FAMILIES),
        "submit_to_receipt_s": round(accepted - submitted, 3),
        "receipt_to_search_s": round(searchable - accepted, 3),
        "receipt_to_indexed_status_s": round(reconciled - accepted, 3),
    }, indent=2))


if __name__ == "__main__":
    main()
