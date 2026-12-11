"""ML monitoring (Module I): every statistic is checked against numbers worked out by hand."""
import json
from datetime import UTC, datetime, timedelta

import pytest

from app.services import ml_monitor as ml

T0 = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)          # a window boundary
NOW = T0 + timedelta(minutes=7)
STATS = {"total_logins": {"mean": 1.0, "std": 0.5, "p50": 1.0, "p95": 2.0, "max": 5.0},
         "failed_logins": {"mean": 0.1, "std": 0.3, "p50": 0.0, "p95": 1.0, "max": 2.0},
         "failure_ratio": {"mean": 0.1, "std": 0.3, "p50": 0.0, "p95": 1.0, "max": 1.0},
         "distinct_users": {"mean": 1.0, "std": 0.2, "p50": 1.0, "p95": 1.0, "max": 4.0}}
MODEL = {"model_version": "isolation-forest-auth-v1", "threshold": -0.75, "trained_at": "2026-12-01T10:00:00+00:00", "loaded_at": T0,
         "features": list(ml.FEATURES), "window_seconds": 300,
         "training": {"windows": 1000, "feature_stats": STATS},
         "calibration": {"windows": 100, "score_quantiles": {"0.01": -0.75, "0.25": -0.5, "0.5": -0.45, "0.75": -0.4, "0.95": -0.4, "0.99": -0.4}},
         "benchmark": {"scenario": "synthetic", "test_windows": 100, "normal_windows": 90,
                       "rule": {"caught": 20, "incidents": 20, "false_alerts_per_1000_windows": 0.0, "median_delay_s": 48.0},
                       "model": {"caught": 18, "incidents": 20, "false_alerts_per_1000_windows": 4.0, "median_delay_s": 60.0}}}


def score(ip="198.51.100.1", minutes=0, value=-0.45, flagged=False, features=(1, 0, 0.0, 1), threshold=-0.75):
    start = T0 + timedelta(minutes=minutes)
    return {"_id": f"m:{ip}:{minutes}", "source_ip": ip, "window_start": start, "window_end": start + timedelta(minutes=5), "score": value,
            "flagged": flagged, "features": list(features), "threshold": threshold}


def incident(ip="198.51.100.1", minutes=0, rule=ml.RULE, n=0):
    start = T0 + timedelta(minutes=minutes)
    return {"_id": f"{rule}:300:{int(start.timestamp())}:{ip}:{n}", "rule": rule, "source_ip": ip, "window_start": start,
            "window_end": start + timedelta(minutes=5)}


def beat(age=10, **cycle):
    return {"heartbeat_at": NOW - timedelta(seconds=age), "details": {"last_cycle": {"windows_scored": 1, "events_in_lookback": 5, "duration_ms": 40, "error": None, **cycle}}}


def many(n, **kw):
    return [score(ip=f"198.51.100.{i % 250}", minutes=5 * (i // 250), **kw) for i in range(n)]


class TestStatistics:
    def test_percentile_interpolates(self):
        assert ml.percentile([1, 2, 3, 4], 0.5) == 2.5
        assert ml.percentile([10], 0.9) == 10 and ml.percentile([], 0.5) is None
        assert ml.percentile([4, 1, 3, 2], 0.0) == 1 and ml.percentile([4, 1, 3, 2], 1.0) == 4

    def test_windows_overlap_only_when_they_share_time(self):
        a = (T0, T0 + timedelta(minutes=5))
        assert ml.overlaps(a, (T0 + timedelta(minutes=4), T0 + timedelta(minutes=9)))
        assert not ml.overlaps(a, (T0 + timedelta(minutes=5), T0 + timedelta(minutes=10)))  # touching is not overlapping

    def test_features_must_have_exactly_four_numbers(self):
        assert ml.feature_dict([3, 2, 0.5, 1]) == {"total_logins": 3.0, "failed_logins": 2.0, "failure_ratio": 0.5, "distinct_users": 1.0}
        assert ml.feature_dict([1, 2]) == {} and ml.feature_dict(None) == {} and ml.feature_dict("abcd") == {}


class TestAgreement:
    def scenario(self):
        scores = [score("10.0.0.1", 0, flagged=True), score("10.0.0.2", 0, flagged=True), score("10.0.0.3", 0), score("10.0.0.4", 0, flagged=False)]
        incidents = [incident("10.0.0.1", 0), incident("10.0.0.3", 0)]
        return scores, incidents

    def test_confusion_matrix_by_hand(self):
        # .1 flagged + rule = tp; .2 flagged only = fp; .3 rule only = fn; .4 neither = tn
        out = ml.agreement(*self.scenario())
        assert (out["tp"], out["fp"], out["fn"], out["tn"]) == (1, 1, 1, 1)
        assert out["precision"] == 0.5 and out["recall"] == 0.5 and out["unscored_rule_incidents"] == 0

    def test_a_rule_incident_with_no_scored_window_is_counted_apart_not_as_a_miss(self):
        scores, incidents = self.scenario()
        incidents.append(incident("10.9.9.9", 0))
        out = ml.agreement(scores, incidents)
        assert out["fn"] == 1 and out["unscored_rule_incidents"] == 1

    def test_only_the_failed_login_rule_is_a_reference(self):
        scores, _ = self.scenario()
        out = ml.agreement(scores, [incident("10.0.0.1", 0, rule="login-from-disallowed-country")])
        assert out["tp"] == 0 and out["fn"] == 0 and out["unscored_rule_incidents"] == 0

    def test_windows_on_different_ips_or_times_do_not_match(self):
        out = ml.agreement([score("10.0.0.1", 5, flagged=True)], [incident("10.0.0.1", 0), incident("10.0.0.2", 5)])
        assert (out["tp"], out["fp"], out["fn"]) == (0, 1, 0) and out["unscored_rule_incidents"] == 2

    def test_no_data_gives_none_not_zero_division(self):
        out = ml.agreement([], [])
        assert out["precision"] is None and out["recall"] is None and out["tp"] == 0

    def test_a_different_detection_window_size_still_matches_by_overlap(self):
        wide = incident("10.0.0.1", 0)
        wide["window_end"] = wide["window_start"] + timedelta(minutes=15)
        assert ml.agreement([score("10.0.0.1", 10, flagged=True)], [wide])["tp"] == 1

    def test_naive_driver_datetimes_are_understood(self):
        s, i = score("10.0.0.1", 0, flagged=True), incident("10.0.0.1", 0)
        for doc in (s, i):
            doc["window_start"], doc["window_end"] = doc["window_start"].replace(tzinfo=None), doc["window_end"].replace(tzinfo=None)
        assert ml.agreement([s], [i])["tp"] == 1


class TestCauses:
    def test_each_pattern_has_its_own_lead(self):
        assert "force brute" in " ".join(ml.causes({"total_logins": 6, "failed_logins": 6, "failure_ratio": 1.0, "distinct_users": 1}, STATS))
        assert any("5 comptes distincts" in c for c in ml.causes({"total_logins": 9, "failed_logins": 5, "failure_ratio": 0.55, "distinct_users": 5}, STATS))
        assert any("Un seul compte" in c for c in ml.causes({"total_logins": 9, "failed_logins": 6, "failure_ratio": 0.66, "distinct_users": 1}, STATS))
        assert any("Volume inhabituel" in c for c in ml.causes({"total_logins": 30, "failed_logins": 0, "failure_ratio": 0.0, "distinct_users": 1}, STATS))

    def test_an_unremarkable_window_gets_the_honest_fallback(self):
        (only,) = ml.causes({"total_logins": 2, "failed_logins": 1, "failure_ratio": 0.5, "distinct_users": 2}, STATS)
        assert "sans motif d'attaque" in only

    def test_missing_features_give_no_leads_and_a_missing_baseline_still_works(self):
        assert ml.causes({}, STATS) == []
        assert ml.causes({"total_logins": 40, "failed_logins": 0, "failure_ratio": 0.0, "distinct_users": 1}, None)


class TestDrift:
    def test_shift_is_measured_in_training_standard_deviations(self):
        scores = many(40, features=(2, 0, 0.0, 1))          # total_logins mean 2.0 vs trained 1.0 / 0.5 => shift 2.0
        row = {r["feature"]: r for r in ml.drift(scores, MODEL)}
        assert row["total_logins"]["shift"] == 2.0 and row["total_logins"]["status"] == "fail"
        assert row["distinct_users"]["shift"] == 0.0 and row["distinct_users"]["status"] == "ok"
        assert row["failed_logins"]["shift"] == pytest.approx(0.33, abs=0.01)  # |0 - 0.1| / 0.3

    @pytest.mark.parametrize(("current", "expected"), [(1.2, "ok"), (1.24, "ok"), (1.25, "warn"), (1.49, "warn"), (1.5, "fail"), (0.4, "fail")])
    def test_status_boundaries_half_and_one_deviation(self, current, expected):
        scores = many(40, features=(current, 0.1, 0.1, 1))
        assert {r["feature"]: r for r in ml.drift(scores, MODEL)}["total_logins"]["status"] == expected

    def test_too_few_windows_or_no_baseline_is_not_evaluable(self):
        assert {r["status"] for r in ml.drift(many(5), MODEL)} == {"off"}
        assert {r["status"] for r in ml.drift(many(50), None)} == {"off"}

    def test_a_constant_baseline_does_not_divide_by_zero(self):
        flat = {**MODEL, "training": {"feature_stats": {**STATS, "total_logins": {"mean": 1.0, "std": 0.0}}}}
        assert ml.drift(many(40, features=(2, 0, 0.0, 1)), flat)[0]["status"] == "fail"

    def test_score_shift_uses_the_distance_to_the_threshold_when_the_quartiles_collapse(self):
        flat = {**MODEL, "calibration": {"score_quantiles": {"0.01": -0.75, "0.25": -0.4, "0.5": -0.4, "0.75": -0.4}}}
        same = ml.score_shift(many(40, value=-0.4), flat)
        wobble = ml.score_shift(many(40, value=-0.45), flat)      # moved 0.05 of a 0.35 scale = 0.14
        moved = ml.score_shift(many(40, value=-0.8), flat)        # moved 0.4 of a 0.35 scale = 1.14
        assert (same["status"], wobble["status"], moved["status"]) == ("ok", "ok", "warn")
        assert wobble["shift"] == pytest.approx(0.14, abs=0.01) and moved["shift"] == pytest.approx(1.14, abs=0.01)

    def test_score_shift_needs_enough_data(self):
        assert ml.score_shift(many(3), MODEL)["status"] == "off" and ml.score_shift(many(40), None)["status"] == "off"


class TestCharts:
    def test_bucket_size_grows_with_the_period(self):
        assert [ml.bucket_seconds(h) for h in (1, 6, 7, 24, 25, 72, 73, 168)] == [300, 300, 900, 900, 3600, 3600, 7200, 7200]

    def test_timeline_counts_windows_flags_incidents_and_the_lowest_score_per_bucket(self):
        scores = [score("a", 0, -0.5), score("b", 0, -0.9, flagged=True), score("c", 5, -0.4)]
        rows = {r["start"]: r for r in ml.timeline(scores, [incident("b", 0), incident("x", 5, rule="other")], NOW, 1)}
        first, second = rows["2026-12-09T12:00:00Z"], rows["2026-12-09T12:05:00Z"]
        assert (first["windows"], first["flagged"], first["rule_incidents"], first["min_score"]) == (2, 1, 1, -0.9)
        assert (second["windows"], second["flagged"], second["rule_incidents"], second["min_score"]) == (1, 0, 0, -0.4)

    def test_the_timeline_always_covers_the_whole_period_with_empty_buckets(self):
        rows = ml.timeline([], [], NOW, 2)
        assert len(rows) == 2 * 12 + 1 and all(r["windows"] == 0 and r["min_score"] is None for r in rows)

    def test_data_outside_the_period_is_ignored(self):
        assert sum(r["windows"] for r in ml.timeline([score("a", -600)], [], NOW, 1)) == 0

    def test_histogram_counts_every_score_and_includes_the_threshold_in_range(self):
        hist = ml.histogram([score(value=v) for v in (-0.9, -0.5, -0.5, -0.4)], -0.95, bins=5)
        assert sum(b["count"] for b in hist["bins"]) == 4 and hist["bins"][0]["lo"] == -0.95 and hist["threshold"] == -0.95
        # width = (-0.4 - -0.95) / 5 = 0.11: -0.9 -> bin 0; -0.5 -> 4.09 -> bin 4 (twice); -0.4 -> exactly 5.0, clamped into bin 4
        assert [b["count"] for b in hist["bins"]] == [1, 0, 0, 0, 3]

    def test_histogram_of_identical_scores_and_of_nothing(self):
        assert sum(b["count"] for b in ml.histogram([score(value=-0.4)] * 7, None)["bins"]) == 7
        assert ml.histogram([], -0.7)["bins"] == []

    def test_top_windows_are_the_lowest_scores_first_with_links_and_leads(self):
        scores = [score("a", 0, -0.5), score("b", 0, -0.95, True, (6, 6, 1.0, 1)), score("c", 0, -0.7, True)]
        top = ml.top_windows(scores, ml.match_incidents(scores, [incident("b", 0)]), MODEL, limit=2)
        assert [t["ip"] for t in top] == ["b", "c"]
        assert top[0]["rule_incident"] and top[1]["rule_incident"] is None and top[0]["causes"]
        assert top[0]["search"] == "/search?ip=b&from=2026-12-09T12%3A00%3A00Z&to=2026-12-09T12%3A05%3A00Z"


class TestVerdict:
    def full(self, **over):
        args = {"scores": many(60), "model": MODEL, "beat": beat(), "incidents": []}
        args.update(over)
        return ml.analyze(args["scores"], args["incidents"], args["model"], args["beat"], NOW, 24)

    def status(self, result):
        return {c["id"]: c["status"] for c in result["checks"]}

    def test_a_healthy_model_is_reported_healthy(self):
        result = self.full(scores=many(60, features=(1, 0, 0.1, 1), value=-0.45))
        assert result["verdict"]["status"] == "healthy", [c for c in result["checks"] if c["status"] in ("warn", "fail")]

    def test_no_model_or_no_scorer_means_down_with_the_way_to_start_it(self):
        for result in (self.full(model=None), self.full(beat=None), self.full(beat=beat(age=1000))):
            assert result["verdict"]["status"] == "down" and "ml-shadow" in result["verdict"]["text"]

    def test_the_offline_benchmark_that_misses_most_incidents_blocks_trust(self):
        weak = json.loads(json.dumps(MODEL, default=str))
        weak["benchmark"]["model"]["caught"] = 0
        result = self.full(model=weak)
        assert self.status(result)["benchmark"] == "fail"
        assert result["verdict"]["status"] == "not_ready" and "benchmark" in result["verdict"]["blocking"]
        assert "0/20" in next(c["detail"] for c in result["checks"] if c["id"] == "benchmark")

    @pytest.mark.parametrize(("caught", "expected"), [(20, "ok"), (16, "ok"), (15, "warn"), (10, "warn"), (9, "fail"), (0, "fail")])
    def test_benchmark_boundaries(self, caught, expected):
        model = json.loads(json.dumps(MODEL, default=str))
        model["benchmark"]["model"]["caught"] = caught
        assert self.status(self.full(model=model))["benchmark"] == expected

    def test_missing_most_of_what_the_rule_catches_in_production_is_blocking(self):
        scores = [score(f"10.0.0.{i}", 0, flagged=(i == 0)) for i in range(40)]   # 40 windows, the first one flagged
        incidents = [incident(f"10.0.0.{i}", 0) for i in range(4)]                  # rule caught 4; model caught 1 => recall 25%
        result = self.full(scores=scores, incidents=incidents)
        assert self.status(result)["recall"] == "fail" and result["agreement"]["recall"] == 0.25

    def test_recall_needs_at_least_three_rule_incidents_to_mean_anything(self):
        scores = [score(f"10.0.0.{i}", 0) for i in range(40)]
        assert self.status(self.full(scores=scores, incidents=[incident("10.0.0.1", 0), incident("10.0.0.2", 0)]))["recall"] == "off"

    @pytest.mark.parametrize(("flagged_of_100", "expected"), [(0, "ok"), (3, "ok"), (4, "warn"), (10, "warn"), (11, "fail")])
    def test_flag_rate_bands_per_thousand(self, flagged_of_100, expected):  # 30 per mille = 3 of 100; 100 per mille = 10 of 100
        scores = [score(f"10.1.0.{i}", 0, flagged=i < flagged_of_100) for i in range(100)]
        assert self.status(self.full(scores=scores))["flag_rate"] == expected

    def test_too_few_windows_are_not_judged(self):
        status = self.status(self.full(scores=many(5)))
        assert status["flag_rate"] == status["drift"] == status["score_shift"] == "off"

    def test_a_scorer_that_errors_is_a_warning_with_the_reason(self):
        result = self.full(beat=beat(error="ConnectionError"))
        check = next(c for c in result["checks"] if c["id"] == "scorer_errors")
        assert check["status"] == "warn" and "ConnectionError" in check["detail"]

    def test_no_windows_with_no_traffic_is_idle_not_broken(self):
        idle = self.status(self.full(scores=[], beat=beat(events_in_lookback=0)))
        silent = self.status(self.full(scores=[], beat=beat(events_in_lookback=12)))
        assert idle["flow"] == "ok" and silent["flow"] == "warn"

    def test_scores_from_another_threshold_are_noticed(self):
        scores = many(40) + [score("z", 0, threshold=-0.5)]
        assert self.status(self.full(scores=scores))["threshold"] == "warn"

    def test_many_signals_without_a_rule_incident_is_noise(self):
        scores = [score(f"10.2.0.{i}", 0, flagged=True) for i in range(6)] + many(60)
        assert self.status(self.full(scores=scores))["precision"] == "warn"

    def test_the_mode_check_always_says_the_model_creates_no_alert(self):
        assert any("ne crée aucune alerte" in c["detail"] for c in self.full()["checks"] if c["id"] == "mode")

    def test_the_whole_result_is_json_serialisable(self):
        json.dumps(self.full(scores=many(60, flagged=False), incidents=[incident()]))
        json.dumps(self.full(model=None, beat=None, scores=[]))


class TestWindowDetail:
    def data(self):
        scores = [score("a", m, -0.45 - m / 1000, flagged=(m == 10), features=(6, 6, 1.0, 1) if m == 10 else (1, 0, 0.0, 1)) for m in range(0, 40, 5)]
        return scores + [score("other", 10)], [incident("a", 10)]

    def test_the_window_comes_with_its_neighbours_deviations_and_causes(self):
        scores, incidents = self.data()
        out = ml.window_detail("a", T0 + timedelta(minutes=10), scores, incidents, MODEL)
        assert out["flagged"] and out["rule_incident"] == incidents[0]["_id"] and out["threshold"] == -0.75
        assert [c["window_start"] for c in out["context"]] == [f"2026-12-09T12:{m:02d}:00Z" for m in (0, 5, 10, 15, 20, 25)]
        assert [c["current"] for c in out["context"]].count(True) == 1
        assert out["deviations"]["total_logins"] == {"value": 6.0, "baseline_mean": 1.0, "z": 10.0}   # (6 - 1) / 0.5
        assert out["causes"] and out["search"].startswith("/search?ip=a&from=")

    def test_an_unknown_window_is_a_bad_request(self):
        scores, incidents = self.data()
        with pytest.raises(ml.BadRequest):
            ml.window_detail("a", T0 + timedelta(minutes=7), scores, incidents, MODEL)
        with pytest.raises(ml.BadRequest):
            ml.window_detail("nobody", T0, scores, incidents, MODEL)


class TestInput:
    @pytest.mark.parametrize(("raw", "hours"), [(None, 24), ("", 24), ("1", 1), ("168", 168)])
    def test_valid_hours(self, raw, hours):
        assert ml.parse_hours(raw) == hours

    @pytest.mark.parametrize("raw", ["0", "169", "-5", "abc", "1.5"])
    def test_invalid_hours(self, raw):
        with pytest.raises(ml.BadRequest):
            ml.parse_hours(raw)

    def test_the_capability_list_is_honest(self):
        data = ml.coverage()
        assert data["total"] == len(data["items"]) == sum(data["counts"].values())
        by = {i["requirement"]: i["status"] for i in data["items"]}
        assert by["Alerte déclenchée par une anomalie, seuil de score configurable"] == "missing"
        assert by["Visualisation des anomalies, score et frise chronologique"] == "done"


@pytest.mark.mongo
class TestReadingMongo:
    def seed(self, db):
        db["ml_shadow_scores"].insert_many([{**score("a", m), "expires_at": NOW + timedelta(days=7)} for m in (-600, 0, 5)])
        db["incidents"].insert_many([incident("a", 0), incident("a", -600), {**incident("a", 0, rule="other"), "_id": "other:1"}])
        db["ml_model"].insert_many([{**MODEL, "_id": "old", "loaded_at": T0 - timedelta(days=3), "model_version": "old"}, {**MODEL, "_id": "new"}])
        db["service_status"].insert_one({"_id": "ml-shadow", **beat()})

    def test_only_the_period_is_read_with_the_latest_model_and_the_heartbeat(self, mongo_db):
        self.seed(mongo_db)
        scores, incidents, model, heartbeat = ml.read(T0 - timedelta(minutes=30))
        assert [d["window_start"].replace(tzinfo=UTC) for d in scores] == [T0, T0 + timedelta(minutes=5)]
        assert all("expires_at" not in d for d in scores)
        assert [i["rule"] for i in incidents] == [ml.RULE] and model["model_version"] == "isolation-forest-auth-v1" and heartbeat["_id"] == "ml-shadow"

    def test_overview_end_to_end_on_stored_documents(self, mongo_db):
        self.seed(mongo_db)
        out = ml.overview(1, NOW)
        assert out["kpis"]["windows"] == 2 and out["model"]["threshold"] == -0.75 and out["scorer"]["status"] == "ok"
        assert out["agreement"]["tn"] == 1 and out["agreement"]["fn"] == 1   # a's first window matches the rule incident but was not flagged
        json.dumps(out)

    def test_overview_with_an_empty_database_is_down_not_an_error(self, mongo_db):
        out = ml.overview(24, NOW)
        assert out["verdict"]["status"] == "down" and out["model"] is None and out["kpis"]["windows"] == 0

    def test_detail_reads_the_neighbourhood_of_the_window(self, mongo_db):
        self.seed(mongo_db)
        out = ml.detail("a", T0, NOW)
        assert out["ip"] == "a" and len(out["context"]) == 2
