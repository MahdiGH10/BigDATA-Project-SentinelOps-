"""Is the ML model doing its job? (Module I) Health, accuracy against the rule engine, drift, and an explicit verdict.

The model runs in SHADOW mode: it scores every five-minute window of authentication activity per source IP and creates no alert.
This page therefore answers four questions an operator needs before trusting it:
  1. is it running and scoring?                      (heartbeat, windows scored)
  2. does it find what the rule engine finds?        (agreement: the rule incidents are the only labels we have)
  3. is its input still like what it was trained on? (feature drift, score distribution shift)
  4. what did it flag, and why?                      (top windows, probable causes, drill-down to the logs)
Everything below `read_*` is a pure function over documents, so each statistic can be checked by hand in a test.
"""
from __future__ import annotations

import logging
import math
from datetime import datetime, timedelta
from statistics import fmean, median
from typing import Any
from urllib.parse import urlencode

from pymongo import ASCENDING
from pymongo.errors import PyMongoError

from ..extensions import mongo
from ..timeutil import iso, utc

log = logging.getLogger(__name__)

RULE = "failed-logins-per-ip"
FEATURES = ("total_logins", "failed_logins", "failure_ratio", "distinct_users")
FEATURE_LABELS = {"total_logins": "Connexions", "failed_logins": "Échecs", "failure_ratio": "Taux d'échec", "distinct_users": "Comptes distincts"}
MAX_HOURS = 168
MIN_WINDOWS = 30            # below this, a rate or a drift figure would be noise
MIN_RULE_WINDOWS = 3        # below this, "recall against the rule" is not meaningful
BEAT_OK_S, BEAT_WARN_S = 90, 300   # the scorer reports every 30 s
FLAG_RATE_WARN, FLAG_RATE_FAIL = 30.0, 100.0   # flagged windows per 1000; calibration targets 10
DRIFT_WARN, DRIFT_FAIL = 0.5, 1.0               # standardised mean shift versus the training data
RANK = {"off": 0, "ok": 1, "warn": 2, "fail": 3}


class Unavailable(Exception):
    pass


class BadRequest(Exception):
    pass


def check(id_: str, label: str, state: str, detail: str, **extra: Any) -> dict[str, Any]:
    return {"id": id_, "label": label, "status": state, "detail": detail, **extra}


# ---- small statistics ---------------------------------------------------------------------------------------------------
def percentile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    position = q * (len(ordered) - 1)
    low, high = math.floor(position), math.ceil(position)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def window_of(doc: dict[str, Any]) -> tuple[datetime, datetime] | None:
    start, end = utc(doc.get("window_start")), utc(doc.get("window_end"))
    return (start, end) if start and end and end > start else None


def overlaps(a: tuple[datetime, datetime], b: tuple[datetime, datetime]) -> bool:
    return a[0] < b[1] and b[0] < a[1]


def feature_dict(values: Any) -> dict[str, float]:
    if not isinstance(values, (list, tuple)) or len(values) != len(FEATURES):
        return {}
    return {name: float(value) for name, value in zip(FEATURES, values, strict=True)}


# ---- agreement with the rule engine ---------------------------------------------------------------------------------------
def match_incidents(scores: list[dict[str, Any]], incidents: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """For each scored window (key '<ip>|<start epoch>'), the rule incident covering it, if any."""
    by_ip: dict[str, list[tuple[tuple[datetime, datetime], dict[str, Any]]]] = {}
    for incident in incidents:
        span = window_of(incident)
        if span and incident.get("rule") == RULE:
            by_ip.setdefault(incident.get("source_ip", ""), []).append((span, incident))
    matched = {}
    for doc in scores:
        span = window_of(doc)
        if not span:
            continue
        for incident_span, incident in by_ip.get(doc.get("source_ip", ""), []):
            if overlaps(span, incident_span):
                matched[window_key(doc)] = incident
                break
    return matched


def window_key(doc: dict[str, Any]) -> str:
    start = utc(doc.get("window_start"))
    return f"{doc.get('source_ip')}|{int(start.timestamp()) if start else 0}"


def agreement(scores: list[dict[str, Any]], incidents: list[dict[str, Any]]) -> dict[str, Any]:
    """Confusion matrix of the model against the rule engine, plus the rule incidents the model never got to score."""
    matched = match_incidents(scores, incidents)
    tp = fp = fn = tn = 0
    for doc in scores:
        flagged, ruled = bool(doc.get("flagged")), window_key(doc) in matched
        tp += flagged and ruled
        fp += flagged and not ruled
        fn += ruled and not flagged
        tn += not flagged and not ruled
    scored_ids = {i["_id"] for i in matched.values()}
    unscored = sum(1 for i in incidents if i.get("rule") == RULE and i["_id"] not in scored_ids)
    return {
        "tp": tp, "fp": fp, "fn": fn, "tn": tn, "unscored_rule_incidents": unscored,
        "precision": round(tp / (tp + fp), 3) if tp + fp else None,
        "recall": round(tp / (tp + fn), 3) if tp + fn else None,
        "note": "Les incidents de la règle des 5 échecs servent de référence : ce ne sont pas des étiquettes certaines. "
                "Un signalement du modèle sans incident de règle n'est pas forcément une erreur.",
    }


# ---- probable causes ------------------------------------------------------------------------------------------------------
def causes(features: dict[str, float], baseline: dict[str, Any] | None) -> list[str]:
    """Leads read from the four numbers the model saw. They are hints for an analyst, not a diagnosis."""
    if not features:
        return []
    total, failed, ratio, users = (features[k] for k in FEATURES)
    typical = ((baseline or {}).get("total_logins") or {}).get("p95") or 10
    out = []
    if failed >= 5 and ratio >= 0.8:
        out.append(f"Presque toutes les connexions échouent ({ratio:.0%} de {total:.0f}) : force brute ou mot de passe obsolète.")
    if users >= 4 and failed >= 4:
        out.append(f"{users:.0f} comptes distincts visés depuis une seule IP : bourrage d'identifiants ou balayage de comptes.")
    elif users == 1 and failed >= 5:
        out.append("Un seul compte est visé de façon répétée : force brute ciblée.")
    if total >= 3 * typical and ratio < 0.8:
        out.append(f"Volume inhabituel ({total:.0f} connexions, la normale est d'environ {typical:.0f} au plus) : automatisation possible.")
    if not out:
        out.append("Combinaison de valeurs rare par rapport aux données d'entraînement, sans motif d'attaque évident.")
    return out


# ---- drift ----------------------------------------------------------------------------------------------------------------
def drift(scores: list[dict[str, Any]], model: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Standardised shift of each feature's mean versus the training data (|current - trained| / trained std)."""
    stats = (((model or {}).get("training") or {}).get("feature_stats")) or {}
    rows = [feature_dict(d.get("features")) for d in scores]
    rows = [r for r in rows if r]
    out = []
    for name in FEATURES:
        base = stats.get(name)
        if not base or len(rows) < MIN_WINDOWS:
            out.append({"feature": name, "label": FEATURE_LABELS[name], "status": "off", "shift": None,
                        "baseline_mean": (base or {}).get("mean"), "current_mean": None})
            continue
        current = fmean(r[name] for r in rows)
        shift = abs(current - base["mean"]) / max(base["std"], 1e-9)
        out.append({"feature": name, "label": FEATURE_LABELS[name], "shift": round(shift, 2),
                    "status": "ok" if shift < DRIFT_WARN else "warn" if shift < DRIFT_FAIL else "fail",
                    "baseline_mean": round(base["mean"], 3), "current_mean": round(current, 3)})
    return out


def score_shift(scores: list[dict[str, Any]], model: dict[str, Any] | None) -> dict[str, Any]:
    quantiles = (((model or {}).get("calibration") or {}).get("score_quantiles")) or {}
    values = [float(d["score"]) for d in scores if isinstance(d.get("score"), (int, float))]
    if not quantiles or len(values) < MIN_WINDOWS:
        return {"status": "off", "baseline_median": quantiles.get("0.5"), "current_median": median(values) if values else None, "shift": None}
    # The usual scale is the inter-quartile range. On this model it is 0: almost every training window is a single login, so the
    # 25th..95th percentiles of the calibration scores coincide. Fall back to the distance between the median and the 1st percentile
    # (which is the alert threshold), so a tiny wobble is not mistaken for a huge shift.
    spread = max(quantiles["0.75"] - quantiles["0.25"], quantiles["0.5"] - quantiles["0.01"], 1e-9)
    current = median(values)
    shift = abs(current - quantiles["0.5"]) / spread
    return {"status": "ok" if shift < 0.5 else "warn" if shift < 1.5 else "fail", "baseline_median": round(quantiles["0.5"], 4),
            "current_median": round(current, 4), "shift": round(shift, 2)}


# ---- charts ---------------------------------------------------------------------------------------------------------------
def bucket_seconds(hours: int) -> int:
    return 300 if hours <= 6 else 900 if hours <= 24 else 3600 if hours <= 72 else 7200


def timeline(scores: list[dict[str, Any]], incidents: list[dict[str, Any]], now: datetime, hours: int) -> list[dict[str, Any]]:
    step = bucket_seconds(hours)
    end = int(now.timestamp()) // step * step + step
    first = end - (hours * 3600 // step + 1) * step
    buckets = {t: {"windows": 0, "flagged": 0, "rule_incidents": 0, "min_score": None} for t in range(first, end, step)}
    for doc in scores:
        start = utc(doc.get("window_start"))
        slot = buckets.get(int(start.timestamp()) // step * step) if start else None
        if slot is None:
            continue
        slot["windows"] += 1
        slot["flagged"] += bool(doc.get("flagged"))
        value = doc.get("score")
        if isinstance(value, (int, float)):
            slot["min_score"] = value if slot["min_score"] is None else min(slot["min_score"], value)
    for incident in incidents:
        span = window_of(incident)
        slot = buckets.get(int(span[0].timestamp()) // step * step) if span and incident.get("rule") == RULE else None
        if slot is not None:
            slot["rule_incidents"] += 1
    return [{"start": iso(datetime.fromtimestamp(t, tz=now.tzinfo)), **b, "min_score": None if b["min_score"] is None else round(b["min_score"], 4)}
            for t, b in buckets.items()]


def histogram(scores: list[dict[str, Any]], threshold: float | None, bins: int = 20) -> dict[str, Any]:
    values = [float(d["score"]) for d in scores if isinstance(d.get("score"), (int, float))]
    if not values:
        return {"bins": [], "threshold": threshold}
    low = min(values + ([threshold] if threshold is not None else []))
    high = max(values + ([threshold] if threshold is not None else []))
    width = (high - low) / bins or 1e-6
    counts = [0] * bins
    for value in values:
        counts[min(bins - 1, int((value - low) / width))] += 1
    return {"bins": [{"lo": round(low + i * width, 4), "hi": round(low + (i + 1) * width, 4), "count": c} for i, c in enumerate(counts)],
            "threshold": threshold}


def search_link(ip: str, start: datetime, end: datetime) -> str:
    return "/search?" + urlencode({"ip": ip, "from": iso(start), "to": iso(end)})


def top_windows(scores: list[dict[str, Any]], matched: dict[str, dict[str, Any]], model: dict[str, Any] | None, limit: int = 20) -> list[dict[str, Any]]:
    baseline = (((model or {}).get("training") or {}).get("feature_stats")) or {}
    out = []
    for doc in sorted((d for d in scores if isinstance(d.get("score"), (int, float)) and window_of(d)), key=lambda d: d["score"])[:limit]:
        start, end = window_of(doc)  # type: ignore[misc]
        features = feature_dict(doc.get("features"))
        incident = matched.get(window_key(doc))
        out.append({"ip": doc.get("source_ip"), "window_start": iso(start), "window_end": iso(end), "score": round(float(doc["score"]), 4),
                    "flagged": bool(doc.get("flagged")), "features": features, "rule_incident": incident["_id"] if incident else None,
                    "causes": causes(features, baseline), "search": search_link(doc.get("source_ip", ""), start, end)})
    return out


# ---- the checks and the verdict -------------------------------------------------------------------------------------------
def beat_state(beat: dict[str, Any] | None, now: datetime) -> tuple[str, int | None]:
    at = utc((beat or {}).get("heartbeat_at"))
    if at is None:
        return "fail", None
    age = max(0, round((now - at).total_seconds()))
    return ("ok" if age <= BEAT_OK_S else "warn" if age <= BEAT_WARN_S else "fail"), age


def evaluate(scores: list[dict[str, Any]], model: dict[str, Any] | None, beat: dict[str, Any] | None, agree: dict[str, Any],
             drifts: list[dict[str, Any]], shift: dict[str, Any], now: datetime, hours: int) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    n = len(scores)
    if not model:
        out.append(check("model", "Modèle publié", "fail", "Aucun modèle publié : le scoreur n'a jamais démarré (profil ml-shadow de compose/ml-shadow.yml)."))
    else:
        out.append(check("model", "Modèle publié", "ok", f"{model.get('model_version')} · seuil {float(model['threshold']):.4f} · entraîné le {(model.get('trained_at') or '?')[:10]}."))

    state, age = beat_state(beat, now)
    out.append(check("scorer", "Scoreur en marche", state, {
        "ok": f"En marche (signal il y a {age} s).", "warn": f"Signal en retard ({age} s).",
        "fail": "Aucun signal : le scoreur est arrêté ou n'a jamais démarré." if age is None else f"Arrêté depuis {age} s.",
    }[state]))
    cycle = ((beat or {}).get("details") or {}).get("last_cycle") or {}
    if cycle.get("error"):
        out.append(check("scorer_errors", "Dernier cycle de notation", "warn", f"Le dernier cycle a échoué ({cycle['error']}) : Elasticsearch ou MongoDB indisponible ?"))
    else:
        out.append(check("scorer_errors", "Dernier cycle de notation", "off" if not cycle else "ok",
                         "Aucun cycle enregistré." if not cycle else f"{cycle.get('windows_scored', 0)} fenêtre(s) notée(s), {cycle.get('events_in_lookback', 0)} événement(s) lus, {cycle.get('duration_ms', 0)} ms."))

    if n == 0:
        idle = state != "fail" and cycle.get("events_in_lookback") == 0
        out.append(check("flow", "Fenêtres notées", "ok" if idle else "warn",
                         "Aucun trafic d'authentification récent : rien à noter." if idle else f"Aucune fenêtre notée sur les {hours} dernières heures."))
    else:
        out.append(check("flow", "Fenêtres notées", "ok", f"{n} fenêtre(s) notée(s) sur {hours} h."))

    flagged = sum(1 for d in scores if d.get("flagged"))
    if n < MIN_WINDOWS:
        out.append(check("flag_rate", "Taux de signalement", "off", f"Trop peu de fenêtres ({n} < {MIN_WINDOWS}) pour juger le taux."))
    else:
        rate = 1000 * flagged / n
        level = "ok" if rate <= FLAG_RATE_WARN else "warn" if rate <= FLAG_RATE_FAIL else "fail"
        out.append(check("flag_rate", "Taux de signalement", level, f"{rate:.1f} ‰ ({flagged}/{n}) ; l'étalonnage visait 10 ‰.", value=round(rate, 1)))

    rule_windows = agree["tp"] + agree["fn"]
    if rule_windows < MIN_RULE_WINDOWS:
        out.append(check("recall", "Détecte-t-il ce que la règle détecte ?", "off", f"Pas assez d'incidents de règle notés sur la période ({rule_windows} < {MIN_RULE_WINDOWS})."))
    else:
        recall = agree["recall"]
        level = "ok" if recall >= 0.8 else "warn" if recall >= 0.5 else "fail"
        out.append(check("recall", "Détecte-t-il ce que la règle détecte ?", level,
                         f"Il signale {agree['tp']} incident(s) de règle sur {rule_windows} ({recall:.0%}).", value=recall))
    if agree["tp"] + agree["fp"] >= 5 and agree["precision"] is not None and agree["precision"] < 0.2:
        out.append(check("precision", "Signalements sans incident de règle", "warn",
                         f"{agree['fp']} signalement(s) sur {agree['tp'] + agree['fp']} n'ont aucun incident de règle : bruit, ou comportements que la règle ne voit pas."))
    else:
        out.append(check("precision", "Signalements sans incident de règle", "off" if agree["tp"] + agree["fp"] < 5 else "ok",
                         "Pas assez de signalements pour juger." if agree["tp"] + agree["fp"] < 5 else f"{agree['tp']}/{agree['tp'] + agree['fp']} coïncident avec un incident de règle."))

    worst = max(drifts, key=lambda d: RANK[d["status"]], default=None)
    if worst is None or worst["status"] == "off":
        out.append(check("drift", "Dérive des variables d'entrée", "off", f"Pas assez de fenêtres ({n} < {MIN_WINDOWS}) ou pas de référence d'entraînement."))
    else:
        out.append(check("drift", "Dérive des variables d'entrée", worst["status"],
                         f"Écart maximal : {worst['label']} ({worst['shift']} écart-type) par rapport à l'entraînement." if worst["status"] != "ok"
                         else "Les variables restent proches de l'entraînement."))
    out.append(check("score_shift", "Distribution des scores", shift["status"],
                     "Pas assez de fenêtres pour comparer." if shift["status"] == "off" else
                     f"Score médian {shift['current_median']} contre {shift['baseline_median']} à l'étalonnage (écart {shift['shift']}).") )

    thresholds = {round(float(d["threshold"]), 9) for d in scores if isinstance(d.get("threshold"), (int, float))}
    if model and thresholds and thresholds != {round(float(model["threshold"]), 9)}:
        out.append(check("threshold", "Seuil cohérent", "warn", "Des scores ont été produits avec un autre seuil : le modèle a changé pendant la période."))
    else:
        out.append(check("threshold", "Seuil cohérent", "ok" if thresholds else "off", "Même seuil sur toute la période." if thresholds else "Pas de score."))

    bench = (model or {}).get("benchmark")
    if bench:
        found, total, rule_found = bench["model"]["caught"], bench["model"]["incidents"], bench["rule"]["caught"]
        share = found / total if total else 0
        out.append(check("benchmark", "Test hors ligne (synthétique)", "ok" if share >= 0.8 else "warn" if share >= 0.5 else "fail",
                         f"Le modèle détecte {found}/{total} incidents simulés ; la règle des 5 échecs en détecte {rule_found}/{bench['rule']['incidents']}."))
    else:
        out.append(check("benchmark", "Test hors ligne (synthétique)", "off", "Aucun résultat hors ligne publié."))
    out.append(check("mode", "Rôle du modèle", "ok", "Mode observation : le modèle ne crée aucune alerte. Les incidents viennent uniquement des règles."))
    return out


def verdict(checks: list[dict[str, Any]]) -> dict[str, Any]:
    by_id = {c["id"]: c for c in checks}
    if by_id["model"]["status"] == "fail" or by_id["scorer"]["status"] == "fail":
        return {"status": "down", "headline": "Le modèle ne tourne pas.",
                "text": "Aucune notation récente. Démarrer le profil ml-shadow (voir compose/ml-shadow.yml)."}
    problems = [c for c in checks if c["status"] == "fail"]
    if problems:
        return {"status": "not_ready", "headline": "Le modèle tourne, mais il ne fait pas encore son travail.",
                "text": "Il ne doit pas déclencher d'alertes. Points bloquants : " + " ; ".join(c["label"] for c in problems) + ".",
                "blocking": [c["id"] for c in problems]}
    warnings = [c for c in checks if c["status"] == "warn"]
    if warnings:
        return {"status": "watch", "headline": "Le modèle fonctionne ; des points sont à surveiller.",
                "text": "À examiner : " + " ; ".join(c["label"] for c in warnings) + ".", "blocking": []}
    return {"status": "healthy", "headline": "Le modèle fonctionne normalement.",
            "text": "Il tourne, ses entrées sont stables et ses signalements sont cohérents avec la règle.", "blocking": []}


MODULE_I = [
    ("Jobs de détection d'anomalies Elasticsearch ML", "partial", "Alternative : Isolation Forest (scikit-learn) hors Elasticsearch, car le ML d'Elasticsearch exige une licence payante ou d'essai."),
    ("Détection d'anomalies sur le volume et les motifs inhabituels", "done", "Quatre variables par IP et par fenêtre : connexions, échecs, taux d'échec, comptes distincts."),
    ("Buckets configurables (5 min, 15 min, 1 h)", "partial", "Fenêtre fixe de 5 minutes."),
    ("Influences et champs de partition", "done", "Partition par adresse IP source."),
    ("Visualisation des anomalies, score et frise chronologique", "done", "Cette page."),
    ("Exploration d'une anomalie : logs, contexte, causes probables", "done", "Panneau de détail avec les logs réels et des pistes déduites des variables."),
    ("Alerte déclenchée par une anomalie, seuil de score configurable", "missing", "Volontairement absent : le modèle n'a pas montré qu'il détecte ce que la règle détecte."),
    ("Regroupement de messages (NLP) et extraction d'entités", "missing", "Non implémenté."),
    ("Prédiction de tendance avec intervalle de confiance", "missing", "Non implémenté."),
    ("Étiquetage automatique des logs", "missing", "Non implémenté."),
    ("Suivi de qualité du modèle : accord avec la règle, dérive, test hors ligne", "done", "Au-delà du cahier des charges : ce qui permet de décider quand lui faire confiance."),
]


def coverage() -> dict[str, Any]:
    items = [{"requirement": r, "status": s, "detail": d} for r, s, d in MODULE_I]
    return {"items": items, "counts": {s: sum(1 for i in items if i["status"] == s) for s in ("done", "partial", "missing")}, "total": len(items)}


# ---- assembling the page --------------------------------------------------------------------------------------------------
def analyze(scores: list[dict[str, Any]], incidents: list[dict[str, Any]], model: dict[str, Any] | None, beat: dict[str, Any] | None,
            now: datetime, hours: int) -> dict[str, Any]:
    matched = match_incidents(scores, incidents)
    agree = agreement(scores, incidents)
    drifts, shift = drift(scores, model), score_shift(scores, model)
    checks = evaluate(scores, model, beat, agree, drifts, shift, now, hours)
    values = [float(d["score"]) for d in scores if isinstance(d.get("score"), (int, float))]
    flagged = sum(1 for d in scores if d.get("flagged"))
    state, age = beat_state(beat, now)
    cycle = ((beat or {}).get("details") or {}).get("last_cycle") or {}
    threshold = float(model["threshold"]) if model and isinstance(model.get("threshold"), (int, float)) else None
    return {
        "generated_at": iso(now), "range_hours": hours,
        "verdict": verdict(checks), "checks": checks,
        "model": None if not model else {"version": model.get("model_version"), "threshold": threshold, "trained_at": model.get("trained_at"),
                                         "features": model.get("features") or list(FEATURES), "window_seconds": model.get("window_seconds"),
                                         "training_windows": ((model.get("training") or {}).get("windows"))},
        "scorer": {"status": state, "age_s": age, "last_cycle": {**cycle, "last_window_start": iso(cycle.get("last_window_start"))} if cycle else None},
        "kpis": {"windows": len(scores), "ips": len({d.get("source_ip") for d in scores}), "flagged": flagged,
                 "flag_per_1000": round(1000 * flagged / len(scores), 1) if scores else None,
                 "score_min": round(min(values), 4) if values else None, "score_p05": round(percentile(values, 0.05), 4) if values else None,
                 "score_median": round(median(values), 4) if values else None, "rule_incidents": sum(1 for i in incidents if i.get("rule") == RULE)},
        "agreement": agree, "drift": drifts, "score_shift": shift,
        "timeline": timeline(scores, incidents, now, hours), "histogram": histogram(scores, threshold),
        "top": top_windows(scores, matched, model), "benchmark": (model or {}).get("benchmark"), "coverage": coverage(),
    }


def window_detail(ip: str, start: datetime, scores: list[dict[str, Any]], incidents: list[dict[str, Any]], model: dict[str, Any] | None) -> dict[str, Any]:
    """One window with its neighbours (the same IP, before and after) and how far each feature is from normal."""
    ours = sorted((d for d in scores if d.get("source_ip") == ip and window_of(d)), key=lambda d: window_of(d)[0])
    target = next((d for d in ours if window_of(d)[0] == start), None)
    if target is None:
        raise BadRequest("No scored window for this IP and start time")
    span = window_of(target)
    matched = match_incidents([target], incidents)
    features, stats = feature_dict(target.get("features")), (((model or {}).get("training") or {}).get("feature_stats")) or {}
    deviations = {name: {"value": features[name], "baseline_mean": round(stats[name]["mean"], 3),
                         "z": round((features[name] - stats[name]["mean"]) / max(stats[name]["std"], 1e-9), 1)}
                  for name in FEATURES if features and name in stats}
    context = [{"window_start": iso(window_of(d)[0]), "score": round(float(d["score"]), 4), "flagged": bool(d.get("flagged")),
                "features": feature_dict(d.get("features")), "current": d is target}
               for d in ours if abs((window_of(d)[0] - span[0]).total_seconds()) <= 3 * 300 and isinstance(d.get("score"), (int, float))]
    return {"ip": ip, "window_start": iso(span[0]), "window_end": iso(span[1]), "score": round(float(target["score"]), 4),
            "threshold": target.get("threshold"), "flagged": bool(target.get("flagged")), "features": features, "deviations": deviations,
            "causes": causes(features, stats), "rule_incident": next(iter(matched.values()), {}).get("_id"), "context": context,
            "search": search_link(ip, span[0], span[1])}


def parse_hours(raw: str | None) -> int:
    try:
        hours = int(raw) if raw else 24
    except ValueError as exc:
        raise BadRequest("'hours' must be an integer") from exc
    if not 1 <= hours <= MAX_HOURS:
        raise BadRequest(f"'hours' must be between 1 and {MAX_HOURS}")
    return hours


def read(since: datetime) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any] | None, dict[str, Any] | None]:
    try:
        db = mongo()
        scores = list(db["ml_shadow_scores"].find({"window_start": {"$gte": since}}, {"expires_at": 0}).sort("window_start", ASCENDING).limit(50000))
        incidents = list(db["incidents"].find({"rule": RULE, "window_end": {"$gte": since}}, {"timeline": 0}).limit(5000))
        model = db["ml_model"].find_one({}, sort=[("loaded_at", -1)])
        beat = db["service_status"].find_one({"_id": "ml-shadow"})
    except PyMongoError as exc:
        log.error("ml monitor read failed: %s", type(exc).__name__)
        raise Unavailable("MongoDB is unavailable") from exc
    return scores, incidents, model, beat


def overview(hours: int, now: datetime) -> dict[str, Any]:
    scores, incidents, model, beat = read(now - timedelta(hours=hours))
    return analyze(scores, incidents, model, beat, now, hours)


def detail(ip: str, start: datetime, now: datetime) -> dict[str, Any]:
    scores, incidents, model, _ = read(start - timedelta(minutes=30))
    return window_detail(ip, start, [d for d in scores if d.get("source_ip") == ip], incidents, model)
