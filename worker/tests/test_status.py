"""Heartbeat details that need no database: the consumer-lag arithmetic."""
import unittest
from types import SimpleNamespace

from status import consumer_lag


class FakeConsumer:
    def __init__(self, assignment, committed, watermarks, fail=False):
        self._assignment, self._committed, self._watermarks, self.fail = assignment, committed, watermarks, fail

    def assignment(self):
        return self._assignment

    def committed(self, assignment, timeout):
        if self.fail:
            raise RuntimeError("broker down")
        return [SimpleNamespace(partition=p, offset=o) for p, o in zip(assignment, self._committed, strict=True)]

    def get_watermark_offsets(self, partition, timeout, cached):
        return self._watermarks[partition.partition]


class LagTests(unittest.TestCase):
    def test_lag_is_the_uncommitted_distance_summed_over_partitions(self):
        consumer = FakeConsumer([0, 1], [90, 40], {0: (0, 100), 1: (0, 100)})
        self.assertEqual(consumer_lag(consumer), 10 + 60)

    def test_no_commit_yet_counts_everything_since_the_start(self):
        self.assertEqual(consumer_lag(FakeConsumer([0], [-1001], {0: (5, 25)})), 20)

    def test_a_caught_up_consumer_has_no_lag(self):
        self.assertEqual(consumer_lag(FakeConsumer([0], [100], {0: (0, 100)})), 0)

    def test_lag_is_never_negative(self):
        self.assertEqual(consumer_lag(FakeConsumer([0], [150], {0: (0, 100)})), 0)

    def test_unknown_when_nothing_is_assigned_or_the_broker_fails(self):
        self.assertIsNone(consumer_lag(FakeConsumer([], [], {})))
        self.assertIsNone(consumer_lag(FakeConsumer([0], [1], {0: (0, 2)}, fail=True)))


if __name__ == "__main__":
    unittest.main()
