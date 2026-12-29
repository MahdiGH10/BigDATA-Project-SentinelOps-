"""Compare detectors on independent synthetic authentication runs."""
from collections import defaultdict
from datetime import UTC, datetime
from statistics import median

from sklearn.ensemble import IsolationForest

from simulator.output import build

WINDOW = 300
END = datetime(2026, 12, 1, 12, tzinfo=UTC)
TRAIN = range(1, 13)
VALIDATE = range(101, 107)
TEST = range(201, 221)


def runs(seeds, labeled=False):
    for seed in seeds:
        events, incidents = build(["baseline", "brute_force"] if labeled else ["baseline"], 10000, 1, seed, END)
        grouped = defaultdict(list)
        for event in events:
            if event["category"] != "authentication" or event["action"] != "login":
                continue
            timestamp = int(event["ts"].timestamp())
            grouped[event["src_ip"], timestamp - timestamp % WINDOW].append(event)
        for (ip, start), logins in sorted(grouped.items()):
            failures = sorted(int(e["ts"].timestamp()) for e in logins if e["outcome"] == "failure")
            features = [len(logins), len(failures), len(failures) / len(logins), len({e["user"] for e in logins})]
            incident = next((i for i in incidents if i["ip"] == ip and i["from"].timestamp() < start + WINDOW
                             and i["to"].timestamp() >= start), None)
            yield seed, features, failures, start, int(incident["from"].timestamp()) if incident else None


def evaluate(rows, alerts):
    by_incident = {}
    normal = false_alerts = 0
    for (seed, _, _, _, onset), alert in zip(rows, alerts, strict=True):
        if onset is None:
            normal += 1
            false_alerts += alert is not None
            continue
        previous = by_incident.setdefault(seed, None)
        if alert is not None and alert >= onset:
            delay = alert - onset
            by_incident[seed] = delay if previous is None else min(previous, delay)
    delays = [d for d in by_incident.values() if d is not None]
    return (f"{len(delays)}/{len(by_incident)}", f"{1000 * false_alerts / normal:.2f}",
            f"{median(delays):.1f} s" if delays else "—", normal)


def fit_model(train, validation):
    model = IsolationForest(n_estimators=150, random_state=60)
    model.fit([row[1] for row in train])
    normal_scores = sorted(model.score_samples([row[1] for row in validation]))
    # Strict comparison handles tied scores without exceeding the calibration budget.
    threshold = normal_scores[len(normal_scores) // 100]
    return model, threshold


def main():
    train = list(runs(TRAIN))
    validation = list(runs(VALIDATE))
    test = list(runs(TEST, labeled=True))
    model, threshold = fit_model(train, validation)
    scores = model.score_samples([row[1] for row in test])
    rule = [row[2][4] if len(row[2]) >= 5 else None for row in test]
    ml = [row[3] + WINDOW if score < threshold else None for row, score in zip(test, scores, strict=True)]
    print(f"Training windows: {len(train)}; calibration: {len(validation)}; test: {len(test)}")
    print(f"Threshold: {threshold:.8f}; held-out normal windows: {evaluate(test, rule)[3]}")
    print("| Detector | Incidents caught | False alerts / 1,000 normal windows | Median time to detect |")
    print("|---|---:|---:|---:|")
    for name, alerts in (("Five failures", rule), ("Isolation Forest", ml)):
        caught, false_rate, delay, _ = evaluate(test, alerts)
        print(f"| {name} | {caught} | {false_rate} | {delay} |")


if __name__ == "__main__":
    main()
