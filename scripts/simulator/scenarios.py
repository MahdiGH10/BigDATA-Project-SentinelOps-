"""Attack scenarios. Each returns (events, incident). The events carry NO attack marker: the ground truth is the
incident description, written to the manifest only, so detection rules and ML cannot cheat."""
from __future__ import annotations

from datetime import datetime, timedelta

from .events import AUTH_SERVICES, FOREIGN_IPS, SENSITIVE_PATHS, World, event, login

DURATION = {"brute_force": 120, "sqli": 90, "port_scan": 90, "forbidden_country": 1, "sensitive_access": 240,
            "admin_abuse": 180, "volume_spike": 300, "silence": 3600}
SILENCED_SERVICE = "vpn-gateway"


def _incident(kind: str, alert: str, events: list[dict], **extra) -> dict:
    return {"type": kind, "expected_alert": alert, "events": len(events),
            "from": min(e["ts"] for e in events), "to": max(e["ts"] for e in events), **extra}


def brute_force(w: World, at: datetime):
    ip, user = w.ip(FOREIGN_IPS), w.rng.choice(w.admins)
    events = [login(w, at + timedelta(seconds=12 * i), "failure", user=user, src_ip=ip, service=AUTH_SERVICES[3],
                    level="ERROR" if i >= 5 else None,
                    msg="Account locked after repeated failures" if i >= 5 else "Invalid password") for i in range(8)]
    events.append(login(w, at + timedelta(seconds=110), "success", user=user, src_ip=ip, service=AUTH_SERVICES[3]))
    return events, _incident("brute_force", "brute force: 5 failures from one IP within 5 minutes; simulated block",
                             events, ip=ip, user=user, failures=8)


def sqli(w: World, at: datetime):
    ip = w.ip(FOREIGN_IPS)
    paths = ["/login?user=admin'--", "/login?id=1+OR+1=1", "/search?q='+UNION+SELECT+password+FROM+users--"]
    events = [event(w, at + timedelta(seconds=30 * i), "intrusion_detection", "sqli_attempt", "failure",
                    level="CRITICAL", service="ids", user="unknown", src_ip=ip, dst_ip=w.internal[0], dst_port=443,
                    url_path=path, msg="SQL injection signature matched") for i, path in enumerate(paths)]
    return events, _incident("sqli", "intrusion: SQL injection (CRITICAL)", events, ip=ip)


def port_scan(w: World, at: datetime):
    ip, target = w.ip(FOREIGN_IPS), w.internal[1]
    ports = w.rng.sample(range(20, 9000), 30)
    events = [event(w, at + timedelta(seconds=3 * i), "network", "firewall_deny", "failure", level="WARN",
                    service="firewall", user="-", src_ip=ip, dst_ip=target, dst_port=port, url_path="-",
                    msg="Connection denied by rule") for i, port in enumerate(ports)]
    return events, _incident("port_scan", "firewall: one IP denied on many ports", events, ip=ip, ports=len(ports))


def forbidden_country(w: World, at: datetime):
    ip, user = w.ip(FOREIGN_IPS), w.rng.choice(w.users)
    events = [login(w, at, "success", user=user, src_ip=ip, service=AUTH_SERVICES[1], msg="VPN login successful")]
    return events, _incident("forbidden_country", "SOC: successful login from a non-allowed country", events,
                             ip=ip, user=user)


def sensitive_access(w: World, at: datetime):
    user = w.rng.choice([u for u in w.users if u not in w.finance and u not in w.admins])
    ip = w.rng.choice(w.internal)
    events = [event(w, at + timedelta(seconds=40 * i), "database" if p.startswith("/db/") else "file",
                    "db_query" if p.startswith("/db/") else "file_download", "success", level="WARN",
                    service="database" if p.startswith("/db/") else "file-server", user=user, src_ip=ip,
                    dst_port=5432 if p.startswith("/db/") else 445, url_path=p, msg="Access granted")
              for i, p in enumerate(SENSITIVE_PATHS)]
    return events, _incident("sensitive_access", "sensitive access by an unusual user, outside office hours",
                             events, ip=ip, user=user)


def admin_abuse(w: World, at: datetime):
    user, ip = w.rng.choice(w.users[8:]), w.rng.choice(w.internal)
    steps = [("user_create", "iam", "WARN", "New account created"),
             ("role_change", "iam", "WARN", "Account granted administrator role"),
             ("log_disable", "configuration", "CRITICAL", "Audit logging disabled")]
    events = [event(w, at + timedelta(seconds=60 * i), cat, action, "success", level=level, service="admin-console",
                    user=user, src_ip=ip, dst_port=8443, url_path=f"/admin/{action}", msg=msg)
              for i, (action, cat, level, msg) in enumerate(steps)]
    return events, _incident("admin_abuse", "compliance: privilege escalation then audit logging disabled (CRITICAL)",
                             events, ip=ip, user=user)


def volume_spike(w: World, at: datetime, size: int = 600):
    events = [login(w, at + timedelta(seconds=w.rng.randrange(DURATION["volume_spike"])), "success")
              for _ in range(size)]
    return events, _incident("volume_spike", "anomaly: sudden increase of event volume", events)


INJECTORS = {f.__name__: f for f in (brute_force, sqli, port_scan, forbidden_country, sensitive_access,
                                     admin_abuse, volume_spike)}
NAMES = ["baseline", *INJECTORS, "silence"]
DESCRIPTIONS = {
    "baseline": "normal traffic of all five log types", "brute_force": "8 failed logins from one IP, then a success",
    "sqli": "SQL injection payloads", "port_scan": "one IP denied on 30 ports",
    "forbidden_country": "successful login from a non-allowed country",
    "sensitive_access": "confidential files and databases read by an unusual user",
    "admin_abuse": "account created, made admin, audit logging disabled",
    "volume_spike": "600 events within 5 minutes", "silence": f"{SILENCED_SERVICE} stops logging for an hour",
}
