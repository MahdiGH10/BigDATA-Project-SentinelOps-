from datetime import UTC, datetime
from unittest.mock import Mock

import pytest

from app import compliance, create_app
from app.config import Config


class LocalConfig(Config):
    STARTUP_CHECK = False


def test_month_rollover():
    assert compliance.month_bounds("2026-12") == (
        datetime(2026, 12, 1, tzinfo=UTC),
        datetime(2027, 1, 1, tzinfo=UTC),
    )
    assert compliance.month_bounds("2026-11")[1].month == 12


def test_report_reads_both_stores(monkeypatch):
    search = Mock()
    search.search.return_value = {"aggregations": {"security_counts": {
        "buckets": {key: {"doc_count": n} for n, key in enumerate(compliance.EVENT_FILTERS)},
    }}}
    incidents = Mock()
    incidents.aggregate.return_value = [{"_id": "high", "count": 2}]
    monkeypatch.setattr(compliance, "es", lambda: search)
    monkeypatch.setattr(compliance, "mongo", lambda: {"incidents": incidents})

    start, end = compliance.month_bounds("2026-12")
    report = compliance.build_report(start, end)
    assert report["events"]["authentication_failure"] == 1
    assert report["incidents_by_severity"] == {"high": 2}
    assert search.search.call_args.kwargs["query"]["range"]["@timestamp"] == {
        "gte": start.isoformat(), "lt": end.isoformat(),
    }
    assert incidents.aggregate.call_args.args[0][0] == {
        "$match": {"created_at": {"$gte": start, "$lt": end}},
    }


def test_report_rejects_partial_results(monkeypatch):
    search = Mock()
    search.search.return_value = {"timed_out": True}
    monkeypatch.setattr(compliance, "es", lambda: search)
    with pytest.raises(RuntimeError, match="timed out"):
        compliance.build_report(*compliance.month_bounds("2026-12"))


def test_bad_month_is_rejected_before_reading_data():
    runner = create_app(LocalConfig).test_cli_runner()
    result = runner.invoke(args=["compliance-report", "2026-13"])
    assert result.exit_code == 2
    assert "YYYY-MM" in result.output
