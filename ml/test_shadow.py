"""Regression checks run with the same dependencies as the deployed scorer."""

import unittest
from datetime import UTC, datetime
from unittest.mock import Mock, patch

import joblib
from bson import BSON

import shadow


def hit(timestamp, outcome, username):
    return {"_source": {"@timestamp": timestamp, "source": {"ip": "192.0.2.54"},
                        "event": {"outcome": outcome}, "user": {"name": username}}}


class ShadowTests(unittest.TestCase):
    def test_feature_windows_and_distinct_users(self):
        events = [
            hit("2026-12-09T10:00:00Z", "failure", "one"),
            hit("2026-12-09T10:04:59Z", "success", "one"),
            hit("2026-12-09T10:05:00Z", "failure", "two"),
        ]
        features = shadow.features_by_window(events)
        self.assertEqual(list(features.values()), [[2, 1, 0.5, 1], [1, 1, 1.0, 1]])

    def test_trained_model_writes_native_bson_values_and_filters_open_window(self):
        model, threshold = joblib.load("model.joblib")
        scores = Mock()
        now = datetime(2026, 12, 9, 10, 7, tzinfo=UTC)
        with patch.object(shadow, "scan", return_value=[hit("2026-12-09T10:04:59Z", "failure", "one")]) as read:
            self.assertEqual(shadow.score_recent(None, scores, model, threshold, now), 1)
        query = read.call_args.kwargs["query"]
        bounds = query["query"]["bool"]["filter"][0]["range"]["@timestamp"]
        self.assertEqual(bounds["lt"], "2026-12-09T10:05:00+00:00")
        update = scores.bulk_write.call_args.args[0][0]._doc
        self.assertIs(type(update["$set"]["flagged"]), bool)
        self.assertTrue(BSON.encode(update))


if __name__ == "__main__":
    unittest.main()
