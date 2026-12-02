"""Layout, menu, 404 and the front-end safety rule (SCRUM-27)."""
import re
from pathlib import Path

import pytest

from app import create_app
from app.routes.pages import NAV

APP_DIR = Path(__file__).resolve().parents[1] / "app"
BROWSER = {"Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"}


@pytest.fixture
def client():
    app = create_app()
    app.config["TESTING"] = True
    return app.test_client()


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
