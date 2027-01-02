"""Daily and monthly PDF reports: the period, the figures, the document itself, the audit trail and access."""
import io
import re
from datetime import UTC, datetime, timedelta

import pytest
from elastic_transport import ConnectionError as EsConnectionError
from fakes import FakeUsers, signed_in, use_users
from pymongo.errors import PyMongoError
from pypdf import PdfReader

from app import create_app
from app.config import Config
from app.services import reports

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
HTML = {"Accept": "text/html"}


class Cfg(Config):
    TESTING = True
    ALLOWED_COUNTRIES = ("TN", "FR")


def buckets(**counts):
    return {"buckets": [{"key": k, "doc_count": v} for k, v in counts.items()]}


def es_response(**over):
    series = {"buckets": [{"key_as_string": "2026-11-01T00:00:00.000Z", "outcome": buckets(success=70, failure=10)},
                          {"key_as_string": "2026-11-02T00:00:00.000Z", "outcome": buckets(success=10, failure=10)}]}

    def ip(key, n, users, country):
        return {"key": key, "doc_count": n, "users": {"value": users},
                "country": {"buckets": [{"key": country, "doc_count": n}] if country else []}}

    response = {"timed_out": False, "_shards": {"total": 1, "failed": 0}, "hits": {"total": {"value": 130}}, "aggregations": {
        "categories": buckets(authentication=100, file=7, database=3, iam=4, configuration=2, intrusion_detection=5),
        "levels": buckets(INFO=120, CRITICAL=2),
        "auth": {"outcomes": buckets(success=80, failure=20), "users": {"value": 9}, "series": series},
        "failures": {"ips": {"value": 4}, "countries": buckets(TN=12, RU=8),
                     "top_ips": {"buckets": [ip("203.0.113.7", 8, 3, "RU"), ip("10.0.0.9", 5, 1, None)]}},
        "admin": {"actions": buckets(role_change=4, config_change=2), "actors": buckets(root=5)},
        "foreign": {"doc_count": 3, "countries": buckets(RU=2, DE=1),
                    "ips": {"buckets": [{"key": "185.220.101.4", "doc_count": 2, "country": buckets(RU=2)}]}},
    }}
    response.update(over)
    return response


class FakeES:
    def __init__(self, response=None, error=None):
        self.response, self.error, self.calls = response or es_response(), error, []

    def search(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return self.response


def figures(**over):
    base = {"events": {"total": 130, "by_category": {"authentication": 100, "file": 7}, "by_level": {"CRITICAL": 2}},
            "auth": {"success": 80, "failure": 20, "attempts": 100, "success_rate": 0.8, "unique_users": 9, "unique_failing_ips": 4, "bucket": "day",
                     "series": [{"t": "2026-11-01T00:00:00.000Z", "success": 70, "failure": 10}], "failure_countries": [{"country": "RU", "failures": 8}],
                     "top_failing_ips": [{"ip": "203.0.113.7", "failures": 8, "users": 3, "country": "RU"}]},
            "geo": {"allowed": ["TN", "FR"], "enabled": True, "foreign_success_total": 3, "foreign_by_country": [{"country": "RU", "logins": 2}],
                    "foreign_ips": [{"ip": "185.220.101.4", "logins": 2, "country": "RU"}]},
            "compliance": {"sensitive": {"file": 7, "database": 3}, "admin": {"iam": 4, "configuration": 2},
                           "top_actions": [{"action": "role_change", "count": 4}], "top_actors": [{"user": "root", "count": 5}]},
            "intrusion": {"events": 5, "critical": 2},
            "incidents": {"total": 2, "by_status": {"open": 1, "acknowledged": 0, "resolved": 1}, "by_severity": {"low": 0, "medium": 1, "high": 1, "critical": 0},
                          "per_day": [], "top_rules": [{"rule": "failed-logins-per-ip", "count": 2}], "mttr": {"count": 1, "mean_s": 3000, "median_s": 3000, "max_s": 3000},
                          "mtta": {"count": 1, "mean_s": 480, "median_s": 480, "max_s": 480}, "unacknowledged_overdue": 1, "simulated_blocks": 1, "truncated": False,
                          "items": [{"id": "i1", "rule": "login-from-disallowed-country", "severity": "high", "status": "open", "ip": "185.220.101.4", "country": "RU",
                                     "created_at": "2026-11-05T10:00:00Z"}]},
            "uploads": {"files": 2, "by_status": {"indexed": 1, "partial": 1}, "rows_indexed": 5090, "rows_rejected": 10},
            "notifications": {"by_status": {"sent": 3, "failed": 1}, "success_rate": 0.75},
            "ml": {"available": True, "windows": 400, "flagged": 4, "recall": 0.0, "precision": None, "model_version": "isolation-forest-auth-v1",
                   "benchmark": {"model": {"caught": 0, "incidents": 20}, "rule": {"caught": 20, "incidents": 20}}}}
    base.update(over)
    return {"kind": "monthly", "period": "2026-11", "label": "novembre 2026", "start": "2026-11-01T00:00:00Z", "end": "2026-12-01T00:00:00Z",
            "partial": False, "days": 30, **base}


META = {"report_id": "SO-M-2026-11-ABCDEF12", "generated_at": "2026-12-09T12:00:00Z", "by": "alice", "role": "auditor", "fingerprint": "ab" * 32}


def text_of(pdf: bytes) -> str:
    return "\n".join(page.extract_text() for page in PdfReader(io.BytesIO(pdf)).pages).replace("\xa0", " ")


# ---- the period -------------------------------------------------------------------------------------------------------------
class TestPeriod:
    def test_a_day_is_a_closed_open_utc_range(self):
        p = reports.parse_period("daily", "2026-12-08", NOW)
        assert (p["start"], p["end"], p["days"], p["partial"]) == (datetime(2026, 12, 8, tzinfo=UTC), datetime(2026, 12, 9, tzinfo=UTC), 1, False)
        assert p["label"] == "8 décembre 2026"

    @pytest.mark.parametrize(("value", "end", "days"), [("2026-11", datetime(2026, 12, 1, tzinfo=UTC), 30), ("2025-12", datetime(2026, 1, 1, tzinfo=UTC), 31),
                                                        ("2024-02", datetime(2024, 3, 1, tzinfo=UTC), 29)])
    def test_months_roll_over_years_and_leap_days(self, value, end, days):
        p = reports.parse_period("monthly", value, NOW)
        assert (p["end"], p["days"]) == (end, days)

    def test_the_first_of_the_month_is_written_the_french_way(self):
        assert reports.french_date(datetime(2026, 12, 1).date()) == "1er décembre 2026"

    def test_the_current_period_is_allowed_and_marked_partial(self):
        assert reports.parse_period("daily", "2026-12-09", NOW)["partial"] and reports.parse_period("monthly", "2026-12", NOW)["partial"]

    @pytest.mark.parametrize(("kind", "value"), [("weekly", "2026-11"), ("daily", "2026-11"), ("monthly", "2026-11-01"), ("daily", "2026-02-30"),
                                                 ("monthly", "2026-13"), ("monthly", "2026-00"), ("daily", None), ("monthly", ""),
                                                 ("daily", "2026-12-10"), ("monthly", "2027-01"), ("monthly", "1999-12"), (None, "2026-11"),
                                                 ("daily", "2026-12-08; drop"), ("monthly", ["2026-11"])])
    def test_everything_else_is_refused(self, kind, value):
        with pytest.raises(reports.BadRequest):
            reports.parse_period(kind, value, NOW)


# ---- the figures ---------------------------------------------------------------------------------------------------------------
class TestElasticsearch:
    def test_the_query_is_bounded_closed_open_and_refuses_partial_answers(self):
        start, end = datetime(2026, 11, 1, tzinfo=UTC), datetime(2026, 12, 1, tzinfo=UTC)
        q = reports.es_request(start, end, "monthly", ["TN"])
        assert q["query"] == {"range": {"@timestamp": {"gte": "2026-11-01T00:00:00Z", "lt": "2026-12-01T00:00:00Z"}}}
        assert q["size"] == 0 and q["track_total_hits"] and q["allow_partial_search_results"] is False and q["timeout"] == "20s"
        series = q["aggs"]["auth"]["aggs"]["series"]["date_histogram"]
        assert series["calendar_interval"] == "day" and series["extended_bounds"] == {"min": "2026-11-01T00:00:00Z", "max": "2026-11-30T23:59:59Z"}
        assert q["aggs"]["foreign"]["filter"]["bool"]["must_not"] == [{"terms": {"source.geo.country_iso_code": ["TN"]}}]

    def test_a_daily_report_counts_by_hour_and_no_allowed_list_disables_the_foreign_login_figure(self):
        q = reports.es_request(NOW - timedelta(days=1), NOW, "daily", [])
        assert q["aggs"]["auth"]["aggs"]["series"]["date_histogram"]["calendar_interval"] == "hour" and "foreign" not in q["aggs"]

    def test_the_answer_becomes_the_report_figures(self):
        out = reports.parse_es(es_response(), "monthly", ["TN", "FR"])
        assert out["auth"]["success"] == 80 and out["auth"]["failure"] == 20 and out["auth"]["success_rate"] == 0.8
        assert out["auth"]["top_failing_ips"][1] == {"ip": "10.0.0.9", "failures": 5, "users": 1, "country": "—"}  # private IP: no country
        assert out["geo"]["foreign_success_total"] == 3 and out["geo"]["foreign_ips"][0]["country"] == "RU"
        assert out["compliance"]["sensitive"] == {"file": 7, "database": 3} and out["compliance"]["admin"] == {"iam": 4, "configuration": 2}
        assert out["events"]["total"] == 130 and out["intrusion"] == {"events": 5, "critical": 2}

    def test_no_attempts_means_no_rate_rather_than_zero(self):
        response = es_response()
        response["aggregations"]["auth"]["outcomes"] = buckets()
        assert reports.parse_es(response, "monthly", [])["auth"]["success_rate"] is None

    @pytest.mark.parametrize("over", [{"timed_out": True}, {"_shards": {"total": 2, "failed": 1}}])
    def test_a_partial_answer_fails_the_report(self, over):
        with pytest.raises(reports.Unavailable):
            reports.parse_es(es_response(**over), "monthly", [])

    def test_an_unreachable_cluster_fails_the_report(self, monkeypatch):
        monkeypatch.setattr(reports, "es", lambda: FakeES(error=EsConnectionError("down")))
        with pytest.raises(reports.Unavailable, match="Elasticsearch"):
            reports.collect(reports.parse_period("monthly", "2026-11", NOW), [], NOW)


class TestSummary:
    def test_the_fingerprint_depends_only_on_the_figures_and_changes_with_any_of_them(self):
        a, b = figures(), figures()
        assert reports.fingerprint(a) == reports.fingerprint(b) and len(reports.fingerprint(a)) == 64
        b["auth"]["failure"] = 21
        assert reports.fingerprint(a) != reports.fingerprint(b)

    def test_key_findings_raise_what_matters(self):
        found = reports.findings(figures())
        text = " ".join(t for _, t in found)
        assert "80,0 %" in text and "203.0.113.7" in text and "3 connexion(s) réussie(s) depuis un pays non autorisé (RU)" in text
        assert "dont 1 de gravité élevée ou critique" in text and "MTTR" in text and "sans prise en charge" in text
        assert "75,0 %" in text and "1 import(s)" in text
        assert [level for level, t in found if "pays non autorisé" in t] == ["alert"]

    def test_a_silent_period_is_a_warning_not_a_clean_bill(self):
        quiet = figures(auth={**figures()["auth"], "attempts": 0, "success": 0, "failure": 0, "success_rate": None, "top_failing_ips": []},
                        incidents={**figures()["incidents"], "total": 0, "by_severity": {"low": 0, "medium": 0, "high": 0, "critical": 0}, "simulated_blocks": 0},
                        notifications={"by_status": {}, "success_rate": None}, uploads={"files": 0, "by_status": {}, "rows_indexed": 0, "rows_rejected": 0})
        assert any(level == "warn" and "vérifier que les journaux arrivent" in text for level, text in reports.findings(quiet))

    @pytest.mark.parametrize(("seconds", "text"), [(None, "—"), (45, "45 s"), (600, "10 min"), (7200, "2,0 h")])
    def test_durations_are_readable(self, seconds, text):
        assert reports.duration(seconds) == text

    def test_numbers_use_a_no_break_space_that_the_pdf_font_can_draw(self):
        assert reports.num(1234567) == "1\xa0234\xa0567" and reports.num(None) == "—"
        assert reports.plain(reports.num(1234567)) == "1\xa0234\xa0567"  # nothing is replaced by '?'


# ---- the document ----------------------------------------------------------------------------------------------------------------
class TestPdf:
    def test_it_is_a_pdf_with_every_section_and_the_exact_figures(self):
        pdf, pages = reports.render_pdf(figures(), META)
        assert pdf.startswith(b"%PDF") and pages == len(PdfReader(io.BytesIO(pdf)).pages) >= 3
        text = text_of(pdf)
        for heading in ("1. Synthèse", "2. Authentification", "3. Géolocalisation", "4. Alertes et incidents", "5. Conformité et audit",
                        "6. Qualité des données", "7. Modèle", "8. Méthode et limites", "Validation"):
            assert heading in text, heading
        for value in ("Rapport mensuel de conformité", "novembre 2026", "SO-M-2026-11-ABCDEF12", "alice (auditor)", "ab" * 32,
                      "203.0.113.7", "185.220.101.4", "80,0 %", "50 min", "role_change", "root", "0/20", "20/20", "CONFIDENTIEL"):
            assert value in text, value
        assert "?" not in text.replace("Le système", ""), "a character the font cannot draw was replaced"

    def test_every_body_page_is_numbered_x_of_y(self):
        pdf, pages = reports.render_pdf(figures(), META)
        footers = re.findall(r"Page (\d+) / (\d+)", text_of(pdf))
        assert [int(a) for a, _ in footers] == list(range(2, pages + 1)) and {int(b) for _, b in footers} == {pages}

    def test_the_document_carries_its_title_and_author_metadata(self):
        meta = PdfReader(io.BytesIO(reports.render_pdf(figures(), META)[0])).metadata
        assert meta.title == "Rapport mensuel de conformité - novembre 2026" and meta.author == "SentinelOps"

    def test_a_period_with_nothing_in_it_still_makes_a_readable_report(self):
        empty = figures(events={"total": 0, "by_category": {}, "by_level": {}}, ml={"available": False, "windows": 0, "flagged": 0, "recall": None, "precision": None, "benchmark": None, "model_version": None},
                        auth={"success": 0, "failure": 0, "attempts": 0, "success_rate": None, "unique_users": 0, "unique_failing_ips": 0, "bucket": "day", "series": [], "top_failing_ips": [], "failure_countries": []},
                        geo={"allowed": [], "enabled": False, "foreign_success_total": 0, "foreign_by_country": [], "foreign_ips": []},
                        compliance={"sensitive": {"file": 0, "database": 0}, "admin": {"iam": 0, "configuration": 0}, "top_actions": [], "top_actors": []},
                        incidents={**figures()["incidents"], "total": 0, "items": [], "by_severity": {"low": 0, "medium": 0, "high": 0, "critical": 0}, "simulated_blocks": 0})
        text = text_of(reports.render_pdf(empty, META)[0])
        assert "Aucun incident enregistré" in text and "Le modèle n'est pas déployé" in text and "désactivée" in text and "Aucun événement" in text

    def test_text_that_came_from_logs_cannot_inject_markup_or_break_the_build(self):
        hostile = '<b>x</b> <font size="40">BIG</font> </para> & <img src="file:///etc/passwd"/> é → ≥ 漢'
        data = figures()
        data["compliance"]["top_actors"] = [{"user": hostile, "count": 1}]
        data["auth"]["top_failing_ips"] = [{"ip": hostile, "failures": 1, "users": 1, "country": "<x"}]
        text = text_of(reports.render_pdf(data, META)[0])
        assert "<b>x</b>" in text and "<img" in text  # shown literally, not interpreted
        assert "->" in text and ">=" in text

    def test_a_daily_report_charts_hours(self):
        daily = figures(kind="daily", period="2026-12-08", label="8 décembre 2026", days=1)
        daily["auth"]["bucket"], daily["auth"]["series"] = "hour", [{"t": f"2026-12-08T{h:02d}:00:00.000Z", "success": h, "failure": 1} for h in range(24)]
        text = text_of(reports.render_pdf(daily, META)[0])
        assert "Rapport quotidien" in text and "Heures (UTC)" in text


# ---- reading MongoDB, generating, and the audit trail ----------------------------------------------------------------------------
@pytest.fixture
def stores(mongo_db, monkeypatch):
    monkeypatch.setattr(reports, "mongo", lambda: mongo_db)
    fes = FakeES()
    monkeypatch.setattr(reports, "es", lambda: fes)
    return mongo_db, fes


@pytest.mark.mongo
class TestMongo:
    def seed(self, db):
        inside, outside = datetime(2026, 11, 10, tzinfo=UTC), datetime(2026, 10, 31, 23, 59, tzinfo=UTC)
        def incident(i, at, sev, status="open", **extra):
            return {"_id": f"r:{i}", "rule": "failed-logins-per-ip", "severity": sev, "status": status, "source_ip": f"198.51.100.{i}", "created_at": at,
                    "window_start": at, "window_end": at + timedelta(minutes=5), **extra}
        db["incidents"].insert_many([incident(1, inside, "medium", "resolved", resolved_at=inside + timedelta(hours=1)), incident(2, inside, "high"),
                                     incident(3, outside, "high"), incident(4, datetime(2026, 12, 1, tzinfo=UTC), "high")])
        db["blocked_ips"].insert_many([{"recorded_at": inside}, {"recorded_at": outside}])
        db["uploads"].insert_many([{"status": "indexed", "rows_indexed": 10, "rows_rejected": 0, "created_at": inside},
                                   {"status": "failed", "rows_indexed": 0, "rows_rejected": 5, "created_at": inside},
                                   {"status": "indexed", "rows_indexed": 99, "created_at": outside}])
        db["notifications"].insert_many([{"status": "sent", "created_at": inside}, {"status": "failed", "created_at": inside},
                                         {"status": "sent", "created_at": inside, "test": True}, {"status": "sent", "created_at": outside}])

    def test_only_the_period_is_counted_closed_open(self, stores):
        db, _ = stores
        self.seed(db)
        out = reports.read_mongo(datetime(2026, 11, 1, tzinfo=UTC), datetime(2026, 12, 1, tzinfo=UTC), 30)
        assert out["incidents"]["total"] == 2 and out["incidents"]["by_severity"]["high"] == 1 and out["incidents"]["simulated_blocks"] == 1
        assert out["incidents"]["mttr"]["mean_s"] == 3600
        assert out["incidents"]["items"][0]["severity"] == "high"  # most severe first
        assert out["uploads"] == {"files": 2, "by_status": {"indexed": 1, "failed": 1}, "rows_indexed": 10, "rows_rejected": 5}
        assert out["notifications"] == {"by_status": {"sent": 1, "failed": 1}, "success_rate": 0.5}  # test messages excluded
        assert out["ml"]["available"] is False and out["ml"]["windows"] == 0

    def test_the_ml_section_comes_from_the_stored_scores(self, stores):
        db, _ = stores
        db["ml_model"].insert_one({"_id": "m", "model_version": "v1", "loaded_at": NOW, "benchmark": {"model": {"caught": 0, "incidents": 20}, "rule": {"caught": 20, "incidents": 20}}})
        at = datetime(2026, 11, 3, tzinfo=UTC)
        db["ml_shadow_scores"].insert_many([{"source_ip": "a", "window_start": at, "window_end": at + timedelta(minutes=5), "flagged": True},
                                            {"source_ip": "b", "window_start": at, "window_end": at + timedelta(minutes=5), "flagged": False}])
        db["incidents"].insert_one({"_id": "r:1", "rule": "failed-logins-per-ip", "severity": "medium", "source_ip": "a", "created_at": at, "window_start": at, "window_end": at + timedelta(minutes=5)})
        ml = reports.read_mongo(datetime(2026, 11, 1, tzinfo=UTC), datetime(2026, 12, 1, tzinfo=UTC), 30)["ml"]
        assert (ml["windows"], ml["flagged"], ml["recall"], ml["precision"], ml["model_version"]) == (2, 1, 1.0, 1.0, "v1")

    def test_generating_writes_an_audit_record_that_matches_the_bytes(self, stores):
        db, fes = stores
        self.seed(db)
        pdf, record = reports.generate("monthly", "2026-11", user_id="u1", username="alice", role="auditor", allowed=["TN"], now=NOW)
        import hashlib
        assert record["sha256"] == hashlib.sha256(pdf).hexdigest() and record["bytes"] == len(pdf)
        assert record["report_id"].startswith("SO-M-2026-11-") and record["report_id"][-8:] == record["data_fingerprint"][:8].upper()
        stored = db["reports"].find_one({})
        assert stored["generated_by"] == "u1" and stored["generated_by_name"] == "alice" and stored["pages"] == record["pages"]
        assert record["data_fingerprint"] in text_of(pdf).replace("\n", "")
        assert fes.calls[0]["index"] == "security-logs-*"

    def test_the_same_figures_give_the_same_reference(self, stores):
        db, _ = stores
        first = reports.generate("monthly", "2026-11", user_id="u", username="a", role="admin", allowed=[], now=NOW)[1]
        second = reports.generate("monthly", "2026-11", user_id="u", username="a", role="admin", allowed=[], now=NOW + timedelta(hours=1))[1]
        assert first["report_id"] == second["report_id"] and db["reports"].count_documents({}) == 2

    def test_no_audit_record_means_no_report(self, stores, monkeypatch):
        db, _ = stores

        class Broken:
            def __getitem__(self, name):
                if name == "reports":
                    raise PyMongoError("down")
                return db[name]

        monkeypatch.setattr(reports, "mongo", lambda: Broken())
        with pytest.raises(reports.Unavailable):
            reports.generate("monthly", "2026-11", user_id="u", username="a", role="admin", allowed=[], now=NOW)

    def test_a_mongo_failure_while_reading_fails_the_report(self, stores, monkeypatch):
        class Broken:
            def __getitem__(self, name):
                raise PyMongoError("down")

        monkeypatch.setattr(reports, "mongo", lambda: Broken())
        with pytest.raises(reports.Unavailable, match="MongoDB"):
            reports.generate("monthly", "2026-11", user_id="u", username="a", role="admin", allowed=[], now=NOW)

    def test_history_is_newest_first_with_a_public_shape(self, stores):
        reports.generate("monthly", "2026-11", user_id="u", username="a", role="admin", allowed=[], now=NOW)
        reports.generate("daily", "2026-12-08", user_id="u", username="a", role="admin", allowed=[], now=NOW + timedelta(minutes=1))
        items = reports.history()
        assert [i["kind"] for i in items] == ["daily", "monthly"] and items[0]["by"] == "a" and "generated_by" not in items[0]


# ---- over HTTP ------------------------------------------------------------------------------------------------------------------------
@pytest.fixture
def web(stores, monkeypatch):
    users = use_users(monkeypatch, FakeUsers())
    app = create_app(Cfg)
    return (lambda role: signed_in(app.test_client(), monkeypatch, role, username=f"{role}-1", users=users)), stores[0], app, stores[1]


@pytest.mark.mongo
class TestHttp:
    @pytest.mark.parametrize("role", ["admin", "analyst", "auditor"])
    def test_every_role_previews_generates_and_sees_the_history(self, web, role):
        client = web[0](role)
        assert client.get("/reports", headers=HTML).status_code == 200
        preview = client.get("/api/v1/reports/compliance/preview?kind=monthly&period=2026-11").get_json()
        assert preview["figures"]["auth"]["attempts"] == 100 and preview["findings"] and len(preview["fingerprint"]) == 64
        response = client.post("/api/v1/reports/compliance", json={"kind": "monthly", "period": "2026-11"})
        assert response.status_code == 200 and response.mimetype == "application/pdf" and response.data.startswith(b"%PDF")
        assert response.headers["Content-Disposition"] == 'attachment; filename="sentinelops-rapport-mensuel-2026-11.pdf"'
        assert response.headers["X-Report-Id"].startswith("SO-M-2026-11-") and response.headers["Cache-Control"] == "no-store"
        assert client.get("/api/v1/reports").get_json()["items"][0]["by"] == f"{role}-1"

    def test_the_monthly_link_form_returns_the_same_kind_of_document_and_is_audited(self, web):
        client = web[0]("auditor")
        response = client.get("/api/v1/reports/compliance?month=2026-11")
        assert response.status_code == 200 and response.mimetype == "application/pdf" and response.data.startswith(b"%PDF")
        assert response.headers["X-Report-Id"].startswith("SO-M-2026-11-") and web[1]["reports"].count_documents({}) == 1
        for query in ("", "?month=2026-13", "?month=2030-01", "?month=2026-11-01"):
            assert client.get(f"/api/v1/reports/compliance{query}").status_code == 400, query
        assert web[2].test_client().get("/api/v1/reports/compliance?month=2026-11").status_code == 401

    def test_a_preview_records_nothing(self, web):
        web[0]("auditor").get("/api/v1/reports/compliance/preview?kind=daily&period=2026-12-08")
        assert web[1]["reports"].count_documents({}) == 0

    def test_anonymous_callers_are_refused(self, web):
        anonymous = web[2].test_client()
        assert anonymous.get("/api/v1/reports").status_code == 401
        assert anonymous.get("/api/v1/reports/compliance/preview?kind=monthly&period=2026-11").status_code == 401
        assert anonymous.post("/api/v1/reports/compliance", json={}).status_code == 401

    def test_generation_needs_the_csrf_token(self, web):
        client = web[0]("auditor")
        del client.environ_base["HTTP_X_CSRF_TOKEN"]
        assert client.post("/api/v1/reports/compliance", json={"kind": "monthly", "period": "2026-11"}).status_code == 403

    @pytest.mark.parametrize("body", [None, [], {}, {"kind": "weekly", "period": "2026-11"}, {"kind": "monthly"}, {"kind": "monthly", "period": "2027-01"}])
    def test_a_bad_request_is_a_400_and_records_nothing(self, web, body, monkeypatch):
        monkeypatch.setattr("app.routes.reports.now", lambda: NOW)
        response = web[0]("analyst").post("/api/v1/reports/compliance", json=body)
        assert response.status_code == 400 and response.get_json()["error"] == "Bad Request"
        assert web[1]["reports"].count_documents({}) == 0

    def test_an_unavailable_store_is_a_503_with_no_pdf_and_no_record(self, web):
        web[3].error = EsConnectionError("down")
        response = web[0]("analyst").post("/api/v1/reports/compliance", json={"kind": "monthly", "period": "2026-11"})
        assert response.status_code == 503 and response.get_json() == {"error": "Service Unavailable", "detail": "Elasticsearch is unavailable"}
        assert web[1]["reports"].count_documents({}) == 0

    def test_the_cli_writes_the_file_and_records_the_generation(self, web, tmp_path):
        out = tmp_path / "r.pdf"
        result = web[2].test_cli_runner().invoke(args=["reports", "generate", "--kind", "monthly", "--period", "2026-11", "--out", str(out)])
        assert result.exit_code == 0, result.output
        assert out.read_bytes().startswith(b"%PDF") and web[1]["reports"].find_one({})["generated_by"] == "cli"
        bad = web[2].test_cli_runner().invoke(args=["reports", "generate", "--kind", "monthly", "--period", "2030-01", "--out", str(out)])
        assert bad.exit_code == 1 and "not started" in bad.output
