import unittest
from datetime import UTC, datetime

from detection import Failure, parse_disallowed_country, parse_failure, window_start


def sample():
    return {
        "@timestamp": "2026-12-03T19:02:05+01:00",
        "event": {"id": "event-1", "category": "authentication", "action": "login", "outcome": "failure"},
        "source": {"ip": "2001:0db8::1"},
    }


class DetectionInputTests(unittest.TestCase):
    def test_normalizes_ipv6_and_time(self):
        self.assertEqual(parse_failure(sample()), Failure("event-1", "2001:db8::1",
                                                         datetime(2026, 12, 3, 18, 2, 5, tzinfo=UTC)))

    def test_ignores_successes_and_unrelated_failures(self):
        for field, value in (("outcome", "success"), ("category", "network"), ("action", "logout")):
            with self.subTest(field=field):
                payload = sample()
                payload["event"][field] = value
                self.assertIsNone(parse_failure(payload))

    def test_ignores_invalid_fields(self):
        for field, value in (("source", {"ip": "missing"}), ("event", []),
                             ("@timestamp", "2026-12-03T18:02:05")):
            with self.subTest(field=field):
                payload = sample()
                payload[field] = value
                self.assertIsNone(parse_failure(payload))

    def test_uses_fixed_window_boundaries(self):
        at = datetime(2026, 12, 3, 18, 4, 59, 999999, tzinfo=UTC)
        self.assertEqual(window_start(at, 300), datetime(2026, 12, 3, 18, 0, tzinfo=UTC))
        at = at.replace(minute=5, second=0, microsecond=0)
        self.assertEqual(window_start(at, 300), at)


    def test_country_rule_requires_geoip_on_a_public_successful_login(self):
        payload = sample()
        payload["event"]["outcome"] = "success"
        payload["source"] = {"ip": "8.8.8.8", "geo": {"country_iso_code": "US"}}
        self.assertEqual(parse_disallowed_country(payload, frozenset({"TN"}))[1], "US")
        self.assertIsNone(parse_disallowed_country(payload, frozenset({"US"})))
        self.assertIsNone(parse_disallowed_country(payload, frozenset()))
        payload["source"]["ip"] = "192.0.2.1"
        self.assertIsNone(parse_disallowed_country(payload, frozenset({"TN"})))
        payload["source"] = {"ip": "8.8.8.8"}
        self.assertIsNone(parse_disallowed_country(payload, frozenset({"TN"})))
        self.assertIsNone(parse_disallowed_country(None, frozenset({"TN"})))
