"""Layout, menu, 404 and the front-end safety rule (SCRUM-27)."""
import re
from contextlib import nullcontext
from html import unescape
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit

import pytest

from app import create_app
from app.routes import pages
from app.routes.pages import NAV
from fakes import FakeCollection, session_cookie, signed_in

APP_DIR = Path(__file__).resolve().parents[1] / "app"
BROWSER = {"Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(pages, "urlopen", lambda url, *, timeout: nullcontext())
    monkeypatch.setattr(pages, "mongo", lambda: {"incidents": FakeCollection()})
    app = create_app()
    app.config["TESTING"] = True
    return signed_in(app.test_client(), monkeypatch)


def page_paths(client):
    with client.application.test_request_context():
        from flask import url_for

        return [url_for(item["endpoint"]) for item in NAV]


def test_every_menu_page_uses_the_shared_layout(client):
    for path in page_paths(client):
        html = client.get(path, headers=BROWSER).get_data(as_text=True)
        assert 'lang="fr"' in html and 'id="sidebar"' in html and 'aria-label="Fil d\'Ariane"' in html, path
        assert 'id="notices"' in html and "<footer" in html and "Mahdi Gharbi" in html, path
        assert "health-indicator" in html and "js/common.js" in html, path
        assert html.count('aria-current="page"') >= 1, path  # the active menu entry / breadcrumb


def test_menu_lists_only_pages_that_exist(client):
    for path in page_paths(client):
        assert client.get(path, headers=BROWSER).status_code == 200, path


def test_browser_gets_the_html_404(client):
    response = client.get("/pas-de-page", headers=BROWSER)
    assert response.status_code == 404 and response.mimetype == "text/html"
    assert "Page introuvable" in response.get_data(as_text=True)


@pytest.mark.parametrize("path,headers", [("/api/v1/nope", BROWSER), ("/api/nope", BROWSER), ("/nope", {}),
                                          ("/nope", {"Accept": "application/json"})])
def test_api_and_non_browser_clients_keep_the_json_404(client, path, headers):
    response = client.get(path, headers=headers)
    assert response.status_code == 404 and response.get_json()["error"] == "Not Found"


def test_static_files_referenced_by_templates_exist(client):
    refs = set()
    for template in (APP_DIR / "templates").rglob("*.html"):
        refs |= set(re.findall(r"url_for\('static', filename='([^']+)'\)", template.read_text()))
    assert refs
    for ref in refs:
        assert (APP_DIR / "static" / ref).is_file(), ref


def test_page_scripts_never_parse_api_data_as_html():
    """Log content is attacker-controlled: only textContent / DOM nodes are allowed."""
    forbidden = re.compile(r"\.innerHTML|\.outerHTML|insertAdjacentHTML|document\.write|\beval\(|new Function|\.html\(")
    scripts = list((APP_DIR / "static" / "js").glob("*.js"))
    assert scripts
    for script in scripts:
        code = "\n".join(line for line in script.read_text().splitlines() if not line.strip().startswith(("*", "//", "/*")))
        assert not forbidden.search(code), f"{script.name}: {forbidden.search(code).group(0)}"


def test_templates_never_disable_escaping():
    for template in (APP_DIR / "templates").rglob("*.html"):
        text = template.read_text()
        assert "|safe" not in text.replace(" ", "") and "autoescape false" not in text, template.name


def test_overview_has_the_four_cards_charts_and_quick_links(client):
    html = client.get("/", headers=BROWSER).get_data(as_text=True)
    for element_id in ("kpi-total", "kpi-today", "kpi-errors", "kpi-files", "trend", "levels", "latest", "pause"):
        assert f'id="{element_id}"' in html, element_id
    assert 'href="/upload"' in html
    assert 'data-search-url="/search"' in html
    for control in ("soc-days", "soc-event-day", "failing-ips", "refresh-info"):
        assert f'id="{control}"' in html
    assert "chart.js@4.4.4" in html


def test_upload_page_has_dropzone_checks_progress_and_history(client):
    client.application.config["MAX_CONTENT_LENGTH"] = 7 * 1024 * 1024
    html = client.get("/upload", headers=BROWSER).get_data(as_text=True)
    assert 'data-max-bytes="7340032"' in html and "maximum 7 Mo" in html  # the browser checks the server's limit
    for element_id in ("dropzone", "file", "preview-button", "upload-button", "progress", "tracking",
                       "filter-status", "filter-from", "filter-to", "history"):
        assert f'id="{element_id}"' in html, element_id
    assert 'id="format"' not in html
    assert 'accept=".csv,.jsonl,.txt"' in html and "datatables.net/2.1.8" in html and "jquery-3.7.1" in html
    assert '<th scope="col">Format</th>' in html
    assert 'value="processing">Ingestion en cours' in html and 'value="indexed">Indexé' in html


def test_third_party_scripts_are_version_pinned():
    for template in (APP_DIR / "templates").rglob("*.html"):
        if template.name == "api_docs.html":
            continue  # pinned through a template variable, checked in test_openapi
        for url in re.findall(r'(?:src|href)="(https://[^"]+)"', template.read_text()):
            assert re.search(r"\d+\.\d+\.\d+", url), f"{template.name}: {url}"


def test_search_page_has_all_filters_results_detail_and_export(client):
    html = client.get("/search", headers=BROWSER).get_data(as_text=True)
    for element_id in ("q", "level", "service", "from", "to", "reset", "summary", "export", "results", "detail", "detail-close"):
        assert f'id="{element_id}"' in html, element_id
    for level in ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"):
        assert f">{level}</option>" in html
    assert "<dialog" in html and "Rechercher</button>" in html and "90 jours" in html
    for column in ("Date / heure", "Niveau", "Service", "Message / contexte", "Actions"):
        assert column in html


def test_history_page_and_menu(client):
    html = client.get("/history", headers=BROWSER).get_data(as_text=True)
    assert 'id="history-list"' in html and "js/history.js" in html
    assert [item["label"] for item in NAV] == ["Vue SOC", "Incidents", "Alertes", "Modèle ML", "Rapports", "Importer", "Explorer",
                                               "Historique", "Kibana / ELK"]
    assert 'href="/search"' in client.get("/", headers=BROWSER).get_data(as_text=True)


@pytest.mark.parametrize(("origin", "port", "expected"), [
    ("http://localhost:8000", 5601, "http://localhost:5601"),
    ("http://127.0.0.1:8100", 5701, "http://127.0.0.1:5701"),
    ("http://[::1]:8000", 5601, "http://[::1]:5601"),
])
def test_kibana_page_embeds_only_the_saved_dashboard(client, origin, port, expected):
    client.application.config["KIBANA_PORT"] = port
    # This test visits several hosts and the test client files cookies per host (and mishandles IPv6 ones), so it sends the
    # signed session cookie itself, from a client that keeps no cookie jar.
    cookie = {"Cookie": f"session={session_cookie(client.application, client.user)}"}
    response = client.application.test_client(use_cookies=False).get(
        "/kibana?period=15m", base_url=origin, headers={**BROWSER, **cookie})
    html = response.get_data(as_text=True)
    source = unescape(re.search(r'data-src="([^"]+)"', html)[1])
    url, options = source.split("?", 1)

    assert response.status_code == 200
    assert 'href="/kibana"' in html and "Kibana / ELK" in html
    assert url == f"{expected}/app/dashboards#/view/sentinelops-security-authentication"
    assert parse_qs(options) == {
        "embed": ["true"],
        "hide-filter-bar": ["true"],
        "_a": ["(viewMode:view)"],
        "_g": ["(refreshInterval:(pause:!f,value:500),time:(from:now-15m,to:now))"],
    }
    assert 'href="/kibana?dashboard=authentication&amp;period=15m" aria-current="true"' in html
    assert "Actualiser" in html and "Ouvrir dans Kibana" not in html


def test_unknown_kibana_period_uses_the_default(client):
    html = client.get("/kibana?period=unknown").get_data(as_text=True)
    assert 'href="/kibana?dashboard=authentication&amp;period=15m" aria-current="true"' in html
    assert "now-15m" in html
    assert "Intervalle configuré · 0,5 s" in html


def test_kibana_switches_dashboards_and_keeps_the_period(client):
    html = client.get("/kibana?dashboard=intrusions&period=24h").get_data(as_text=True)
    assert '/view/sentinelops-security-intrusions?' in html and 'now-24h' in html
    assert 'href="/kibana?dashboard=intrusions&amp;period=24h" aria-current="page"' in html
    assert 'href="/kibana?dashboard=audit&amp;period=24h"' in html
    assert 'name="dashboard" value="intrusions"' in html


@pytest.mark.parametrize(("error", "message"), [
    (HTTPError("", 404, "Not Found", {}, None), "doit être importé"),
    (URLError("Connection refused"), "est indisponible"),
])
def test_kibana_page_explains_why_a_dashboard_cannot_load(client, monkeypatch, error, message):
    def fail(url, *, timeout):
        assert urlsplit(url).path == "/api/saved_objects/dashboard/sentinelops-security-authentication"
        raise error

    monkeypatch.setattr(pages, "urlopen", fail)
    response = client.get("/kibana")
    html = response.get_data(as_text=True)
    assert response.status_code == 200
    assert message in html and '<iframe' not in html


def test_incident_inbox_and_evidence(client, monkeypatch):
    from types import SimpleNamespace

    incident_id = "failed-logins-per-ip:300:1796745600:192.0.2.41"
    record = {
        "_id": incident_id, "rule": "failed-logins-per-ip", "status": "open",
        "severity": "medium", "source_ip": "192.0.2.41", "simulated": True,
        "event_ids": ["known-log", "pending-log"], "created_at": "2026-12-08 13:00",
    }
    collection = FakeCollection()
    collection.insert_one(record)
    monkeypatch.setattr(pages, "mongo", lambda: {"incidents": collection})

    def search(**params):
        assert params["query"] == {"ids": {"values": ["known-log", "pending-log"]}}
        return {"hits": {"hits": [{"_id": "known-log", "_source": {
            "@timestamp": "2026-12-08T13:00:00Z", "message": "<script>alert(1)</script>",
        }}]}}

    monkeypatch.setattr(pages, "es", lambda: SimpleNamespace(search=search))
    inbox = client.get("/incidents", headers=BROWSER)
    assert inbox.status_code == 200
    assert f"/incidents/{incident_id}" in inbox.get_data(as_text=True)
    detail = client.get(f"/incidents/{incident_id}", headers=BROWSER)
    html = detail.get_data(as_text=True)
    assert detail.status_code == 200
    assert "/api/v1/logs/known-log" in html and "pending-log" in html
    assert "<script>alert(1)" not in html and "&lt;script&gt;" in html
    assert client.get("/incidents/unknown", headers=BROWSER).status_code == 404


def test_incidents_empty(client):
    assert "Aucun incident enregistré" in client.get("/incidents", headers=BROWSER).get_data(as_text=True)
