# SCRUM-60 · Shadow model stress test

Run from the repository root with the trusted scorer image built by Compose.

```sh
docker run --rm -v "$PWD/scripts/validate_shadow_model.py:/srv/validate_shadow_model.py:ro" \
  sentinelops-test-ml-shadow python validate_shadow_model.py model.joblib
```

The script checks eight hand-built feature vectors, uses baseline seeds 301–310
for alternative cutoffs, checks those cutoffs on 43,926 normal windows from
seeds 401–410, and evaluates 20 separate brute-force runs from seeds 501–520.
The comparison uses the deployed artifact, five-minute windows and strict
score comparisons. Times measure simulated event time. Only the synthetic
brute-force scenario has incident labels in this experiment.

| Detector | Caught | False flags per 1,000 normal windows | Median delay |
| --- | --- | --- | --- |
| Five-failure rule | 20/20 | 0 | 48 s |
| Deployed cutoff | 0/20 | 4.31 | — |
| 5th and 10th percentile cutoffs tied | 20/20 | 51.98 | 172.5 s |
| 20th percentile cutoff | 20/20 | 166.37 | 160 s |

Four and five failures against one account scored identically. Four failures
across four accounts triggered a flag, as did 100 successful logins. A busy
shared gateway and a suspected password spray with the same four inputs are
indistinguishable. Keep the current scorer observational. Test failure counts
per username, distinct failed usernames, and activity across consecutive windows
on independently labeled scenarios including benign shared gateways. Compare
against simple rules at the same false-flag budget.
