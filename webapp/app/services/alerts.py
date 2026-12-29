"""Is alerting working? (Module G) Component health, notification delivery, and an honest list of what is still missing.

Each check says ok / warn / fail / off with a sentence a person can act on. Heartbeats come from the detector and notifier
processes (collection `service_status`); delivery numbers come from the notification outbox the notifier maintains.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

from pymongo import DESCENDING
from pymongo.errors import PyMongoError

from ..extensions import mongo
from ..timeutil import iso, utc
from . import incidents

log = logging.getLogger(__name__)

BEAT_OK_S, BEAT_WARN_S = 30, 90          # heartbeats come every 10 s
LAG_WARN, LAG_FAIL = 100, 1000           # Kafka messages the detector has not processed
IDLE_WARN_S = 600                        # no event reached the detector for this long
STUCK_QUEUE_S = 300                      # a notification waiting longer than this means delivery is stuck
STATE_RANK = {"off": 0, "ok": 1, "warn": 2, "fail": 3}
CHANNELS = ("email", "webhook")
RULE_NAMES = {"failed-logins-per-ip": "5 échecs de connexion par IP", "login-from-disallowed-country": "Connexion depuis un pays non autorisé"}


class Unavailable(Exception):
    pass


def check(id_: str, label: str, state: str, detail: str, **extra: Any) -> dict[str, Any]:
    return {"id": id_, "label": label, "status": state, "detail": detail, **extra}


def heartbeat_state(doc: dict[str, Any] | None, now: datetime) -> tuple[str, int | None]:
    """('ok'|'warn'|'fail', age in seconds). A service that never reported is 'fail': it is not running."""
    at = utc((doc or {}).get("heartbeat_at"))
    if at is None:
        return "fail", None
    age = max(0, round((now - at).total_seconds()))
    return ("ok" if age <= BEAT_OK_S else "warn" if age <= BEAT_WARN_S else "fail"), age


def evaluate(services: dict[str, dict[str, Any]], notifications: dict[str, Any], incident_counts: dict[str, int],
             now: datetime) -> list[dict[str, Any]]:
    """Pure: turns what the databases say into the list of checks."""
    out: list[dict[str, Any]] = []
    det, notifier = services.get("auth-detector"), services.get("alert-notifier")

    state, age = heartbeat_state(det, now)
    out.append(check("detector", "Worker de détection", state, {
        "ok": f"En marche (signal il y a {age} s).",
        "warn": f"Signal en retard ({age} s). Vérifier la charge du worker.",
        "fail": "Aucun signal : le worker de détection est arrêté ou n'a jamais démarré (compose/detection.yml)."
                if age is None else f"Arrêté depuis {age} s : plus aucun signal du worker.",
    }[state], age_s=age))

    details = (det or {}).get("details") or {}
    lag = details.get("consumer_lag")
    if state == "fail" or det is None:
        out.append(check("kafka_lag", "Retard de lecture Kafka", "off", "Inconnu : le worker de détection ne répond pas."))
    elif lag is None:
        out.append(check("kafka_lag", "Retard de lecture Kafka", "warn", "Retard inconnu (Kafka injoignable ou groupe sans partition)."))
    else:
        level = "ok" if lag <= LAG_WARN else "warn" if lag <= LAG_FAIL else "fail"
        out.append(check("kafka_lag", "Retard de lecture Kafka", level,
                         f"{lag} message(s) en attente de traitement.", value=lag))

    last_event = utc(details.get("last_event_at"))
    if det is None or state == "fail":
        out.append(check("event_flow", "Arrivée des événements", "off", "Inconnu : le worker de détection ne répond pas."))
    elif last_event is None:
        out.append(check("event_flow", "Arrivée des événements", "warn", "Aucun événement reçu depuis le démarrage du worker."))
    else:
        idle = round((now - last_event).total_seconds())
        out.append(check("event_flow", "Arrivée des événements", "ok" if idle <= IDLE_WARN_S else "warn",
                         f"Dernier événement il y a {idle} s." if idle <= IDLE_WARN_S else
                         f"Aucun événement depuis {idle // 60} min : le flux amont est-il arrêté ?", idle_s=idle))

    rules = details.get("rules", [])
    if det is None or heartbeat_state(det, now)[0] == "fail":
        out.append(check("rules", "Règles de détection", "off", "Inconnu : le worker de détection ne répond pas.", count=0))
    else:
        out.append(check("rules", "Règles de détection", "ok" if rules else "fail",
                         ", ".join(RULE_NAMES.get(r, r) for r in rules) if rules else "Aucune règle active.", count=len(rules)))

    state, age = heartbeat_state(notifier, now)
    out.append(check("notifier", "Service de notification", state, {
        "ok": f"En marche (signal il y a {age} s).",
        "warn": f"Signal en retard ({age} s).",
        "fail": "Aucun signal : le service de notification est arrêté (compose/alerting.yml)."
                if age is None else f"Arrêté depuis {age} s.",
    }[state], age_s=age))

    channels = ((notifier or {}).get("details", {}) or {}).get("channels", {}) if notifier else {}
    active = [c for c in CHANNELS if channels.get(c, {}).get("configured")]
    if notifier is None or heartbeat_state(notifier, now)[0] == "fail":
        out.append(check("channels", "Canaux de notification", "off", "Inconnu : le service de notification ne répond pas."))
    elif not active:
        out.append(check("channels", "Canaux de notification", "fail",
                         "Aucun canal configuré : personne n'est prévenu. Renseigner NOTIFY_SMTP_HOST ou NOTIFY_WEBHOOK_URL.", active=[]))
    else:
        where = [("e-mail" if c == "email" else "webhook") + (f" vers {channels[c]['target']}" if channels[c].get("target") else "")
                 for c in active]
        out.append(check("channels", "Canaux de notification", "ok", "Actifs : " + ", ".join(where) + ".", active=active))

    counts = notifications.get("last_24h", {})
    sent, failed = counts.get("sent", 0), counts.get("failed", 0)
    waiting = notifications.get("oldest_pending_s", 0)
    if not active and not counts:
        out.append(check("delivery", "Livraison des notifications", "off", "Aucune notification : aucun canal actif."))
    elif waiting > STUCK_QUEUE_S:
        out.append(check("delivery", "Livraison des notifications", "fail",
                         f"File bloquée : la plus ancienne attend depuis {waiting // 60} min.", oldest_pending_s=waiting))
    elif failed:
        out.append(check("delivery", "Livraison des notifications", "warn",
                         f"{failed} notification(s) abandonnée(s) sur 24 h, {sent} envoyée(s). Voir le tableau ci-dessous.", failed=failed))
    elif not counts:
        out.append(check("delivery", "Livraison des notifications", "ok", "Aucune notification à envoyer sur 24 h."))
    else:
        out.append(check("delivery", "Livraison des notifications", "ok", f"{sent} envoyée(s) sur 24 h, aucun échec.", sent=sent))

    overdue = incident_counts.get("overdue", 0)
    out.append(check("response", "Prise en charge des incidents", "warn" if overdue else "ok",
                     f"{overdue} incident(s) ouvert(s) depuis plus de {incidents.RESPONSE_SLA.seconds // 60} min sans prise en charge."
                     if overdue else "Aucun incident en attente de prise en charge.", overdue=overdue))
    return out


def overall(checks: list[dict[str, Any]]) -> str:
    worst = max((STATE_RANK[c["status"]] for c in checks), default=0)
    return {0: "off", 1: "ok", 2: "warn", 3: "fail"}[worst]


# ---- the Module G capability list: what the code does today, written down so nobody has to guess ---------------------------
DONE, PARTIAL, MISSING = "done", "partial", "missing"
MODULE_G: list[tuple[str, str, str, str]] = [
    # (group, requirement, status, how it stands)
    ("Règles", "Seuil numérique (5 échecs de connexion par IP et par fenêtre)", DONE, "Règle intégrée, rejouable sans doublon."),
    ("Règles", "Connexion depuis un pays non autorisé", DONE, "GeoIP réel uniquement, liste ALLOWED_COUNTRIES."),
    ("Règles", "Interface de création de règles (nom, condition, fenêtre, gravité)", MISSING, "Les deux règles sont fixées dans le code."),
    ("Règles", "Pattern de texte (regex) et absence de logs", MISSING, "Aucune règle de ce type."),
    ("Règles", "Alerte déclenchée par une anomalie ML", MISSING, "Le modèle est en mode observation : il ne crée aucune alerte."),
    ("Règles", "Test d'une règle avant activation", MISSING, "Dépend de l'interface de création."),
    ("Moteur", "Worker séparé du serveur web", DONE, "auth-detector et alert-notifier sont des conteneurs dédiés."),
    ("Moteur", "Évaluation à intervalle régulier sur Elasticsearch", PARTIAL, "Détection pilotée par les événements Kafka, pas par requêtes périodiques."),
    ("Moteur", "Silence : pas de nouvelle alerte pour le même incident", DONE, "Identifiant déterministe par règle, IP et fenêtre."),
    ("Moteur", "Période de refroidissement configurable", DONE, "NOTIFY_COOLDOWN_SECONDS (900 s par défaut)."),
    ("Notifications", "E-mail via SMTP", DONE, "Texte et HTML, lien vers l'incident et la recherche."),
    ("Notifications", "Gabarit d'e-mail personnalisable", MISSING, "Gabarit fixe."),
    ("Notifications", "Graphique du problème en pièce jointe", MISSING, "Non implémenté."),
    ("Notifications", "Webhook Slack, Discord, Microsoft Teams", DONE, "Formats generic, slack, discord, teams."),
    ("Notifications", "Charge utile JSON personnalisable", PARTIAL, "Quatre formats prédéfinis, pas de gabarit libre."),
    ("Notifications", "Nouvelle tentative automatique", DONE, "5 essais, attente doublée, abandon tracé."),
    ("Tableau de bord", "Alertes actives et historique", DONE, "Page Incidents et cette page."),
    ("Tableau de bord", "Mise à jour en temps réel", PARTIAL, "Rafraîchissement toutes les 30 s, pas de WebSocket."),
    ("Tableau de bord", "Alertes par jour, top des règles, MTTR", DONE, "Calculés depuis les incidents."),
    ("Tableau de bord", "Prendre en charge, résoudre, commenter", DONE, "Avec auteur et horodatage."),
    ("Tableau de bord", "Mettre en pause (snooze)", MISSING, "Non implémenté."),
    ("Escalade", "Niveaux d'escalade selon le délai (15 min, 1 h)", MISSING, "Non implémenté."),
    ("Escalade", "Augmentation automatique de la gravité", MISSING, "Non implémenté."),
]


def checklist() -> dict[str, Any]:
    items = [{"group": g, "requirement": r, "status": s, "detail": d} for g, r, s, d in MODULE_G]
    counts = {s: sum(1 for i in items if i["status"] == s) for s in (DONE, PARTIAL, MISSING)}
    return {"items": items, "counts": counts, "total": len(items)}


def missing_summary(checks: list[dict[str, Any]], coverage: dict[str, Any]) -> list[dict[str, str]]:
    """What to do next, most urgent first: broken runtime checks, then capabilities that do not exist yet."""
    todo = [{"kind": "runtime", "severity": c["status"], "text": f"{c['label']} : {c['detail']}"}
            for c in sorted(checks, key=lambda c: -STATE_RANK[c["status"]]) if c["status"] in ("fail", "warn")]
    todo += [{"kind": "capability", "severity": i["status"], "text": f"{i['requirement']} : {i['detail']}"}
             for i in coverage["items"] if i["status"] == MISSING]
    return todo


# ---- reading the databases --------------------------------------------------------------------------------------------------
def snapshot(now: datetime) -> dict[str, Any]:
    try:
        db = mongo()
        services = {d["_id"]: d for d in db["service_status"].find({"_id": {"$in": ["auth-detector", "alert-notifier"]}})}
        statuses = {r["_id"]: r["n"] for r in db["notifications"].aggregate([
            {"$match": {"created_at": {"$gte": now - timedelta(hours=24)}, "test": {"$ne": True}}},
            {"$group": {"_id": "$status", "n": {"$sum": 1}}}])}
        oldest = db["notifications"].find_one({"status": "pending"}, sort=[("next_attempt_at", 1)])
        open_docs = list(db["incidents"].find({"status": "open"}, {"created_at": 1}).limit(5000))
    except PyMongoError as exc:
        log.error("alert health read failed: %s", type(exc).__name__)
        raise Unavailable("MongoDB is unavailable") from exc
    waiting = (now - utc(oldest["next_attempt_at"])).total_seconds() if oldest and utc(oldest.get("next_attempt_at")) else 0
    overdue = sum(1 for d in open_docs if (c := utc(d.get("created_at"))) and now - c > incidents.RESPONSE_SLA)
    return {"services": services, "notifications": {"last_24h": statuses, "oldest_pending_s": max(0, round(waiting))},
            "incident_counts": {"open": len(open_docs), "overdue": overdue}}


def health(now: datetime) -> dict[str, Any]:
    data = snapshot(now)
    checks = evaluate(data["services"], data["notifications"], data["incident_counts"], now)
    coverage = checklist()
    notifier = data["services"].get("alert-notifier", {})
    channels = (notifier.get("details") or {}).get("channels", {})
    sent, failed = (data["notifications"]["last_24h"].get(k, 0) for k in ("sent", "failed"))
    return {
        "generated_at": iso(now), "overall": overall(checks), "open_incidents": data["incident_counts"]["open"],
        "checks": checks, "channels": channels,
        "notifications": {**data["notifications"], "success_rate": round(sent / (sent + failed), 3) if sent + failed else None},
        "coverage": coverage, "todo": missing_summary(checks, coverage),
    }


def summary(now: datetime) -> dict[str, Any]:
    """The small answer the header badge asks for every 30 s."""
    data = snapshot(now)
    checks = evaluate(data["services"], data["notifications"], data["incident_counts"], now)
    return {"overall": overall(checks), "open_incidents": data["incident_counts"]["open"],
            "problems": [c["label"] for c in checks if c["status"] in ("warn", "fail")]}


def recent_notifications(limit: int, status: str | None = None) -> list[dict[str, Any]]:
    query: dict[str, Any] = {"status": status} if status else {}
    try:
        docs = mongo()["notifications"].find(query).sort([("created_at", DESCENDING), ("_id", DESCENDING)]).limit(limit)
        return [_public_notification(d) for d in docs]
    except PyMongoError as exc:
        raise Unavailable("MongoDB is unavailable") from exc


def _public_notification(doc: dict[str, Any]) -> dict[str, Any]:
    return {"id": doc["_id"], "incident_id": doc.get("incident_id"), "channel": doc.get("channel"), "rule": doc.get("rule"),
            "severity": doc.get("severity"), "source_ip": doc.get("source_ip"), "status": doc.get("status"),
            "attempts": doc.get("attempts", 0), "last_error": doc.get("last_error"), "test": bool(doc.get("test")),
            "attempt_log": [{"at": iso(a.get("at")), "ok": bool(a.get("ok")), "error": a.get("error")} for a in doc.get("attempt_log", [])],
            "created_at": iso(doc.get("created_at")), "sent_at": iso(doc.get("sent_at")),
            "next_attempt_at": iso(doc.get("next_attempt_at")) if doc.get("status") == "pending" else None}


def get_notification(notification_id: str) -> dict[str, Any] | None:
    try:
        doc = mongo()["notifications"].find_one({"_id": notification_id})
    except PyMongoError as exc:
        raise Unavailable("MongoDB is unavailable") from exc
    return _public_notification(doc) if doc else None


def request_test(channel: str, username: str, now: datetime) -> str:
    """Queue a test notification for the notifier to deliver; the caller watches its status. Mirrors worker/notify.enqueue_test."""
    if channel not in CHANNELS:
        raise incidents.IncidentError(f"'channel' must be one of: {', '.join(CHANNELS)}")
    try:
        db = mongo()
        notifier = db["service_status"].find_one({"_id": "alert-notifier"})
        state, _ = heartbeat_state(notifier, now)
        if state == "fail":
            raise incidents.Conflict("The notification service is not running, so a test could not be delivered")
        if not ((notifier.get("details") or {}).get("channels", {}).get(channel, {}).get("configured")):
            raise incidents.Conflict(f"The {channel} channel is not configured")
        row_id = f"test:{channel}:{int(now.timestamp() * 1000)}"
        db["notifications"].insert_one(build_test_row(row_id, channel, username, now))
    except PyMongoError as exc:
        raise Unavailable("MongoDB is unavailable") from exc
    return row_id


def build_test_row(row_id: str, channel: str, username: str, now: datetime) -> dict[str, Any]:
    return {"_id": row_id, "incident_id": None, "channel": channel, "rule": "notification-test", "severity": "low",
            "source_ip": None, "test": True, "requested_by": username, "status": "pending", "attempts": 0, "last_error": None,
            "incident_created_at": now, "created_at": now, "next_attempt_at": now, "expires_at": now + timedelta(days=30)}
