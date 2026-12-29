"""Security and compliance reports as PDF (Scenario C: "rapports de conformité mensuels pour l'audit"), daily or monthly.

Rules inherited from the SCRUM-48 brief: the period is a closed-open UTC range [start, end); only aggregate counts are reported (never
raw log lines); and an unavailable or partial answer from Elasticsearch or MongoDB FAILS the report instead of printing wrong figures.
`collect` reads the stores and returns plain data; `render_pdf` turns that data into the document. They are separate so each can be
tested alone, and the data fingerprint printed on the cover lets an auditor tie a PDF to the figures it was built from.
"""
from __future__ import annotations

import hashlib
import io
import json
import logging
import re
from datetime import UTC, date, datetime, timedelta
from typing import Any
from xml.sax.saxutils import escape

from elastic_transport import TransportError
from elasticsearch import ApiError
from pymongo.errors import PyMongoError
from reportlab.graphics.charts.barcharts import VerticalBarChart
from reportlab.graphics.charts.legends import Legend
from reportlab.graphics.charts.piecharts import Pie
from reportlab.graphics.shapes import Drawing, String
from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.pdfgen import canvas as pdfcanvas
from reportlab.platypus import (
    BaseDocTemplate,
    Frame,
    KeepTogether,
    NextPageTemplate,
    PageBreak,
    PageTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
)

from ..extensions import es, mongo
from ..timeutil import iso, utc
from . import incidents, ml_monitor

log = logging.getLogger(__name__)

KINDS = ("daily", "monthly")
MONTHS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre", "novembre", "décembre"]
KIND_WORDS = {"daily": ("quotidien", "Rapport quotidien"), "monthly": ("mensuel", "Rapport mensuel de conformité")}
CATEGORY_LABELS = {"authentication": "Authentification", "intrusion_detection": "Détection d'intrusion", "network": "Réseau et pare-feu",
                   "file": "Accès aux fichiers", "database": "Accès aux bases de données", "iam": "Gestion des identités (IAM)",
                   "configuration": "Modifications de configuration", "web": "Accès web"}
SEVERITY_LABELS = {"low": "Faible", "medium": "Moyenne", "high": "Élevée", "critical": "Critique"}
STATUS_LABELS = {"open": "À qualifier", "acknowledged": "Pris en charge", "resolved": "Résolu"}
RULE_LABELS = {"failed-logins-per-ip": "5 échecs de connexion par IP", "login-from-disallowed-country": "Connexion depuis un pays non autorisé"}
UPLOAD_LABELS = {"validated": "Validé", "queued": "En attente", "processing": "En cours", "indexed": "Indexé", "partial": "Partiel", "failed": "Échec"}
ES_TIMEOUT = "20s"
MAX_INCIDENTS = 5000
LISTED_INCIDENTS = 15


class BadRequest(Exception):
    pass


class Unavailable(Exception):
    pass


# ---- the period ---------------------------------------------------------------------------------------------------------
def french_date(day: date) -> str:
    return f"{day.day}{'er' if day.day == 1 else ''} {MONTHS[day.month - 1]} {day.year}"


def parse_period(kind: Any, value: Any, now: datetime) -> dict[str, Any]:
    """Validate the request and return the closed-open UTC range it stands for."""
    if kind not in KINDS:
        raise BadRequest(f"'kind' must be one of: {', '.join(KINDS)}")
    if not isinstance(value, str):
        raise BadRequest("'period' is required")
    if kind == "daily":
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            raise BadRequest("For a daily report 'period' must be a date YYYY-MM-DD")
        try:
            day = date.fromisoformat(value)
        except ValueError as exc:
            raise BadRequest("'period' is not a real date") from exc
        start = datetime(day.year, day.month, day.day, tzinfo=UTC)
        end, label = start + timedelta(days=1), french_date(day)
    else:
        if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", value):
            raise BadRequest("For a monthly report 'period' must be a month YYYY-MM")
        year, month = int(value[:4]), int(value[5:])
        start = datetime(year, month, 1, tzinfo=UTC)
        end = datetime(year + (month == 12), month % 12 + 1, 1, tzinfo=UTC)
        label = f"{MONTHS[month - 1]} {year}"
    if start.year < 2000:
        raise BadRequest("'period' is too far in the past")
    if start > now:
        raise BadRequest("The period has not started yet")
    return {"kind": kind, "period": value, "label": label, "start": start, "end": end, "partial": end > now,
            "days": (end - start).days}


# ---- collecting the figures ---------------------------------------------------------------------------------------------------
def _terms(agg: dict[str, Any] | None) -> list[tuple[str, int]]:
    return [(str(b["key"]), int(b["doc_count"])) for b in (agg or {}).get("buckets", [])]


def es_request(start: datetime, end: datetime, kind: str, allowed: list[str]) -> dict[str, Any]:
    auth = {"term": {"event.category": "authentication"}}
    failure, success = {"term": {"event.outcome": "failure"}}, {"term": {"event.outcome": "success"}}
    country = "source.geo.country_iso_code"
    aggs: dict[str, Any] = {
        "categories": {"terms": {"field": "event.category", "size": 20}},
        "levels": {"terms": {"field": "log.level", "size": 8}},
        "auth": {"filter": auth, "aggs": {
            "outcomes": {"terms": {"field": "event.outcome", "size": 5}},
            "users": {"cardinality": {"field": "user.name"}},
            "series": {"date_histogram": {"field": "@timestamp", "calendar_interval": "hour" if kind == "daily" else "day", "min_doc_count": 0,
                                          "extended_bounds": {"min": iso(start), "max": iso(end - timedelta(seconds=1))}},
                       "aggs": {"outcome": {"terms": {"field": "event.outcome", "size": 5}}}}}},
        "failures": {"filter": {"bool": {"filter": [auth, failure]}}, "aggs": {
            "ips": {"cardinality": {"field": "source.ip"}},
            "top_ips": {"terms": {"field": "source.ip", "size": 10}, "aggs": {"users": {"cardinality": {"field": "user.name"}},
                                                                             "country": {"terms": {"field": country, "size": 1}}}},
            "countries": {"terms": {"field": country, "size": 10}}}},
        "admin": {"filter": {"terms": {"event.category": ["iam", "configuration"]}}, "aggs": {
            "actions": {"terms": {"field": "event.action", "size": 8}}, "actors": {"terms": {"field": "user.name", "size": 5}}}},
    }
    if allowed:
        aggs["foreign"] = {"filter": {"bool": {"filter": [auth, success, {"exists": {"field": country}}],
                                               "must_not": [{"terms": {country: allowed}}]}}, "aggs": {
            "countries": {"terms": {"field": country, "size": 10}},
            "ips": {"terms": {"field": "source.ip", "size": 10}, "aggs": {"country": {"terms": {"field": country, "size": 1}}}}}}
    return {"size": 0, "track_total_hits": True, "timeout": ES_TIMEOUT, "allow_partial_search_results": False,
            "query": {"range": {"@timestamp": {"gte": iso(start), "lt": iso(end)}}}, "aggs": aggs}


def parse_es(response: dict[str, Any], kind: str, allowed: list[str]) -> dict[str, Any]:
    if response.get("timed_out"):
        raise Unavailable("Elasticsearch timed out calculating the figures")
    shards = response.get("_shards", {})
    if shards.get("failed"):
        raise Unavailable("Elasticsearch returned partial results")
    a = response["aggregations"]
    outcomes = dict(_terms(a["auth"]["outcomes"]))
    success, failure = outcomes.get("success", 0), outcomes.get("failure", 0)
    series = []
    for bucket in a["auth"]["series"]["buckets"]:
        counts = dict(_terms(bucket["outcome"]))
        series.append({"t": bucket["key_as_string"] if "key_as_string" in bucket else str(bucket["key"]),
                       "success": counts.get("success", 0), "failure": counts.get("failure", 0)})
    top_ips = [{"ip": b["key"], "failures": b["doc_count"], "users": b["users"]["value"],
                "country": (_terms(b["country"]) or [("—", 0)])[0][0]} for b in a["failures"]["top_ips"]["buckets"]]
    total = response["hits"]["total"]["value"]
    by_category = dict(_terms(a["categories"]))
    foreign = a.get("foreign")
    return {
        "events": {"total": total, "by_category": by_category, "by_level": dict(_terms(a["levels"]))},
        "auth": {"success": success, "failure": failure, "attempts": success + failure,
                 "success_rate": round(success / (success + failure), 4) if success + failure else None,
                 "unique_users": a["auth"]["users"]["value"], "unique_failing_ips": a["failures"]["ips"]["value"],
                 "bucket": "hour" if kind == "daily" else "day", "series": series, "top_failing_ips": top_ips,
                 "failure_countries": [{"country": c, "failures": n} for c, n in _terms(a["failures"]["countries"])]},
        "geo": {"allowed": allowed, "enabled": bool(allowed),
                "foreign_success_total": foreign["doc_count"] if foreign else 0,
                "foreign_by_country": [{"country": c, "logins": n} for c, n in _terms((foreign or {}).get("countries"))],
                "foreign_ips": [{"ip": b["key"], "logins": b["doc_count"], "country": (_terms(b["country"]) or [("—", 0)])[0][0]}
                                for b in (foreign or {}).get("ips", {}).get("buckets", [])]},
        "compliance": {"sensitive": {k: by_category.get(k, 0) for k in ("file", "database")},
                       "admin": {k: by_category.get(k, 0) for k in ("iam", "configuration")},
                       "top_actions": [{"action": k, "count": n} for k, n in _terms(a["admin"]["actions"])],
                       "top_actors": [{"user": k, "count": n} for k, n in _terms(a["admin"]["actors"])]},
        "intrusion": {"events": by_category.get("intrusion_detection", 0),
                      "critical": dict(_terms(a["levels"])).get("CRITICAL", 0)},
    }


def read_mongo(start: datetime, end: datetime, days: int) -> dict[str, Any]:
    db = mongo()
    created = {"$gte": start, "$lt": end}
    docs = list(db["incidents"].find({"created_at": created}, {"event_ids": 0, "timeline": 0}).limit(MAX_INCIDENTS))
    summary = incidents.summarize(docs, now=end - timedelta(seconds=1), days=max(days, 1))
    ranked = sorted(docs, key=lambda d: (-(incidents.SEVERITIES.index(d["severity"]) if d.get("severity") in incidents.SEVERITIES else -1),
                                         -(utc(d.get("created_at")) or end).timestamp()))
    summary["items"] = [{"id": d["_id"], "rule": d.get("rule"), "severity": d.get("severity"), "status": d.get("status", "open"),
                         "ip": d.get("source_ip"), "country": d.get("country"), "created_at": iso(d.get("created_at"))}
                        for d in ranked[:LISTED_INCIDENTS]]
    summary["truncated"] = len(docs) >= MAX_INCIDENTS
    summary["simulated_blocks"] = db["blocked_ips"].count_documents({"recorded_at": created})
    uploads = list(db["uploads"].find({"created_at": created}, {"status": 1, "rows_indexed": 1, "rows_rejected": 1}).limit(20000))
    notifications = {r["_id"]: r["n"] for r in db["notifications"].aggregate([
        {"$match": {"created_at": created, "test": {"$ne": True}}}, {"$group": {"_id": "$status", "n": {"$sum": 1}}}])}
    sent, failed = notifications.get("sent", 0), notifications.get("failed", 0)
    scores = list(db["ml_shadow_scores"].find({"window_start": created}, {"expires_at": 0}).limit(50000))
    rule_incidents = [d for d in docs if d.get("rule") == ml_monitor.RULE]
    model = db["ml_model"].find_one({}, sort=[("loaded_at", -1)])
    agree = ml_monitor.agreement(scores, rule_incidents) if scores else None
    return {
        "incidents": summary,
        "uploads": {"files": len(uploads), "by_status": {s: sum(1 for u in uploads if u.get("status") == s) for s in UPLOAD_LABELS if any(u.get("status") == s for u in uploads)},
                    "rows_indexed": sum(int(u.get("rows_indexed") or 0) for u in uploads), "rows_rejected": sum(int(u.get("rows_rejected") or 0) for u in uploads)},
        "notifications": {"by_status": notifications, "success_rate": round(sent / (sent + failed), 4) if sent + failed else None},
        "ml": {"available": model is not None, "windows": len(scores), "flagged": sum(1 for d in scores if d.get("flagged")),
               "recall": agree["recall"] if agree else None, "precision": agree["precision"] if agree else None,
               "benchmark": (model or {}).get("benchmark"), "model_version": (model or {}).get("model_version")},
    }


def collect(period: dict[str, Any], allowed: list[str], now: datetime) -> dict[str, Any]:
    """Every figure of the report. Raises Unavailable if any store cannot answer completely."""
    start, end = period["start"], period["end"]
    try:
        response = es().search(index="security-logs-*", allow_no_indices=True, ignore_unavailable=True, **es_request(start, end, period["kind"], allowed))
        figures = parse_es(response.body if hasattr(response, "body") else response, period["kind"], allowed)
    except (ApiError, TransportError) as exc:
        log.error("report: Elasticsearch failed: %s", type(exc).__name__)
        raise Unavailable("Elasticsearch is unavailable") from exc
    try:
        figures.update(read_mongo(start, end, period["days"]))
    except PyMongoError as exc:
        log.error("report: MongoDB failed: %s", type(exc).__name__)
        raise Unavailable("MongoDB is unavailable") from exc
    return {"kind": period["kind"], "period": period["period"], "label": period["label"], "start": iso(start), "end": iso(end),
            "partial": period["partial"], "days": period["days"], **figures}


def fingerprint(data: dict[str, Any]) -> str:
    """SHA-256 of the figures (not of the PDF): the same data always gives the same value, so an auditor can re-derive it."""
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


def duration(seconds: Any) -> str:
    if seconds is None:
        return "—"
    seconds = int(seconds)
    if seconds < 90:
        return f"{seconds} s"
    if seconds < 5400:
        return f"{round(seconds / 60)} min"
    return f"{seconds / 3600:.1f} h".replace(".", ",")


def pct(value: Any, digits: int = 1) -> str:
    return "—" if value is None else f"{value * 100:.{digits}f} %".replace(".", ",")


def num(value: Any) -> str:
    return "—" if value is None else f"{int(value):,}".replace(",", "\u00a0")  # no-break space: WinAnsi has it, the narrow one it lacks


def findings(data: dict[str, Any]) -> list[tuple[str, str]]:
    """The sentences of the executive summary, as (level, text). Level: info | warn | alert."""
    out: list[tuple[str, str]] = []
    a, inc = data["auth"], data["incidents"]
    if a["attempts"]:
        out.append(("info", f"{num(a['attempts'])} tentatives d'authentification : {pct(a['success_rate'])} de réussite, {num(a['failure'])} échec(s)."))
    else:
        out.append(("warn", "Aucune tentative d'authentification sur la période : vérifier que les journaux arrivent bien."))
    if a["top_failing_ips"]:
        top = a["top_failing_ips"][0]
        out.append(("warn" if top["failures"] >= 5 else "info", f"IP la plus en échec : {top['ip']} ({num(top['failures'])} échecs, pays {top['country']}, {num(top['users'])} compte(s) visé(s))."))
    if data["geo"]["enabled"]:
        if data["geo"]["foreign_success_total"]:
            countries = ", ".join(c["country"] for c in data["geo"]["foreign_by_country"][:5])
            out.append(("alert", f"{num(data['geo']['foreign_success_total'])} connexion(s) réussie(s) depuis un pays non autorisé ({countries})."))
        else:
            out.append(("info", "Aucune connexion réussie depuis un pays non autorisé."))
    if inc["total"]:
        serious = inc["by_severity"]["high"] + inc["by_severity"]["critical"]
        out.append(("alert" if serious else "warn", f"{num(inc['total'])} incident(s) dont {num(serious)} de gravité élevée ou critique ; {num(inc['by_status']['resolved'])} résolu(s), {num(inc['by_status']['open'])} à qualifier."))
        if inc["mttr"]["count"]:
            out.append(("info", f"Temps moyen de résolution (MTTR) : {duration(inc['mttr']['mean_s'])} ; médiane {duration(inc['mttr']['median_s'])}."))
        if inc["unacknowledged_overdue"]:
            out.append(("alert", f"{num(inc['unacknowledged_overdue'])} incident(s) restent sans prise en charge au-delà du délai de réponse."))
    else:
        out.append(("info", "Aucun incident enregistré sur la période."))
    if inc["simulated_blocks"]:
        out.append(("info", f"{num(inc['simulated_blocks'])} blocage(s) d'IP simulé(s) (aucune règle de pare-feu réelle n'est modifiée)."))
    n = data["notifications"]
    if n["success_rate"] is not None and n["success_rate"] < 1:
        out.append(("warn", f"Livraison des notifications : {pct(n['success_rate'])} (des échecs ont eu lieu)."))
    up = data["uploads"]
    bad = up["by_status"].get("failed", 0) + up["by_status"].get("partial", 0)
    if bad:
        out.append(("warn", f"{num(bad)} import(s) de fichiers partiel(s) ou en échec : les chiffres peuvent être incomplets."))
    if data["partial"]:
        out.append(("warn", "Période en cours : les chiffres seront complétés jusqu'à sa fin."))
    return out


# ---- the document -----------------------------------------------------------------------------------------------------------
TEAL, TEAL_LIGHT, INK, MUTED, LINE = colors.HexColor("#1d5c73"), colors.HexColor("#e8f1f4"), colors.HexColor("#112638"), colors.HexColor("#5b7080"), colors.HexColor("#cfdbe2")
SEVERITY_COLORS = {"low": colors.HexColor("#3b8ea5"), "medium": colors.HexColor("#e8a33d"), "high": colors.HexColor("#d9534f"), "critical": colors.HexColor("#8b1e3f")}
LEVEL_COLORS = {"info": colors.HexColor("#2e7d6b"), "warn": colors.HexColor("#c98a1d"), "alert": colors.HexColor("#b83232")}
_UNSUPPORTED = str.maketrans({"\u2192": "->", "\u2265": ">=", "\u2264": "<=", "\u2713": "OK", "\u2714": "OK", "\u03c3": "ecart-type", "\u2011": "-", "\u202f": "\u00a0"})


def plain(text: Any) -> str:
    """Limited to the characters the built-in Helvetica can draw (anything else becomes '?')."""
    return str(text).translate(_UNSUPPORTED).encode("cp1252", "replace").decode("cp1252")


def safe(text: Any) -> str:
    """plain(), escaped for the PDF's paragraph markup: log-derived text can never inject markup into the document."""
    return escape(plain(text))


def styles() -> dict[str, ParagraphStyle]:
    base = getSampleStyleSheet()["Normal"]
    def make(name, **kw):
        return ParagraphStyle(name, parent=base, fontName=kw.pop("fontName", "Helvetica"), textColor=kw.pop("textColor", INK), **kw)
    return {
        "body": make("body", fontSize=9.5, leading=13.5, alignment=TA_LEFT), "small": make("small", fontSize=8, leading=10.5, textColor=MUTED),
        "h1": make("h1", fontName="Helvetica-Bold", fontSize=16, leading=20, textColor=TEAL, spaceBefore=16, spaceAfter=6, keepWithNext=1),
        "h2": make("h2", fontName="Helvetica-Bold", fontSize=11.5, leading=15, textColor=INK, spaceBefore=10, spaceAfter=4, keepWithNext=1),
        "title": make("title", fontName="Helvetica-Bold", fontSize=30, leading=36, textColor=colors.white),
        "subtitle": make("subtitle", fontSize=13, leading=18, textColor=colors.white),
        "cell": make("cell", fontSize=8.5, leading=11), "cellb": make("cellb", fontName="Helvetica-Bold", fontSize=8.5, leading=11, textColor=colors.white),
        "kpi": make("kpi", fontName="Helvetica-Bold", fontSize=17, leading=20, textColor=TEAL), "kpil": make("kpil", fontSize=7.5, leading=9.5, textColor=MUTED),
        "bullet": make("bullet", fontSize=9.5, leading=13.5, leftIndent=12, bulletIndent=0),
    }


def table(rows: list[list[Any]], widths: list[float], st: dict[str, ParagraphStyle], *, row_height: float | None = None) -> Table:
    head = [Paragraph(safe(c), st["cellb"]) for c in rows[0]]
    body = [[Paragraph(safe(c), st["cell"]) for c in row] for row in rows[1:]]
    t = Table([head, *body], colWidths=widths, repeatRows=1, rowHeights=None if row_height is None else [None] + [row_height] * len(body))
    style = [("BACKGROUND", (0, 0), (-1, 0), TEAL), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LINEBELOW", (0, 0), (-1, -1), 0.25, LINE),
             ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4), ("LEFTPADDING", (0, 0), (-1, -1), 6)]
    style += [("BACKGROUND", (0, i), (-1, i), colors.HexColor("#f4f8fa")) for i in range(2, len(rows), 2)]
    t.setStyle(TableStyle(style))
    t.spaceAfter = 8
    return t


def empty_note(text: str, st: dict[str, ParagraphStyle]) -> Paragraph:
    note = Paragraph(f"<i>{safe(text)}</i>", st["small"])
    note.spaceAfter = 6
    return note


def kpi_tiles(items: list[tuple[str, str]], st: dict[str, ParagraphStyle], width: float) -> Table:
    cells = [[Paragraph(safe(value), st["kpi"]), Paragraph(safe(label), st["kpil"])] for label, value in items]
    per_row = 3
    rows = [[Table([[c[0]], [c[1]]], colWidths=[width / per_row - 8]) for c in cells[i:i + per_row]] for i in range(0, len(cells), per_row)]
    for row in rows:
        row.extend([""] * (per_row - len(row)))
    t = Table(rows, colWidths=[width / per_row] * per_row)
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), TEAL_LIGHT), ("BOX", (0, 0), (-1, -1), 0.5, LINE), ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.white),
                           ("TOPPADDING", (0, 0), (-1, -1), 8), ("BOTTOMPADDING", (0, 0), (-1, -1), 8), ("LEFTPADDING", (0, 0), (-1, -1), 10)]))
    return t


def auth_chart(series: list[dict[str, Any]], bucket: str, width: float) -> Drawing:
    drawing = Drawing(width, 170)
    chart = VerticalBarChart()
    chart.x, chart.y, chart.width, chart.height = 38, 38, width - 60, 112
    chart.data = [[p["success"] for p in series], [p["failure"] for p in series]]
    chart.categoryAxis.categoryNames = [(p["t"][11:13] + "h") if bucket == "hour" else p["t"][8:10] for p in series]
    chart.categoryAxis.labels.fontSize = 6.5
    chart.categoryAxis.labels.fontName = chart.valueAxis.labels.fontName = "Helvetica"
    chart.categoryAxis.labels.angle = 0
    chart.categoryAxis.visibleTicks = 0
    chart.valueAxis.valueMin = 0
    chart.valueAxis.labels.fontSize = 7
    chart.valueAxis.visibleGrid, chart.valueAxis.gridStrokeColor = 1, LINE
    chart.bars[0].fillColor, chart.bars[1].fillColor = colors.HexColor("#2e7d6b"), colors.HexColor("#d9534f")
    chart.groupSpacing, chart.barSpacing = 2, 0
    chart.barLabelFormat = None
    legend = Legend()
    legend.x, legend.y, legend.boxAnchor, legend.columnMaximum = width - 130, 166, "nw", 1
    legend.fontName, legend.fontSize, legend.strokeWidth, legend.dxTextSpace, legend.alignment = "Helvetica", 7.5, 0, 4, "right"
    legend.deltax, legend.deltay, legend.dx, legend.dy = 60, 10, 8, 8
    legend.colorNamePairs = [(colors.HexColor("#2e7d6b"), "Réussites"), (colors.HexColor("#d9534f"), "Échecs")]
    drawing.add(chart)
    drawing.add(legend)
    drawing.add(String(38, 158, "Heures (UTC)" if bucket == "hour" else "Jours du mois (UTC)", fontName="Helvetica", fontSize=7, fillColor=MUTED))
    return drawing


def severity_chart(by_severity: dict[str, int], width: float) -> Drawing:
    drawing = Drawing(width, 130)
    pie = Pie()
    pie.x, pie.y, pie.width, pie.height = 20, 10, 110, 110
    keys = [k for k in incidents.SEVERITIES if by_severity.get(k)]
    pie.data = [by_severity[k] for k in keys]
    pie.labels = None
    for i, k in enumerate(keys):
        pie.slices[i].fillColor = SEVERITY_COLORS[k]
    pie.slices.strokeColor = colors.white
    legend = Legend()
    legend.x, legend.y, legend.fontName, legend.fontSize, legend.strokeWidth, legend.alignment = 160, 95, "Helvetica", 8.5, 0, "right"
    legend.colorNamePairs = [(SEVERITY_COLORS[k], f"{SEVERITY_LABELS[k]} : {by_severity[k]}") for k in keys]
    drawing.add(pie)
    drawing.add(legend)
    return drawing


class NumberedCanvas(pdfcanvas.Canvas):
    """Two passes so every page can say 'Page x / y'. `pages` receives the final page count."""

    pages: dict[str, int] = {}

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._saved: list[dict[str, Any]] = []

    def showPage(self) -> None:  # noqa: N802 - reportlab API
        self._saved.append(dict(self.__dict__))
        self._startPage()

    def save(self) -> None:
        total = len(self._saved)
        self.pages["count"] = total
        for state in self._saved:
            self.__dict__.update(state)
            if self._pageNumber > 1:
                self.setFont("Helvetica", 8)
                self.setFillColor(MUTED)
                self.drawRightString(A4[0] - 2 * cm, 1.2 * cm, f"Page {self._pageNumber} / {total}")
            super().showPage()
        super().save()


def render_pdf(data: dict[str, Any], meta: dict[str, Any]) -> tuple[bytes, int]:
    """The document. `meta`: report_id, generated_at, by (username), role, fingerprint, allowed_countries. Returns (bytes, pages)."""
    st = styles()
    word, title = KIND_WORDS[data["kind"]]
    buffer = io.BytesIO()
    width = A4[0] - 4 * cm

    def cover(canv, _doc):
        canv.saveState()
        canv.setFillColor(TEAL)
        canv.rect(0, A4[1] * 0.46, A4[0], A4[1] * 0.54, stroke=0, fill=1)
        canv.setFillColor(colors.HexColor("#14485b"))
        canv.rect(0, A4[1] * 0.46, A4[0], 0.35 * cm, stroke=0, fill=1)
        canv.setFillColor(MUTED)
        canv.setFont("Helvetica", 8)
        canv.drawString(2 * cm, 1.2 * cm, "CONFIDENTIEL - Usage interne - Ne pas diffuser hors de l'organisation")
        canv.restoreState()

    def later(canv, _doc):
        canv.saveState()
        canv.setStrokeColor(LINE)
        canv.line(2 * cm, A4[1] - 1.6 * cm, A4[0] - 2 * cm, A4[1] - 1.6 * cm)
        canv.setFont("Helvetica-Bold", 8)
        canv.setFillColor(TEAL)
        canv.drawString(2 * cm, A4[1] - 1.3 * cm, "SentinelOps - " + title)
        canv.setFont("Helvetica", 8)
        canv.setFillColor(MUTED)
        canv.drawRightString(A4[0] - 2 * cm, A4[1] - 1.3 * cm, plain(data["label"]))
        canv.line(2 * cm, 1.6 * cm, A4[0] - 2 * cm, 1.6 * cm)
        canv.drawString(2 * cm, 1.2 * cm, "Confidentiel - Usage interne  |  " + plain(meta["report_id"]))
        canv.restoreState()

    doc = BaseDocTemplate(buffer, pagesize=A4, leftMargin=2 * cm, rightMargin=2 * cm, topMargin=2.2 * cm, bottomMargin=2.2 * cm,
                          title=f"{title} - {data['label']}", author="SentinelOps", subject="Rapport de sécurité - Scénario C",
                          creator="SentinelOps", keywords=f"sécurité, authentification, {data['kind']}, {data['period']}")
    doc.addPageTemplates([
        PageTemplate("cover", [Frame(2 * cm, 2 * cm, width, A4[1] - 4 * cm, id="c")], onPage=cover),
        PageTemplate("body", [Frame(2 * cm, 2 * cm, width, A4[1] - 4.2 * cm, id="b")], onPage=later),
    ])
    s: list[Any] = []

    # ---- cover
    s += [Spacer(1, 3.2 * cm), Paragraph("SENTINELOPS", st["subtitle"]), Spacer(1, 0.2 * cm), Paragraph(safe(title), st["title"]), Spacer(1, 0.3 * cm),
          Paragraph("Scénario C - Sécurité et authentification", st["subtitle"]), Spacer(1, 0.8 * cm),
          Paragraph(f"<b>{safe(data['label'])}</b>", ParagraphStyle("period", parent=st["subtitle"], fontSize=22, leading=28)), Spacer(1, 6.2 * cm)]
    info = [["Période (UTC)", f"du {data['start'][:10]} 00:00 au {data['end'][:10]} 00:00 (borne supérieure exclue)" + ("  -  période en cours" if data["partial"] else "")],
            ["Généré le", meta["generated_at"].replace("T", " ").replace("Z", " UTC")], ["Généré par", f"{meta['by']} ({meta['role']})"],
            ["Référence", meta["report_id"]], ["Empreinte des données", meta["fingerprint"]]]
    t = Table([[Paragraph(f"<b>{safe(k)}</b>", st["cell"]), Paragraph(safe(v), st["cell"])] for k, v in info], colWidths=[4.2 * cm, width - 4.2 * cm])
    t.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, -1), 0.25, LINE), ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5)]))
    s += [t, Spacer(1, 0.4 * cm), Paragraph("L'empreinte est le SHA-256 des chiffres de ce rapport : elle permet de vérifier qu'ils n'ont pas été modifiés. "
                                           "Ce document ne contient que des chiffres agrégés, aucune ligne de journal brute.", st["small"]),
          NextPageTemplate("body"), PageBreak()]

    # ---- executive summary
    a, inc, geo = data["auth"], data["incidents"], data["geo"]
    s += [Paragraph("1. Synthèse", st["h1"])]
    tiles = [("Événements analysés", num(data["events"]["total"])), ("Tentatives d'authentification", num(a["attempts"])), ("Taux de réussite", pct(a["success_rate"])),
             ("Échecs de connexion", num(a["failure"])), ("Incidents de sécurité", num(inc["total"])), ("MTTR médian", duration(inc["mttr"]["median_s"]))]
    s += [kpi_tiles(tiles, st, width), Spacer(1, 0.3 * cm), Paragraph("Points clés", st["h2"])]
    tags = {"info": "INFO", "warn": "ATTENTION", "alert": "ALERTE"}
    for level, text in findings(data):
        color = "#" + LEVEL_COLORS[level].hexval()[2:]
        s.append(Paragraph(f"<font color='{color}'><b>{tags[level]}</b></font>  {safe(text)}", st["bullet"]))
    s.append(Spacer(1, 0.2 * cm))

    # ---- authentication
    s += [Paragraph("2. Authentification", st["h1"]),
          Paragraph(f"{num(a['success'])} réussite(s) et {num(a['failure'])} échec(s) sur la période, {num(a['unique_users'])} compte(s) distinct(s), "
                    f"{num(a['unique_failing_ips'])} adresse(s) IP en échec.", st["body"]), Spacer(1, 0.2 * cm)]
    s.append(auth_chart(a["series"], a["bucket"], width) if a["series"] and a["attempts"] else empty_note("Aucune tentative d'authentification à représenter.", st))
    s.append(Paragraph("Échecs de connexion par adresse IP (10 premières)", st["h2"]))
    if a["top_failing_ips"]:
        s.append(table([["Adresse IP", "Échecs", "Comptes visés", "Pays"], *[[r["ip"], num(r["failures"]), num(r["users"]), r["country"]] for r in a["top_failing_ips"]]],
                       [width * 0.38, width * 0.16, width * 0.24, width * 0.22], st))
    else:
        s.append(empty_note("Aucun échec de connexion sur la période.", st))

    # ---- geography
    s += [Paragraph("3. Géolocalisation des connexions", st["h1"])]
    if not geo["enabled"]:
        s.append(Paragraph("La liste des pays autorisés n'est pas configurée : la détection de connexion depuis un pays non autorisé est désactivée.", st["body"]))
    else:
        s.append(Paragraph(f"Pays autorisés : <b>{safe(', '.join(geo['allowed']))}</b>. Connexions réussies depuis un autre pays : <b>{num(geo['foreign_success_total'])}</b>.", st["body"]))
        if geo["foreign_ips"]:
            s += [Spacer(1, 0.2 * cm), table([["Adresse IP", "Pays", "Connexions réussies"], *[[r["ip"], r["country"], num(r["logins"])] for r in geo["foreign_ips"]]],
                                             [width * 0.45, width * 0.2, width * 0.35], st)]
    s += [Paragraph("Pays d'origine des échecs de connexion", st["h2"])]
    if a["failure_countries"]:
        s.append(table([["Pays", "Échecs"], *[[r["country"], num(r["failures"])] for r in a["failure_countries"]]], [width * 0.6, width * 0.4], st))
    else:
        s.append(empty_note("Aucune géolocalisation disponible pour les échecs (les adresses privées ne sont jamais géolocalisées).", st))
    s.append(Paragraph("Seule une géolocalisation réelle est utilisée ; une adresse sans pays connu n'est jamais attribuée à un pays.", st["small"]))
    s.append(Spacer(1, 0.2 * cm))

    # ---- alerts
    s += [Paragraph("4. Alertes et incidents", st["h1"])]
    if inc["total"]:
        s += [severity_chart(inc["by_severity"], width), Spacer(1, 0.1 * cm),
              table([["Indicateur", "Valeur"], ["Incidents créés", num(inc["total"])], ["À qualifier", num(inc["by_status"]["open"])], ["Pris en charge", num(inc["by_status"]["acknowledged"])],
                     ["Résolus", num(inc["by_status"]["resolved"])], ["Délai moyen de prise en charge (MTTA)", duration(inc["mtta"]["mean_s"])],
                     ["Délai moyen de résolution (MTTR)", duration(inc["mttr"]["mean_s"])], ["Sans prise en charge hors délai", num(inc["unacknowledged_overdue"])],
                     ["Blocages d'IP simulés", num(inc["simulated_blocks"])]], [width * 0.65, width * 0.35], st)]
        s += [Paragraph("Incidents par règle", st["h2"]), table([["Règle", "Incidents"], *[[RULE_LABELS.get(r["rule"], r["rule"]), num(r["count"])] for r in inc["top_rules"]]], [width * 0.7, width * 0.3], st)]
        s += [Paragraph(f"Incidents les plus graves ({min(len(inc['items']), LISTED_INCIDENTS)} affichés)", st["h2"]),
              table([["Date (UTC)", "Gravité", "Règle", "IP", "État"], *[[(i["created_at"] or "")[:16].replace("T", " "), SEVERITY_LABELS.get(i["severity"], i["severity"]),
                                                                          RULE_LABELS.get(i["rule"], i["rule"]), i["ip"], STATUS_LABELS.get(i["status"], i["status"])] for i in inc["items"]]],
                    [width * 0.2, width * 0.13, width * 0.34, width * 0.19, width * 0.14], st)]
        if inc["truncated"]:
            s.append(empty_note(f"Plus de {MAX_INCIDENTS} incidents : les statistiques portent sur les {MAX_INCIDENTS} premiers.", st))
    else:
        s.append(empty_note("Aucun incident enregistré sur la période.", st))

    # ---- compliance
    c = data["compliance"]
    s += [Paragraph("5. Conformité et audit", st["h1"]),
          Paragraph("Volume d'événements par famille de journaux, pour démontrer la couverture de la surveillance.", st["body"]), Spacer(1, 0.2 * cm),
          table([["Famille de journaux", "Événements"], *[[CATEGORY_LABELS.get(k, k), num(n)] for k, n in sorted(data["events"]["by_category"].items(), key=lambda kv: -kv[1])]],
                [width * 0.7, width * 0.3], st) if data["events"]["by_category"] else empty_note("Aucun événement sur la période.", st)]
    s += [Paragraph("Actions administratives et modifications de configuration", st["h2"]),
          Paragraph(f"{num(c['admin']['iam'])} action(s) sur les identités, {num(c['admin']['configuration'])} modification(s) de configuration, "
                    f"{num(c['sensitive']['file'])} accès à des fichiers et {num(c['sensitive']['database'])} accès à des bases de données.", st["body"])]
    if c["top_actions"]:
        s += [Spacer(1, 0.2 * cm), Paragraph("Actions les plus fréquentes", st["h2"]), table([["Action", "Occurrences"], *[[r["action"], num(r["count"])] for r in c["top_actions"]]], [width * 0.7, width * 0.3], st)]
    if c["top_actors"]:
        s += [Paragraph("Comptes les plus actifs", st["h2"]), table([["Compte administrateur", "Actions"], *[[r["user"], num(r["count"])] for r in c["top_actors"]]], [width * 0.7, width * 0.3], st)]
    s.append(Spacer(1, 0.15 * cm))
    s.append(Paragraph(f"Détection d'intrusion : {num(data['intrusion']['events'])} événement(s), dont {num(data['intrusion']['critical'])} de niveau critique (tous types de journaux).", st["body"]))

    # ---- pipeline, notifications, ML
    up, n, ml = data["uploads"], data["notifications"], data["ml"]
    s += [Paragraph("6. Qualité des données et chaîne d'alerte", st["h1"]),
          Paragraph(f"{num(up['files'])} fichier(s) importé(s) : {num(up['rows_indexed'])} ligne(s) indexée(s), {num(up['rows_rejected'])} rejetée(s). "
                    + (", ".join(f"{UPLOAD_LABELS.get(k, k)} : {v}" for k, v in up["by_status"].items()) or "Aucun import sur la période") + ".", st["body"]),
          Paragraph("Notifications envoyées aux équipes : " + (", ".join(f"{k} : {v}" for k, v in sorted(n["by_status"].items())) or "aucune") +
                    f". Taux de livraison : {pct(n['success_rate'])}.", st["body"])]
    s += [Paragraph("7. Modèle d'apprentissage automatique (mode observation)", st["h1"])]
    if not ml["available"]:
        s.append(Paragraph("Le modèle n'est pas déployé : aucun score sur la période.", st["body"]))
    else:
        bench = ml.get("benchmark")
        s.append(Paragraph(f"{num(ml['windows'])} fenêtre(s) notée(s), {num(ml['flagged'])} signalée(s). Accord avec la règle des 5 échecs : rappel {pct(ml['recall'], 0)}, précision {pct(ml['precision'], 0)}. "
                           + (f"Test hors ligne : {bench['model']['caught']}/{bench['model']['incidents']} incidents simulés détectés contre {bench['rule']['caught']}/{bench['rule']['incidents']} pour la règle. " if bench else "")
                           + "Le modèle ne crée aucune alerte : les incidents de ce rapport proviennent uniquement des règles.", st["body"]))

    # ---- method
    s += [Paragraph("8. Méthode et limites", st["h1"])]
    for line in ["Période : intervalle UTC fermé à gauche et ouvert à droite ; les dates et heures sont en UTC.",
                 "Sources : Elasticsearch (événements normalisés), MongoDB (incidents, imports, notifications, scores du modèle). Si une source répond de façon partielle, le rapport n'est pas produit.",
                 "Les blocages d'IP sont simulés : ils sont enregistrés mais aucune règle de pare-feu n'est modifiée.",
                 "Le temps de réponse (MTTA, MTTR) ne couvre que les incidents pris en charge ou résolus dans l'application.",
                 "Un événement dont l'adresse IP est privée ou inconnue n'a pas de pays : il n'est jamais rattaché à un pays.",
                 "Ce rapport est généré automatiquement. Les chiffres sont des agrégats : pour le détail, utiliser l'explorateur de logs."]:
        s.append(Paragraph(safe(line), st["bullet"], bulletText="•"))
    s.append(Spacer(1, 0.4 * cm))
    s.append(KeepTogether([Paragraph("Validation", st["h2"]), table([["Généré par", "Date", "Revue par", "Date de revue"], [f"{meta['by']} ({meta['role']})", meta["generated_at"][:10], "", ""]],
                                                                    [width * 0.34, width * 0.2, width * 0.28, width * 0.18], st, row_height=26)]))

    counter: dict[str, int] = {}
    doc.build(s, canvasmaker=lambda *a, **k: _counting_canvas(counter, *a, **k))
    return buffer.getvalue(), counter["count"]


def _counting_canvas(counter: dict[str, int], *args: Any, **kwargs: Any) -> NumberedCanvas:
    canvas = NumberedCanvas(*args, **kwargs)
    canvas.pages = counter
    return canvas


# ---- generation, with its audit record ------------------------------------------------------------------------------------------
def report_id(period: dict[str, Any], digest: str) -> str:
    return f"SO-{'D' if period['kind'] == 'daily' else 'M'}-{period['period']}-{digest[:8].upper()}"


def filename(period: dict[str, Any]) -> str:
    return f"sentinelops-rapport-{KIND_WORDS[period['kind']][0]}-{period['period']}.pdf"


def generate(kind: Any, value: Any, *, user_id: str, username: str, role: str, allowed: list[str], now: datetime) -> tuple[bytes, dict[str, Any]]:
    period = parse_period(kind, value, now)
    data = collect(period, allowed, now)
    digest = fingerprint(data)
    meta = {"report_id": report_id(period, digest), "generated_at": iso(now), "by": username, "role": role, "fingerprint": digest}
    pdf, pages = render_pdf(data, meta)
    record = {"_id": f"{meta['report_id']}@{int(now.timestamp())}", "report_id": meta["report_id"], "kind": kind, "period": period["period"], "label": period["label"],
              "partial": period["partial"], "created_at": now, "generated_by": user_id, "generated_by_name": username, "role": role,
              "bytes": len(pdf), "pages": pages, "sha256": hashlib.sha256(pdf).hexdigest(), "data_fingerprint": digest}
    try:
        mongo()["reports"].insert_one(record)
    except PyMongoError as exc:  # the audit trail is part of the product: no record, no report
        log.error("report: could not record the generation: %s", type(exc).__name__)
        raise Unavailable("MongoDB is unavailable") from exc
    return pdf, record


def history(limit: int = 20) -> list[dict[str, Any]]:
    try:
        docs = mongo()["reports"].find({}).sort("created_at", -1).limit(limit)
        return [{"id": d["_id"], "report_id": d.get("report_id"), "kind": d.get("kind"), "period": d.get("period"), "label": d.get("label"),
                 "partial": bool(d.get("partial")), "created_at": iso(d.get("created_at")), "by": d.get("generated_by_name"), "role": d.get("role"),
                 "bytes": d.get("bytes"), "pages": d.get("pages"), "sha256": d.get("sha256")} for d in docs]
    except PyMongoError as exc:
        raise Unavailable("MongoDB is unavailable") from exc
