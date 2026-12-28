import json
from datetime import UTC, datetime

import pytest

from app import create_app
from app.config import Config
from app.services.search import SEARCH_FIELDS, build_request, iso, parse_params

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def app_ctx():
    app = create_app(type("Cfg", (Config,), {"TESTING": True}))
    with app.app_context():
        yield


def build(page=1, **args):
    return build_request(parse_params(args, now=NOW), size=50, offset=(page - 1) * 50)


def test_no_filters_means_only_the_time_range_and_no_scoring_clause():
    req = build()
    assert req["index"] == "security-logs-*" and req["size"] == 50 and req["from_"] == 0
    assert req["track_total_hits"] is True
    assert req["query"] == {"bool": {"filter": [
        {"range": {"@timestamp": {"gte": "2026-11-01T12:00:00.000Z", "lte": "2026-12-01T12:00:00.000Z"}}}]}}
    assert req["sort"] == [{"@timestamp": {"order": "desc"}}, {"event.id": {"order": "asc"}}]


def test_full_filter_set_exact_dsl():
    req = build(q="failed password", level="error,critical", service="ssh,vpn", ip="203.0.113.7", user="alice",
                outcome="failure", file_id="a" * 32, sort="service",
                **{"from": "2026-11-20", "to": "2026-11-21"})
    assert req["query"]["bool"]["filter"] == [
        {"range": {"@timestamp": {"gte": "2026-11-20T00:00:00.000Z", "lte": "2026-11-21T23:59:59.999Z"}}},
        {"terms": {"log.level": ["ERROR", "CRITICAL"]}},
        {"terms": {"service.name": ["ssh", "vpn"]}},
        {"term": {"source.ip": "203.0.113.7"}},
        {"term": {"user.name": "alice"}},
        {"term": {"event.outcome": "failure"}},
        {"term": {"file.id": "a" * 32}},
    ]
    assert req["sort"] == [{"service.name": {"order": "asc"}}, {"event.id": {"order": "asc"}}]


def test_plain_search_ranks_exact_results_above_message_alternatives():
    request = build(q="failed logi")
    clause = request["query"]["bool"]["must"][0]["bool"]
    assert clause["minimum_should_match"] == 1
    exact, fallback = (entry["constant_score"] for entry in clause["should"])
    assert exact["boost"] == 2
    assert exact["filter"]["simple_query_string"]["fields"] == SEARCH_FIELDS
    first, last = fallback["filter"]["bool"]["filter"]
    assert all(term["bool"]["minimum_should_match"] == 1 for term in (first, last))
    assert len(first["bool"]["should"]) == 2
    assert last["bool"]["should"][-1] == {"match_bool_prefix": {"message": "logi"}}
    assert request["sort"] == [
        {"_score": {"order": "desc"}}, {"@timestamp": {"order": "desc"}}, {"event.id": {"order": "asc"}},
    ]


@pytest.mark.parametrize("text", ["login~1", '"login failed"', "AUTH-01", "id"])
def test_explicit_syntax_and_short_words_keep_standard_query(text):
    assert build(q=text)["query"]["bool"]["must"][0]["simple_query_string"]["query"] == text


def test_paging_offsets():
    assert build(page=1)["from_"] == 0
    assert build(page=3)["from_"] == 100
    assert build(page=200)["from_"] == 9950  # last page stays inside the 10,000-result window


@pytest.mark.parametrize("sort,field,order", [("timestamp", "@timestamp", "asc"), ("-timestamp", "@timestamp", "desc"),
                                              ("level", "log.level", "asc"), ("-level", "log.level", "desc"),
                                              ("service", "service.name", "asc"), ("-service", "service.name", "desc")])
def test_sort_mapping_always_has_a_tie_breaker(sort, field, order):
    assert build(sort=sort)["sort"] == [{field: {"order": order}}, {"event.id": {"order": "asc"}}]


def test_user_text_can_never_become_a_raw_query_or_a_foreign_field():
    nasty = '*:* OR _exists_:password" } }, "script": {"source": "x"} //'
    req = build(q=nasty, user=nasty[:60], service="ssh")
    dumped = json.dumps(req)
    assert "query_string" not in dumped.replace("simple_query_string", "")
    assert req["query"]["bool"]["must"][0]["simple_query_string"]["query"] == nasty  # a plain string value, nothing more
    fields = {next(iter(f["term"])) if "term" in f else next(iter(f.get("terms", f.get("range"))))
              for f in req["query"]["bool"]["filter"]}
    assert fields <= {"@timestamp", "log.level", "service.name", "source.ip", "user.name", "event.outcome", "file.id"}


def test_iso_has_millisecond_utc_format():
    assert iso(datetime(2026, 11, 21, 10, 0, 5, 123456, tzinfo=UTC)) == "2026-11-21T10:00:05.123Z"
