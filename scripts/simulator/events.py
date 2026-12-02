"""Building blocks: the event shape, the five log types and normal (baseline) traffic. All data is fictional."""
from __future__ import annotations

import random
from datetime import datetime, timedelta

from faker import Faker

FIELDS = ["ts", "level", "service", "host_name", "action", "outcome", "src_ip", "user", "dst_port", "url_path", "msg"]
# which dataset each category is written to
DATASET = {"authentication": "auth", "intrusion_detection": "network", "network": "network",
           "file": "audit", "database": "audit", "configuration": "audit", "iam": "audit"}

OFFICE_IPS = ["41.226.12.", "197.14.55.", "102.157.8."]            # Tunisian public ranges (allowed)
FOREIGN_IPS = ["185.220.101.", "45.155.205.", "5.188.62."]         # resolve outside the allowed countries
PRIVATE_IPS = ["10.0.1.", "192.168.10."]
AUTH_SERVICES = [("auth-service", "/login", 443), ("vpn-gateway", "/vpn/auth", 443),
                 ("ssh", "/ssh", 22), ("admin-portal", "/admin/login", 8443)]
SENSITIVE_PATHS = ["/confidential/salaries.xlsx", "/confidential/contracts.pdf", "/db/payroll", "/db/customers"]
NORMAL_PATHS = ["/shared/handbook.pdf", "/shared/planning.xlsx", "/db/inventory", "/projects/roadmap.md"]


class World:
    """Fictional company: users, servers and a seeded random source."""

    def __init__(self, seed: int):
        self.rng = random.Random(seed)
        fake = Faker("fr_FR")
        fake.seed_instance(seed)
        names: dict[str, None] = {}
        while len(names) < 24:
            names[fake.unique.user_name()] = None
        self.users = list(names)
        self.admins = self.users[:3]
        self.finance = self.users[3:7]  # the only people expected to open confidential files
        self.hosts = [f"{role}-{i:02d}" for role in ("web", "vpn", "bastion", "db") for i in (1, 2)]
        self.internal = [self.ip(PRIVATE_IPS) for _ in range(40)]

    def ip(self, prefixes: list[str]) -> str:
        return self.rng.choice(prefixes) + str(self.rng.randint(2, 254))

    def client_ip(self) -> str:
        return self.ip(OFFICE_IPS) if self.rng.random() < 0.6 else self.rng.choice(self.internal)


def event(world: World, ts: datetime, category: str, action: str, outcome: str, *, level: str = "INFO",
          service: str, user: str, src_ip: str, dst_port: int, url_path: str, msg: str,
          dst_ip: str | None = None, host: str | None = None) -> dict:
    out = {"ts": ts, "level": level, "service": service, "host_name": host or world.rng.choice(world.hosts),
           "action": action, "outcome": outcome, "src_ip": src_ip, "user": user, "dst_port": dst_port,
           "url_path": url_path, "msg": msg, "category": category}
    if dst_ip:
        out["dst_ip"] = dst_ip
    return out


def login(world: World, ts: datetime, outcome: str, *, user: str | None = None, src_ip: str | None = None,
          service: tuple | None = None, level: str | None = None, msg: str | None = None) -> dict:
    name, path, port = service or world.rng.choice(AUTH_SERVICES)
    return event(world, ts, "authentication", "login", outcome,
                 level=level or ("INFO" if outcome == "success" else "WARN"), service=name,
                 user=user or world.rng.choice(world.users), src_ip=src_ip or world.client_ip(), dst_port=port,
                 url_path=path, msg=msg or ("Login successful" if outcome == "success" else "Invalid password"))


# ---- normal traffic, one function per log type -------------------------------------------------------------
def _authentication(w: World, ts: datetime) -> dict:
    r = w.rng.random()
    if r < 0.02:
        return login(w, ts, "failure", level="ERROR", msg="Authentication backend timeout")
    e = login(w, ts, "success" if w.rng.random() < 0.9 else "failure")
    if r > 0.85:
        e["action"] = w.rng.choice(["logout", "mfa", "password_change"])
        if e["outcome"] == "success":
            e["msg"] = f"{e['action']} successful"
    return e


def _firewall(w: World, ts: datetime) -> dict:
    allowed = w.rng.random() < 0.92
    return event(w, ts, "network", "firewall_allow" if allowed else "firewall_deny", "success" if allowed else "failure",
                 level="INFO" if allowed else "WARN", service="firewall", user="-", src_ip=w.client_ip(),
                 dst_ip=w.rng.choice(w.internal), dst_port=w.rng.choice([443, 443, 80, 22, 5432]), url_path="-",
                 msg="Connection allowed" if allowed else "Connection denied by rule")


def _ids(w: World, ts: datetime) -> dict:
    return event(w, ts, "intrusion_detection", "ids_alert", "failure", level="WARN", service="ids", user="-",
                 src_ip=w.ip(OFFICE_IPS), dst_ip=w.rng.choice(w.internal), dst_port=443, url_path="-",
                 msg=w.rng.choice(["Unusual user agent", "TLS version below policy", "ICMP sweep (low)"]))


def _access(w: World, ts: datetime) -> dict:
    sensitive = w.rng.random() < 0.15
    path = w.rng.choice(SENSITIVE_PATHS if sensitive else NORMAL_PATHS)
    database = path.startswith("/db/")
    action = "db_query" if database else w.rng.choice(["file_read", "file_read", "file_download"])
    return event(w, ts, "database" if database else "file", action, "success",
                 service="database" if database else "file-server",
                 user=w.rng.choice(w.finance if sensitive else w.users), src_ip=w.rng.choice(w.internal),
                 dst_port=5432 if database else 445, url_path=path, msg="Access granted")


def _admin(w: World, ts: datetime) -> dict:
    action, category = w.rng.choice([("config_change", "configuration"), ("user_create", "iam"), ("role_change", "iam")])
    return event(w, ts, category, action, "success", service="admin-console", user=w.rng.choice(w.admins),
                 src_ip=w.rng.choice(w.internal), dst_port=8443, url_path=f"/admin/{action}",
                 msg=f"Planned {action.replace('_', ' ')}")


_KINDS = [(_authentication, 55), (_firewall, 25), (_access, 15), (_ids, 3), (_admin, 2)]


def baseline_event(world: World, ts: datetime) -> dict:
    maker = world.rng.choices([k for k, _ in _KINDS], weights=[w for _, w in _KINDS])[0]
    return maker(world, ts)


def baseline(world: World, count: int, start: datetime, end: datetime) -> list[dict]:
    """`count` events between start and end, busier during office hours (day/night rhythm)."""
    span = int((end - start).total_seconds())
    out: list[dict] = []
    while len(out) < count:
        ts = start + timedelta(seconds=world.rng.randrange(span + 1))
        if world.rng.random() < (1.0 if 8 <= ts.hour < 18 else 0.2):
            out.append(baseline_event(world, ts))
    return out
