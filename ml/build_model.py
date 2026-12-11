"""Train the shadow model at image build time and record what the monitoring page needs.

Writes model.joblib (as before) and baseline.json: statistics of the training features (to detect drift), the score distribution on
normal calibration data, and the offline benchmark against the five-failure rule. The numbers are computed here from the in-repo
simulator, never typed in by hand, so the monitoring page can only show what this build really measured.
"""
import json
import statistics
from datetime import UTC, datetime

import joblib

from evaluate_auth_ml import TEST, TRAIN, VALIDATE, WINDOW, evaluate, fit_model, runs

FEATURES = ["total_logins", "failed_logins", "failure_ratio", "distinct_users"]
QUANTILES = (0.01, 0.05, 0.25, 0.5, 0.75, 0.95, 0.99)


def quantile(sorted_values, q):
    return sorted_values[min(len(sorted_values) - 1, int(q * len(sorted_values)))]


def feature_stats(rows):
    out = {}
    for index, name in enumerate(FEATURES):
        values = sorted(float(row[index]) for row in rows)
        out[name] = {"mean": statistics.fmean(values), "std": statistics.pstdev(values),
                     "p50": quantile(values, 0.5), "p95": quantile(values, 0.95), "max": values[-1]}
    return out


def parse_row(result):
    caught, false_rate, delay, _ = result
    found, total = caught.split("/")
    return {"caught": int(found), "incidents": int(total), "false_alerts_per_1000_windows": float(false_rate),
            "median_delay_s": None if delay == "—" else float(delay.removesuffix(" s"))}


def main():
    train, validation, test = list(runs(TRAIN)), list(runs(VALIDATE)), list(runs(TEST, labeled=True))
    model, threshold = fit_model(train, validation)
    joblib.dump((model, threshold), "model.joblib")
    calibration = sorted(float(s) for s in model.score_samples([row[1] for row in validation]))
    scores = model.score_samples([row[1] for row in test])
    rule = [row[2][4] if len(row[2]) >= 5 else None for row in test]
    ml = [row[3] + WINDOW if score < threshold else None for row, score in zip(test, scores, strict=True)]
    normal_test = evaluate(test, rule)[3]
    document = {
        "trained_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "threshold": float(threshold), "window_seconds": WINDOW, "features": FEATURES,
        "training": {"windows": len(train), "feature_stats": feature_stats([row[1] for row in train])},
        "calibration": {"windows": len(validation), "score_quantiles": {str(q): quantile(calibration, q) for q in QUANTILES},
                        "target_false_alert_rate": 0.01},
        "benchmark": {"scenario": "Force brute synthétique sur trafic normal, 20 exécutions indépendantes", "test_windows": len(test),
                      "normal_windows": normal_test, "rule": parse_row(evaluate(test, rule)), "model": parse_row(evaluate(test, ml))},
    }
    with open("baseline.json", "w") as out:
        json.dump(document, out, indent=2)
    print(json.dumps(document["benchmark"], indent=2))


if __name__ == "__main__":
    main()
