from datetime import UTC, datetime, timedelta

import pytest

from app.services.search import MAX_PAGE, SearchError, parse_params

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


def parse(**args):
    return parse_params(args, now=NOW)


def test_defaults():
    p = parse()
    assert (p.q, p.levels, p.services, p.ip, p.user, p.outcome, p.file_id) == (None, (), (), None, None, None, None)
    assert (p.sort, p.page) == ("-timestamp", 1)
    assert p.end == NOW and p.start == NOW - timedelta(days=30) and p.window_defaulted is True


def test_full_parameter_set_is_normalised():
    p = parse(q=" failed login ", level="warning,ERROR,error", service="ssh, auth-service", ip="::FFFF:10.0.0.1",
              user="alice", outcome="FAILURE", file_id="a" * 32, sort="-level", page="3",
              **{"from": "2026-11-20", "to": "2026-11-21"})
    assert p.q == "failed login" and p.levels == ("WARN", "ERROR") and p.services == ("ssh", "auth-service")
    assert p.ip == "::ffff:10.0.0.1" and p.outcome == "failure" and p.sort == "-level" and p.page == 3
    assert p.start == datetime(2026, 11, 20, tzinfo=UTC)
    assert p.end == datetime(2026, 11, 21, 23, 59, 59, 999999, tzinfo=UTC)  # date-only 'to' = end of that day
    assert p.window_defaulted is False


@pytest.mark.parametrize("value", ["FOO", "info,loud", "warn;error"])
def test_bad_level_is_rejected_naming_the_parameter(value):
    with pytest.raises(SearchError, match="'level'"):
        parse(level=value)


def test_too_many_levels_or_services():
    with pytest.raises(SearchError, match="at most 5"):
        parse(level="INFO,INFO,INFO,INFO,INFO,INFO")
    with pytest.raises(SearchError, match="at most 10"):
        parse(service=",".join(f"s{i}" for i in range(11)))


@pytest.mark.parametrize("value", ["a b", "ssh/../x", "x" * 65, "ssh*"])
def test_bad_service(value):
    with pytest.raises(SearchError, match="'service'"):
        parse(service=value)


@pytest.mark.parametrize("raw,expected", [
    ("2026-11-21T10:00:00Z", datetime(2026, 11, 21, 10, 0, tzinfo=UTC)),
    ("2026-11-21T10:00:00+01:00", datetime(2026, 11, 21, 9, 0, tzinfo=UTC)),
    ("2026-11-21T10:00:00", datetime(2026, 11, 21, 10, 0, tzinfo=UTC)),
])
def test_datetime_forms(raw, expected):
    assert parse(**{"from": raw, "to": "2026-11-30"}).start == expected


@pytest.mark.parametrize("name", ["from", "to"])
def test_garbage_dates_are_rejected(name):
    with pytest.raises(SearchError, match=f"'{name}'"):
        parse(**{name: "yesterday"})


def test_from_after_to_is_rejected():
    with pytest.raises(SearchError, match="must not be after"):
        parse(**{"from": "2026-11-21", "to": "2026-11-20"})


def test_window_limit_is_enforced_but_the_limit_itself_is_allowed():
    with pytest.raises(SearchError, match="90 days"):
        parse(**{"from": "2026-08-01", "to": "2026-12-01"})
    ok = parse_params({"from": "2026-09-01T00:00:00Z", "to": "2026-11-30T00:00:00Z"}, now=NOW)  # exactly 90 days
    assert ok.end - ok.start == timedelta(days=90)


def test_only_to_defaults_the_start():
    p = parse(to="2026-11-10T00:00:00Z")
    assert p.start == datetime(2026, 11, 10, tzinfo=UTC) - timedelta(days=30) and p.window_defaulted is True


@pytest.mark.parametrize("name,value", [("ip", "999.1.1.1"), ("ip", "not-an-ip"), ("user", "u" * 65),
                                        ("outcome", "maybe"), ("file_id", "xyz"), ("file_id", "A" * 32)])
def test_bad_exact_filters(name, value):
    with pytest.raises(SearchError, match=f"'{name}'"):
        parse(**{name: value})


@pytest.mark.parametrize("value", ["0", "-1", str(MAX_PAGE + 1), "abc", "1.5"])
def test_bad_page(value):
    with pytest.raises(SearchError, match="'page'"):
        parse(page=value)


def test_last_allowed_page_and_page_ignored_for_export():
    assert parse(page=str(MAX_PAGE)).page == MAX_PAGE == 200
    assert parse_params({"page": "99999"}, now=NOW, with_page=False).page == 1


@pytest.mark.parametrize("value", ["date", "-@timestamp", "--timestamp", "message", "timestamp,level"])
def test_bad_sort(value):
    with pytest.raises(SearchError, match="'sort'"):
        parse(sort=value)


@pytest.mark.parametrize("value", ["timestamp", "-timestamp", "level", "-level", "service", "-service"])
def test_good_sort(value):
    assert parse(sort=value).sort == value


def test_q_limits_and_blank():
    assert parse(q="   ").q is None
    assert parse(q="x" * 200).q == "x" * 200
    with pytest.raises(SearchError, match="'q'"):
        parse(q="x" * 201)


def test_unknown_parameters_are_ignored():
    p = parse(foo="bar", _source="*", index="other", query_string="x")
    assert p.q is None
