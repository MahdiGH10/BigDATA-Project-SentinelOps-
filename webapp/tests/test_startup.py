import logging

from app import create_app
from app.config import Config
from app.routes import health as health_mod


class _Boot(Config):
    STARTUP_CHECK = True
    TESTING = True


def _stub_status(monkeypatch, **states):
    monkeypatch.setattr(health_mod, "dependency_status", lambda: states)


def test_logs_info_when_all_up(monkeypatch, caplog):
    _stub_status(monkeypatch, elasticsearch="up", mongodb="up", redis="up")
    with caplog.at_level(logging.INFO, logger="app.startup"):
        create_app(_Boot)
    rec = [r for r in caplog.records if r.name == "app.startup"]
    assert len(rec) == 1
    assert rec[0].levelno == logging.INFO
    assert "elasticsearch=up mongodb=up redis=up" in rec[0].getMessage()


def test_logs_warning_but_boots_when_a_dependency_is_down(monkeypatch, caplog):
    _stub_status(monkeypatch, elasticsearch="up", mongodb="down", redis="down")
    with caplog.at_level(logging.INFO, logger="app.startup"):
        app = create_app(_Boot)  # must not raise
    rec = [r for r in caplog.records if r.name == "app.startup"]
    assert rec[0].levelno == logging.WARNING
    assert "unreachable: mongodb, redis" in rec[0].getMessage()
    # the app still answers; the page now needs a session, so an anonymous API-style request gets a 401
    assert app.test_client().get("/").status_code == 401


def test_skipped_when_disabled(monkeypatch, caplog):
    def boom():
        raise AssertionError("probe must not run")

    monkeypatch.setattr(health_mod, "dependency_status", boom)

    class Off(Config):
        STARTUP_CHECK = False

    with caplog.at_level(logging.INFO, logger="app.startup"):
        create_app(Off)
    assert not [r for r in caplog.records if r.name == "app.startup"]
