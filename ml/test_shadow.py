"""Regression checks run with the same dependencies as the deployed scorer."""

import json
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


class MonitoringTests(unittest.TestCase):
    def test_the_cycle_reports_events_and_the_newest_window_for_the_heartbeat(self):
        stats = {}
        now = datetime(2026, 12, 9, 10, 7, tzinfo=UTC)
        events = [hit("2026-12-09T10:00:10Z", "failure", "a"), hit("2026-12-09T10:04:00Z", "success", "b")]
        model, threshold = joblib.load("model.joblib")
        with patch.object(shadow, "scan", return_value=events):
            shadow.score_recent(None, Mock(), model, threshold, now, stats)
        self.assertEqual(stats["events_in_lookback"], 2)
        self.assertEqual(stats["last_window_start"], datetime(2026, 12, 9, 10, 0, tzinfo=UTC))

    def test_an_empty_lookback_is_reported_as_no_events_not_as_a_failure(self):
        stats = {}
        model, threshold = joblib.load("model.joblib")
        with patch.object(shadow, "scan", return_value=[]):
            self.assertEqual(shadow.score_recent(None, Mock(), model, threshold, datetime(2026, 12, 9, 10, 7, tzinfo=UTC), stats), 0)
        self.assertEqual(stats["events_in_lookback"], 0)
        self.assertIsNone(stats["last_window_start"])

    def test_the_model_description_carries_the_threshold_and_the_baseline(self):
        db = {"ml_model": Mock()}
        baseline = json.load(open("baseline.json"))
        shadow.publish_model(db, -0.75, baseline, datetime(2026, 12, 9, tzinfo=UTC))
        flt, update = db["ml_model"].update_one.call_args.args[:2]
        self.assertEqual(flt, {"_id": shadow.MODEL_VERSION})
        doc = update["$set"]
        self.assertEqual(doc["threshold"], -0.75)
        self.assertEqual(doc["features"], ["total_logins", "failed_logins", "failure_ratio", "distinct_users"])
        self.assertIn("feature_stats", doc["training"])
        self.assertEqual(doc["benchmark"]["rule"]["incidents"], doc["benchmark"]["model"]["incidents"])
        self.assertTrue(BSON.encode(doc))

    def test_the_heartbeat_is_one_upserted_document(self):
        db = {"service_status": Mock()}
        now = datetime(2026, 12, 9, tzinfo=UTC)
        shadow.beat(db, {"x": 1}, now, now)
        flt, update = db["service_status"].update_one.call_args.args[:2]
        self.assertEqual(flt, {"_id": "ml-shadow"})
        self.assertEqual(update["$set"]["details"], {"x": 1})
        self.assertTrue(db["service_status"].update_one.call_args.kwargs["upsert"])

    def test_the_baseline_records_a_measured_benchmark(self):
        baseline = json.load(open("baseline.json"))
        bench = baseline["benchmark"]
        self.assertGreater(bench["rule"]["incidents"], 0)
        self.assertLessEqual(bench["model"]["caught"], bench["model"]["incidents"])
        for name, stats in baseline["training"]["feature_stats"].items():
            self.assertGreaterEqual(stats["std"], 0, name)


if __name__ == "__main__":
    unittest.main()
