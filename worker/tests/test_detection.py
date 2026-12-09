import unittest
from datetime import UTC, datetime

from detection import Failure, parse_failure, window_start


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
