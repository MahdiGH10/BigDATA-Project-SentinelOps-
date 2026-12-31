"""Alert notifications (Module G): a durable outbox in MongoDB, cooldown, retries, e-mail and webhook senders.

Why an outbox: the detector stores an incident, and this service turns every incident into one notification per configured
channel. Notifications are rows in `notifications`, written idempotently (_id = "<incident>:<channel>"), so a crash or a replay
cannot enqueue a second row for the same incident and channel. An unconfirmed send can be retried. A row is `pending` until a sender succeeds (`sent`), runs out of attempts (`failed`), or is
held back by the cooldown (`suppressed`: kept for the audit trail, never delivered).
"""
from __future__ import annotations

import hashlib
import html
import json
import logging
import smtplib
import ssl
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

LOG = logging.getLogger("sentinelops.notify")

CHANNELS = ("email", "webhook")
WEBHOOK_FORMATS = ("generic", "slack", "discord", "teams")
MAX_ATTEMPTS = 5
BACKOFF_BASE_S = 30
BACKOFF_MAX_S = 3600
LEASE_S = 60            # a notification being sent is reserved this long; after that another tick may retry it
ENQUEUE_LOOKBACK = timedelta(hours=24)
RULE_LABELS = {
    "failed-logins-per-ip": "Tentatives de connexion répétées",
    "login-from-disallowed-country": "Connexion depuis un pays non autorisé",
}
SEVERITY_LABELS = {"low": "Faible", "medium": "Moyenne", "high": "Élevée", "critical": "Critique"}
SEVERITY_COLORS = {"low": "2eb67d", "medium": "e8a33d", "high": "d9534f", "critical": "8b1e3f"}


class DeliveryError(Exception):
    """A sender could not deliver. `retryable=False` means trying again cannot help (a wrong URL, a rejected recipient)."""

    def __init__(self, message: str, *, retryable: bool = True) -> None:
        super().__init__(message)
        self.retryable = retryable


# ---- configuration ----------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Settings:
    base_url: str = "http://localhost:8000"
    cooldown_s: int = 900
    smtp_host: str = ""
    smtp_port: int = 1025
    smtp_from: str = "sentinelops@localhost"
    smtp_to: tuple[str, ...] = ()
    smtp_user: str = ""
    smtp_password: str = field(default="", repr=False)
    smtp_starttls: bool = False
    webhook_url: str = field(default="", repr=False)
    webhook_format: str = "generic"
    backoff_base_s: int = BACKOFF_BASE_S

    @classmethod
    def from_env(cls, env: Any) -> Settings:
        def get(name: str, default: str = "") -> str:
            return (env.get(name) or default).strip()

        try:
            cooldown, port = int(get("NOTIFY_COOLDOWN_SECONDS", "900")), int(get("NOTIFY_SMTP_PORT", "1025"))
        except ValueError as exc:
            raise ValueError("NOTIFY_COOLDOWN_SECONDS and NOTIFY_SMTP_PORT must be integers") from exc
        if not 0 <= cooldown <= 86400:
            raise ValueError("NOTIFY_COOLDOWN_SECONDS must be between 0 and 86400")
        if not 1 <= port <= 65535:
            raise ValueError("NOTIFY_SMTP_PORT must be a valid port")
        recipients = tuple(item.strip() for item in get("NOTIFY_SMTP_TO").split(",") if item.strip())
        if get("NOTIFY_SMTP_HOST") and not recipients:
            raise ValueError("NOTIFY_SMTP_TO is required when NOTIFY_SMTP_HOST is set")
        if any("@" not in item or any(c in item for c in "\r\n <>") for item in recipients):
            raise ValueError("NOTIFY_SMTP_TO must be a comma-separated list of plain addresses")
        fmt, url = get("NOTIFY_WEBHOOK_FORMAT", "generic").lower(), get("NOTIFY_WEBHOOK_URL")
        if fmt not in WEBHOOK_FORMATS:
            raise ValueError(f"NOTIFY_WEBHOOK_FORMAT must be one of {', '.join(WEBHOOK_FORMATS)}")
        if url and urlsplit(url).scheme not in ("http", "https"):
            raise ValueError("NOTIFY_WEBHOOK_URL must start with http:// or https://")
        return cls(
            base_url=get("PUBLIC_BASE_URL", "http://localhost:8000").rstrip("/"), cooldown_s=cooldown,
            smtp_host=get("NOTIFY_SMTP_HOST"), smtp_port=port, smtp_from=get("NOTIFY_SMTP_FROM", "sentinelops@localhost"),
            smtp_to=recipients, smtp_user=get("NOTIFY_SMTP_USER"), smtp_password=env.get("NOTIFY_SMTP_PASSWORD") or "",
            smtp_starttls=get("NOTIFY_SMTP_STARTTLS", "0") == "1", webhook_url=url, webhook_format=fmt,
        )

    def channels(self) -> tuple[str, ...]:
        return tuple(name for name, on in (("email", bool(self.smtp_host)), ("webhook", bool(self.webhook_url))) if on)

    def public_summary(self) -> dict[str, Any]:
        """What the web page may show: where notifications go, never a password or a token-bearing URL path."""
        return {
            "cooldown_s": self.cooldown_s,
            "email": {"configured": bool(self.smtp_host), "target": f"{self.smtp_host}:{self.smtp_port}" if self.smtp_host else None,
                      "recipients": len(self.smtp_to)},
            "webhook": {"configured": bool(self.webhook_url), "format": self.webhook_format,
                        "target": urlsplit(self.webhook_url).netloc or None},
        }


# ---- message content ----------------------------------------------------------------------------------------------
def _utc(value: Any) -> Any:
    """MongoDB hands back naive datetimes (they are UTC) unless the client is tz_aware: treat naive as UTC, never as local."""
    return value.replace(tzinfo=UTC) if isinstance(value, datetime) and value.tzinfo is None else value


def _iso(value: Any) -> str:
    value = _utc(value)
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ") if isinstance(value, datetime) else str(value or "")


def links(base: str, incident: dict[str, Any]) -> dict[str, str]:
    start, end = _utc(incident.get("window_start")), _utc(incident.get("window_end"))
    if isinstance(start, datetime) and isinstance(end, datetime):
        if end <= start:  # a single event: show the few minutes around it
            start, end = start - timedelta(minutes=5), start + timedelta(minutes=5)
        query = urlencode({"ip": incident.get("source_ip", ""), "from": _iso(start), "to": _iso(end)})
    else:
        query = urlencode({"ip": incident.get("source_ip", "")})
    return {"incident": f"{base}/incidents/{quote(str(incident['_id']), safe=':')}", "search": f"{base}/search?{query}"}


def describe(incident: dict[str, Any]) -> dict[str, str]:
    severity = incident.get("severity", "medium")
    rule = RULE_LABELS.get(incident.get("rule", ""), str(incident.get("rule", "règle inconnue")))
    where = f" ({incident['country']})" if incident.get("country") else ""
    return {
        "title": f"[{SEVERITY_LABELS.get(severity, severity)}] {rule}",
        "severity": severity,
        "summary": f"{rule} · IP {incident.get('source_ip', '?')}{where} · {len(incident.get('event_ids', []))} événement(s)",
        "window": f"{_iso(incident.get('window_start'))} → {_iso(incident.get('window_end'))}",
    }


def sample_incident(now: datetime) -> dict[str, Any]:
    """The stand-in incident a test notification describes. It is never stored as a real incident."""
    return {"_id": "test-notification", "rule": "notification-test", "severity": "low", "source_ip": "192.0.2.1",
            "window_start": now, "window_end": now, "event_ids": [], "simulated": True}


def render_email(settings: Settings, incident: dict[str, Any], *, test: bool = False) -> EmailMessage:
    info, url = describe(incident), links(settings.base_url, incident)
    prefix = "[TEST] " if test else ""
    text = (f"{prefix}{info['title']}\n\n{info['summary']}\nFenêtre (UTC) : {info['window']}\n\n"
            f"Ouvrir l'incident : {url['incident']}\nRechercher les logs : {url['search']}\n")
    body = (f"<h2 style=\"margin:0 0 8px\">{html.escape(prefix + info['title'])}</h2><p>{html.escape(info['summary'])}</p>"
            f"<p>Fenêtre (UTC) : {html.escape(info['window'])}</p>"
            f"<p><a href=\"{html.escape(url['incident'])}\">Ouvrir l'incident</a> · "
            f"<a href=\"{html.escape(url['search'])}\">Rechercher les logs</a></p>")
    message = EmailMessage()
    message["Subject"] = prefix + info["title"] + f" — {incident.get('source_ip', '')}"
    message["From"], message["To"] = settings.smtp_from, ", ".join(settings.smtp_to)
    message["Date"], message["Message-ID"] = formatdate(localtime=False), make_msgid(domain="sentinelops.local")
    message["X-SentinelOps-Severity"] = info["severity"]
    message.set_content(text)
    message.add_alternative(f"<html><body style=\"font-family:sans-serif\">{body}</body></html>", subtype="html")
    return message


def webhook_payload(settings: Settings, incident: dict[str, Any], *, test: bool = False) -> dict[str, Any]:
    info, url = describe(incident), links(settings.base_url, incident)
    headline = ("[TEST] " if test else "") + info["title"]
    line = f"{headline}\n{info['summary']}\nFenêtre (UTC) : {info['window']}\n{url['incident']}"
    match settings.webhook_format:
        case "slack":
            return {"text": f"*{headline}*\n{info['summary']}\nFenêtre (UTC) : {info['window']}\n<{url['incident']}|Ouvrir l'incident>"}
        case "discord":
            return {"content": line[:1900]}
        case "teams":
            return {"@type": "MessageCard", "@context": "http://schema.org/extensions", "summary": headline,
                    "themeColor": SEVERITY_COLORS.get(info["severity"], "999999"), "title": headline,
                    "text": f"{info['summary']}<br>Fenêtre (UTC) : {info['window']}<br>{url['incident']}"}
    return {"event": "incident.created", "test": test, "title": headline, "severity": info["severity"],
            "rule": incident.get("rule"), "source_ip": incident.get("source_ip"), "country": incident.get("country"),
            "window_start": _iso(incident.get("window_start")), "window_end": _iso(incident.get("window_end")),
            "events": len(incident.get("event_ids", [])), "simulated": bool(incident.get("simulated")), "links": url}


# ---- senders --------------------------------------------------------------------------------------------------------
class EmailSender:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def send(self, incident: dict[str, Any], *, test: bool = False, delivery_id: str | None = None) -> None:
        cfg = self.settings
        try:
            message = render_email(cfg, incident, test=test)
            if delivery_id:
                message.replace_header("Message-ID", f"<{delivery_id}@sentinelops.local>")
            with smtplib.SMTP(cfg.smtp_host, cfg.smtp_port, timeout=10) as smtp:
                if cfg.smtp_starttls:
                    smtp.starttls(context=ssl.create_default_context())
                if cfg.smtp_user:
                    smtp.login(cfg.smtp_user, cfg.smtp_password)
                refused = smtp.send_message(message)
        except smtplib.SMTPRecipientsRefused as exc:
            raise DeliveryError("every recipient was refused", retryable=False) from exc
        except (smtplib.SMTPException, OSError) as exc:
            raise DeliveryError(f"smtp: {type(exc).__name__}") from exc
        if refused:
            raise DeliveryError("some recipients were refused", retryable=False)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any):  # a webhook must answer itself, not bounce us elsewhere
        return None


class WebhookSender:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def send(self, incident: dict[str, Any], *, test: bool = False, delivery_id: str | None = None) -> None:
        body = json.dumps(webhook_payload(self.settings, incident, test=test)).encode()
        request = urllib.request.Request(self.settings.webhook_url, data=body, method="POST", headers={
            "Content-Type": "application/json", "User-Agent": "SentinelOps-Notifier/1"})
        if delivery_id:
            request.add_header("Idempotency-Key", delivery_id)
        try:
            with urllib.request.build_opener(_NoRedirect).open(request, timeout=5) as response:
                if not 200 <= response.status < 300:
                    raise DeliveryError(f"webhook answered {response.status}")
        except urllib.error.HTTPError as exc:
            exc.close()
            raise DeliveryError(f"webhook answered {exc.code}", retryable=exc.code in (408, 425, 429) or exc.code >= 500) from exc
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise DeliveryError(f"webhook: {type(exc).__name__}") from exc


def make_senders(settings: Settings) -> dict[str, Any]:
    senders: dict[str, Any] = {}
    if settings.smtp_host:
        senders["email"] = EmailSender(settings)
    if settings.webhook_url:
        senders["webhook"] = WebhookSender(settings)
    return senders


# ---- outbox ------------------------------------------------------------------------------------------------------------
def setup(db: Any) -> None:
    n = db["notifications"]
    db["incidents"].create_index([("created_at", 1), ("_id", 1)])
    n.create_index("incident_id")
    n.create_index([("status", 1), ("next_attempt_at", 1)])
    n.create_index([("rule", 1), ("source_ip", 1), ("channel", 1), ("incident_created_at", -1)])
    n.create_index("expires_at", expireAfterSeconds=0)


def backoff(failures: int, base: int = BACKOFF_BASE_S) -> timedelta:
    return timedelta(seconds=min(base * 2 ** max(failures - 1, 0), BACKOFF_MAX_S))


def _scrub(text: str, settings: Settings) -> str:
    """An error text goes into MongoDB and onto a web page: remove anything secret and keep it short."""
    for secret in (settings.smtp_password, settings.webhook_url):
        if secret:
            text = text.replace(secret, "***")
    return text[:200]


def enqueue_missing(db: Any, settings: Settings, now: datetime) -> int:
    """Create the notification rows of recent incidents that have none yet. Safe to run as often as you like."""
    channels = settings.channels()
    if not channels:
        return 0
    created = 0
    # Apply the batch limit after excluding incidents with all channels recorded.
    # Otherwise a full first batch prevents newer incidents from ever being queued.
    incidents = db["incidents"].aggregate([
        {"$match": {"created_at": {"$gte": now - ENQUEUE_LOOKBACK}}},
        {"$sort": {"created_at": 1, "_id": 1}},
        {"$lookup": {
            "from": "notifications", "localField": "_id", "foreignField": "incident_id",
            "pipeline": [{"$project": {"channel": 1, "_id": 0}}], "as": "deliveries",
        }},
        {"$match": {"$expr": {"$not": [{"$setIsSubset": [list(channels), "$deliveries.channel"]}]}}},
        {"$limit": 500},
        {"$unset": "deliveries"},
    ])
    for incident in incidents:
        for channel in channels:
            row_id = f"{incident['_id']}:{channel}"
            started = incident["created_at"]
            held = settings.cooldown_s > 0 and db["notifications"].find_one({
                "rule": incident["rule"], "source_ip": incident.get("source_ip"), "channel": channel, "_id": {"$ne": row_id},
                "status": {"$ne": "suppressed"}, "test": False,
                "incident_created_at": {"$gt": started - timedelta(seconds=settings.cooldown_s), "$lte": started},
            }) is not None
            row = {"incident_id": incident["_id"], "channel": channel, "rule": incident["rule"],
                   "severity": incident.get("severity"), "source_ip": incident.get("source_ip"), "test": False,
                   "status": "suppressed" if held else "pending", "attempts": 0, "last_error": None,
                   "incident_created_at": started, "created_at": now, "next_attempt_at": now,
                   "expires_at": now + timedelta(days=30)}
            result = db["notifications"].update_one({"_id": row_id}, {"$setOnInsert": row}, upsert=True)
            created += result.upserted_id is not None
    return created


def enqueue_test(db: Any, settings: Settings, channel: str, requested_by: str, now: datetime) -> str:
    """A visible test: a row that goes through the same delivery path, so a green result proves the whole chain."""
    if channel not in settings.channels():
        raise ValueError(f"channel '{channel}' is not configured")
    row_id = f"test:{channel}:{int(now.timestamp() * 1000)}"
    db["notifications"].insert_one({
        "_id": row_id, "incident_id": None, "channel": channel, "rule": "notification-test", "severity": "low",
        "source_ip": None, "test": True, "requested_by": requested_by, "status": "pending", "attempts": 0,
        "last_error": None, "incident_created_at": now, "created_at": now, "next_attempt_at": now,
        "expires_at": now + timedelta(days=30)})
    return row_id


def _claim(db: Any, now: datetime) -> dict[str, Any] | None:
    from pymongo import ReturnDocument
    return db["notifications"].find_one_and_update(
        {"attempts": {"$lt": MAX_ATTEMPTS}, "$or": [{"status": "pending", "next_attempt_at": {"$lte": now}},
                 {"status": "sending", "lease_until": {"$lte": now}}]},
        {"$set": {"status": "sending", "lease_until": now + timedelta(seconds=LEASE_S)},
         "$inc": {"attempts": 1},
         "$push": {"attempt_log": {"at": now, "ok": False, "error": "Livraison non confirmée"}}},
        sort=[("next_attempt_at", 1)], return_document=ReturnDocument.AFTER)


def deliver_due(db: Any, settings: Settings, senders: dict[str, Any], now: datetime, limit: int = 25) -> dict[str, int]:
    """Send what is due. Returns counts: sent, retried, failed."""
    counts = {"sent": 0, "retried": 0, "failed": 0}
    # A crash on the final attempt must not leave the delivery stuck forever.
    expired = db["notifications"].update_many(
        {"status": "sending", "lease_until": {"$lte": now}, "attempts": {"$gte": MAX_ATTEMPTS}},
        {"$set": {"status": "failed", "failed_at": now, "last_error": "Livraison non confirmée"},
         "$unset": {"lease_until": ""}})
    counts["failed"] += expired.modified_count
    for _ in range(limit):
        row = _claim(db, now)
        if row is None:
            break
        attempts = row["attempts"]
        claim = {"_id": row["_id"], "status": "sending", "attempts": attempts}
        entry = f"attempt_log.{len(row['attempt_log']) - 1}"
        delivery_id = hashlib.sha256(row["_id"].encode()).hexdigest()
        sender = senders.get(row["channel"])
        try:
            if sender is None:
                raise DeliveryError("channel is no longer configured", retryable=False)
            incident = sample_incident(now) if row.get("test") else db["incidents"].find_one({"_id": row["incident_id"]})
            if incident is None:
                raise DeliveryError("incident no longer exists", retryable=False)
            sender.send(incident, test=bool(row.get("test")), delivery_id=delivery_id)
        except DeliveryError as exc:
            error = _scrub(str(exc), settings)
            tried = {entry: {"at": now, "ok": False, "error": error}}
            if not exc.retryable or attempts >= MAX_ATTEMPTS:
                result = db["notifications"].update_one(claim, {"$set": {
                    "status": "failed", **tried, "last_error": error, "failed_at": now},
                    "$unset": {"lease_until": ""}})
                counts["failed"] += result.modified_count
                LOG.warning("notification %s failed for good after %d attempt(s): %s", row["_id"], attempts, error)
            else:
                result = db["notifications"].update_one(claim, {"$set": {
                    "status": "pending", **tried, "last_error": error,
                    "next_attempt_at": now + backoff(attempts, settings.backoff_base_s)}, "$unset": {"lease_until": ""}})
                counts["retried"] += result.modified_count
                LOG.info("notification %s will be retried (attempt %d): %s", row["_id"], attempts, error)
            continue
        result = db["notifications"].update_one(claim, {"$set": {
            "status": "sent", "last_error": None, "sent_at": now,
            entry: {"at": now, "ok": True, "error": None}}, "$unset": {"lease_until": ""}})
        counts["sent"] += result.modified_count
    return counts


def queue_stats(db: Any, now: datetime) -> dict[str, Any]:
    """Numbers for the heartbeat: how many notifications per state in the last 24 h, and how long the oldest one waits."""
    by_status = {row["_id"]: row["n"] for row in db["notifications"].aggregate([
        {"$match": {"created_at": {"$gte": now - timedelta(hours=24)}}},
        {"$group": {"_id": "$status", "n": {"$sum": 1}}}])}
    oldest = db["notifications"].find_one({"status": "pending"}, sort=[("next_attempt_at", 1)])
    waiting = (now - _utc(oldest["next_attempt_at"])).total_seconds() if oldest else 0
    return {"last_24h": by_status, "oldest_pending_s": max(0, round(waiting))}
