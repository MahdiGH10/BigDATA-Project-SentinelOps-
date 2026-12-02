#!/usr/bin/env python3
"""Synthetic authentication logs for SentinelOps (CSV / JSONL / TXT), with Scenario C attack patterns.

Usage:
  python scripts/gen_logs.py --out data/samples --n 2000 --seed 42
  python scripts/gen_logs.py --stream --host localhost --port 5044 --rate 5   # live (module H, SCRUM-43)

Planted scenarios (so alerts and dashboards have something real to find):
  * brute force: one public IP, 8 failed logins on one account within 2 minutes, then a success
  * foreign login: successful login from a country outside ALLOWED_COUNTRIES
  * SQLi probe: failed login with a SQL injection payload in the path (level CRITICAL)
  * account lockout during the brute force (level ERROR) and ~2 % authentication backend timeouts (ERROR)
  * a few malformed lines (to exercise parse-error handling / rejected counts)
"""
from __future__ import annotations

import argparse
import csv
import json
import random
import socket
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

FIELDS = ["ts", "level", "service", "host_name", "action", "outcome",
          "src_ip", "user", "dst_port", "url_path", "msg"]
USERS = ["alice", "bob", "charlie", "dina", "emna", "farah", "admin", "svc-backup"]
SERVICES = [("auth-service", "/login", 443), ("vpn-gateway", "/vpn/auth", 443),
            ("ssh", "/ssh", 22), ("admin-portal", "/admin/login", 8443)]
HOSTS = ["web-01", "web-02", "vpn-01", "bastion-01"]
# Public ranges from large allocations so GeoIP can resolve them; private ones stay country-less.
OFFICE_IPS = ["41.226.12.", "197.14.55.", "102.157.8."]           # typically TN
FOREIGN_IPS = ["185.220.101.", "45.155.205.", "91.240.118.", "5.188.62."]
PRIVATE_IPS = ["10.0.1.", "192.168.10."]


def ip(prefixes: list[str]) -> str:
    return random.choice(prefixes) + str(random.randint(2, 254))


def event(ts: datetime, *, user=None, ip_addr=None, outcome=None, action="login",
          service=None, path=None, msg=None, level=None) -> dict:
    svc, default_path, port = service or random.choice(SERVICES)
    outcome = outcome or random.choices(["success", "failure"], weights=[85, 15])[0]
    user = user or random.choice(USERS)
    level = level or ("INFO" if outcome == "success" else "WARN")
    return {
        "ts": ts.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "level": level,
        "service": svc,
        "host_name": random.choice(HOSTS),
        "action": action,
        "outcome": outcome,
        "src_ip": ip_addr or ip(random.choice([OFFICE_IPS, OFFICE_IPS, PRIVATE_IPS])),
        "user": user,
        "dst_port": port,
        "url_path": path or default_path,
        "msg": msg or ("Login successful" if outcome == "success" else "Invalid password"),
    }


def build(n: int, start: datetime) -> list[dict]:
    events, t = [], start
    for _ in range(n):
        t += timedelta(seconds=random.randint(5, 90))
        action = random.choices(["login", "logout", "mfa"], weights=[80, 12, 8])[0]
        if random.random() < 0.02:  # the backend sometimes fails: a real error, not a wrong password
            events.append(event(t, action=action, outcome="failure", level="ERROR", msg="Authentication backend timeout"))
        else:
            events.append(event(t, action=action))

    # brute force
    attacker, victim, bt = ip(FOREIGN_IPS), "admin", start + timedelta(hours=3)
    for i in range(8):
        locked = i >= 5  # after five failures the account is locked
        events.append(event(bt + timedelta(seconds=12 * i), user=victim, ip_addr=attacker,
                            outcome="failure", service=SERVICES[3], level="ERROR" if locked else None,
                            msg="Account locked after repeated failures" if locked else "Invalid password"))
    events.append(event(bt + timedelta(seconds=110), user=victim, ip_addr=attacker,
                        outcome="success", service=SERVICES[3], msg="Login successful"))
    # foreign successful login
    events.append(event(start + timedelta(hours=5), user="bob", ip_addr=ip(FOREIGN_IPS),
                        outcome="success", service=SERVICES[1], msg="VPN login successful"))
    # SQLi probe
    events.append(event(start + timedelta(hours=6), user="unknown", ip_addr=ip(FOREIGN_IPS),
                        outcome="failure", path="/login?user=admin'--",
                        msg="Rejected credentials: SQL syntax in username", level="CRITICAL"))
    events.sort(key=lambda e: e["ts"])
    return events


def txt_line(e: dict) -> str:
    return (f'{e["ts"]} {e["level"]} {e["service"]} {e["host_name"]} {e["action"]} {e["outcome"]} '
            f'user={e["user"]} ip={e["src_ip"]} port={e["dst_port"]} path={e["url_path"]} msg="{e["msg"]}"')


def write_files(events: list[dict], out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    with open(out / "auth_sample.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(events)
    with open(out / "auth_sample.jsonl", "w") as f:
        f.writelines(json.dumps(e) + "\n" for e in events)
        f.write("{not valid json\n")                       # 1 rejected row on purpose
    with open(out / "auth_sample.txt", "w") as f:
        f.writelines(txt_line(e) + "\n" for e in events)
        f.write("garbage line that matches no pattern\n")   # 1 rejected row on purpose
    print(f"wrote {len(events)} events x 3 formats → {out}/auth_sample.(csv|jsonl|txt)")


def stream(host: str, port: int, rate: float) -> None:
    with socket.create_connection((host, port)) as s:
        print(f"streaming to {host}:{port} at ~{rate}/s (Ctrl+C to stop)")
        while True:
            e = event(datetime.now(UTC))
            if random.random() < 0.03:  # occasional brute-force burst
                bad = ip(FOREIGN_IPS)
                for _ in range(6):
                    b = event(datetime.now(UTC), user="admin", ip_addr=bad, outcome="failure")
                    s.sendall((json.dumps(b) + "\n").encode())
            s.sendall((json.dumps(e) + "\n").encode())
            time.sleep(1 / rate)


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--out", default="data/samples")
    p.add_argument("--n", type=int, default=2000)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--days", type=int, default=3, help="spread events over the last N days")
    p.add_argument("--stream", action="store_true")
    p.add_argument("--host", default="localhost")
    p.add_argument("--port", type=int, default=5044)
    p.add_argument("--rate", type=float, default=5)
    a = p.parse_args()
    random.seed(a.seed)
    if a.stream:
        stream(a.host, a.port, a.rate)
    else:
        start = datetime.now(UTC).replace(microsecond=0) - timedelta(days=a.days)
        write_files(build(a.n, start), Path(a.out))


if __name__ == "__main__":
    main()
