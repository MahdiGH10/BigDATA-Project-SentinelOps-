"""Probe the deployed model with synthetic windows and independent normal traffic."""

import argparse
from pathlib import Path

import joblib
import numpy as np

from evaluate_auth_ml import WINDOW, evaluate, runs

# Each case is one IP in one closed window. These are feature probes, not
# estimates of attack prevalence. The final two cases have identical inputs.
CASES = {
    "one failure": [1, 1, 1, 1],
    "four failures, one user": [4, 4, 1, 1],
    "four failures, four users": [4, 4, 1, 4],
    "five failures, one user": [5, 5, 1, 1],
    "eight failures then success": [9, 8, 8 / 9, 1],
    "many successful logins": [100, 0, 0, 100],
    "shared gateway, mixed traffic": [100, 5, 0.05, 100],
    "suspected password spray": [100, 5, 0.05, 100],
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("artifact", type=Path, help="Local model.joblib from the trusted image build")
    args = parser.parse_args()
    model, threshold = joblib.load(args.artifact)
    calibration = model.score_samples([row[1] for row in runs(range(301, 311))])
    normal = np.array([row[1] for row in runs(range(401, 411))])
    scores = model.score_samples(normal)
    print(f"Normal windows: {len(scores)}. Deployed cutoff: {threshold:.8f}")
    print("Case | score | shadow flag | five-failure rule")
    probes = model.score_samples(list(CASES.values()))
    for (name, features), value in zip(CASES.items(), probes, strict=True):
        print(f"{name} | {value:.8f} | {value < threshold} | {features[1] >= 5}")
    print("Cutoff | normal flags per 1000 | eight failures then success flagged")
    for cutoff in (threshold, *np.quantile(calibration, [0.05, 0.1, 0.2])):
        rate = 1000 * np.mean(scores < cutoff)
        print(f"{cutoff:.8f} | {rate:.2f} | {probes[4] < cutoff}")
    print(f"Normal windows scoring at or below the attack: {1000 * np.mean(scores <= probes[4]):.2f}/1000")
    # Use separate injected runs to test the cutoffs without tuning on attacks.
    attacks = list(runs(range(501, 521), labeled=True))
    attack_scores = model.score_samples([row[1] for row in attacks])
    print("Cutoff | incidents caught | false flags per 1000 | median delay")
    for cutoff in (threshold, *np.unique(np.quantile(calibration, [0.05, 0.1, 0.2]))):
        flags = [row[3] + WINDOW if value < cutoff else None
                 for row, value in zip(attacks, attack_scores, strict=True)]
        caught, false_rate, delay, _ = evaluate(attacks, flags)
        print(f"{cutoff:.8f} | {caught} | {false_rate} | {delay}")
    rule = [row[2][4] if len(row[2]) >= 5 else None for row in attacks]
    print("Five-failure rule:", evaluate(attacks, rule)[:3])
    assert probes[-1] == probes[-2]
    assert np.isfinite(probes).all()


if __name__ == "__main__":
    main()
