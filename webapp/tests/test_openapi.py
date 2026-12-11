"""The API documentation must not drift from the application (SCRUM-34)."""
import json
import re
from datetime import UTC, datetime
from pathlib import Path

import pytest

from app import create_app
from app.openapi import DOC_DEFAULTS, build_spec
from app.services.search import parse_params
from app.services.uploads import STATUSES

REPO = Path(__file__).resolve().parents[2]
DOCS_ROUTES = {"/apidocs", "/api/docs", "/api/openapi.json"}
HTML_SIGN_IN = {"auth.login_page", "auth.login_submit", "auth.logout"}  # the form pages; the JSON twins are documented
HTML_PAGES = {"alerts.alerts_page", "ml.ml_page", "reports.reports_page"}  # pages that live beside their API
SPEC = build_spec(DOC_DEFAULTS)


@pytest.fixture
def app():
    app = create_app()
    app.config["TESTING"] = True
    return app


def app_operations(app) -> set[tuple[str, str]]:
    ops = set()
    for rule in app.url_map.iter_rules():
        if (rule.endpoint == "static" or rule.endpoint.startswith("pages.") or rule.rule in DOCS_ROUTES
                or rule.endpoint in HTML_SIGN_IN or rule.endpoint in HTML_PAGES):
            continue
        path = re.sub(r"<(?:\w+:)?(\w+)>", r"{\1}", rule.rule)
        ops |= {(path, method.lower()) for method in rule.methods - {"HEAD", "OPTIONS"}}
    return ops


def documented_operations() -> set[tuple[str, str]]:
    return {(path, method) for path, item in SPEC["paths"].items() for method in item}


def test_every_route_is_documented_and_nothing_extra(app):
    assert documented_operations() == app_operations(app)


class _Recorder(dict):
    """Records which query parameters the search code actually reads."""

    def __init__(self):
        super().__init__()
        self.read: set[str] = set()

    def get(self, key, default=None):
        self.read.add(key)
        return default


def query_names(path: str) -> set[str]:
    return {p["name"] for p in SPEC["paths"][path]["get"]["parameters"] if p["in"] == "query"}


def test_search_and_export_document_exactly_the_parameters_the_code_reads():
    seen = _Recorder()
    parse_params(seen, now=datetime(2026, 12, 1, tzinfo=UTC))
    assert query_names("/api/v1/logs") == seen.read
    assert query_names("/api/v1/logs/export") == seen.read - {"page", "record"}


def test_every_operation_is_complete():
    for path, method in documented_operations():
        op = SPEC["paths"][path][method]
        assert op["summary"] and op["tags"] and op["responses"], (path, method)
        declared = {p["name"] for p in op.get("parameters", []) if p["in"] == "path"}
        assert declared == set(re.findall(r"{(\w+)}", path)), (path, method)


def test_every_reference_resolves():
    refs = set(re.findall(r'"#/components/schemas/(\w+)"', json.dumps(SPEC)))
    assert refs and refs <= set(SPEC["components"]["schemas"])


def test_error_responses_and_upload_states_are_documented():
    for path in ("/api/v1/files", "/api/v1/files/validate"):
        assert {"400", "413"} <= set(SPEC["paths"][path]["post"]["responses"])
    for path in ("/api/v1/logs", "/api/v1/logs/export", "/api/v1/stats", "/api/v1/search-history"):
        assert {"400", "503"} <= set(SPEC["paths"][path]["get"]["responses"])
    assert SPEC["components"]["schemas"]["Upload"]["properties"]["status"]["enum"] == list(STATUSES)
    text = SPEC["info"]["description"]
    assert "X-CSRF-Token" in text and "none yet" not in text.split("Rate limiting")[0] and "Pagination" in text


def test_only_the_open_endpoints_skip_the_session_and_every_other_one_documents_401_and_403():
    open_ops = {("/health", "get"), ("/api/v1/auth/session", "get"), ("/api/v1/auth/login", "post")}
    for path, method in documented_operations():
        op = SPEC["paths"][path][method]
        if (path, method) in open_ops:
            assert op["security"] == [], (path, method)
            assert "401" not in op["responses"] or path == "/api/v1/auth/login"
        else:
            assert op["security"] == [{"sessionCookie": []}], (path, method)
            assert {"401", "403"} <= set(op["responses"]), (path, method)
        if method == "post":
            assert any(p["name"] == "X-CSRF-Token" and p["in"] == "header" for p in op["parameters"]), (path, method)


def test_no_response_is_documented_that_cannot_happen_yet():
    codes = {code for path, method in documented_operations() for code in SPEC["paths"][path][method]["responses"]}
    assert "429" not in codes  # rate limiting arrives with SCRUM-33


def test_swagger_ui_alias_and_document(app):
    client = app.test_client()
    page = client.get("/apidocs")
    html = page.get_data(as_text=True)
    assert page.status_code == 200 and "swagger-ui-bundle.js" in html and "validatorUrl: null" in html
    assert re.search(r"swagger-ui-dist@\d+\.\d+\.\d+/", html), "the CDN version must be pinned"
    alias = client.get("/api/docs")
    assert alias.status_code == 302 and alias.headers["Location"].endswith("/apidocs")
    doc = client.get("/api/openapi.json").get_json()
    assert doc["openapi"] == "3.0.3" and set(doc["paths"]) == set(SPEC["paths"])


def test_document_reflects_the_running_configuration(app):
    app.config["STATS_MAX_DAYS"] = 45
    doc = app.test_client().get("/api/openapi.json").get_json()
    assert doc["paths"]["/api/v1/stats"]["get"]["parameters"][0]["schema"]["maximum"] == 45


@pytest.mark.skipif(not (REPO / "docs").is_dir(), reason="repository root not mounted")
def test_exported_file_is_up_to_date():
    exported = json.loads((REPO / "docs" / "api" / "openapi.json").read_text())
    assert exported == SPEC, "run: cd webapp && python -m app.openapi > ../docs/api/openapi.json"


@pytest.mark.skipif(not (REPO / "README.md").is_file(), reason="repository root not mounted")
def test_readme_lists_every_endpoint():
    readme = (REPO / "README.md").read_text()
    for path, method in documented_operations():
        assert f"`{method.upper()} {path}`" in readme, f"README is missing {method.upper()} {path}"
