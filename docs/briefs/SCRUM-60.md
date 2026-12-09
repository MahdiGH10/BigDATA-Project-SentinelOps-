# SCRUM-60 · Offline authentication anomaly evaluation

Run with Python 3.12 from the repository root:

```sh
python -m pip install -r scripts/requirements-ml.txt
python scripts/evaluate_auth_ml.py
```

The experiment uses one day of synthetic events per run, with 10,000 background
events per seed. It groups authentication logins by IP and fixed five-minute UTC
window. Each input vector contains login count, failure count, failure fraction
and distinct username count. No identifiers, reason strings or scenario labels
enter the model. The simulator manifest labels overlap with a seeded incident
for the same IP and is used only during evaluation.

Twelve baseline runs train the model, six separate baseline runs choose the
lower one percent score cutoff and twenty held-out runs each inject one
existing synthetic brute-force scenario. The five-failure rule can fire as soon
as its fifth failure arrives. The offline model scores only at window close,
so its detection time includes time spent waiting for that window to end.
Delays are simulated event time, excluding transport and processing.
Normal windows are observed IP windows with at least one login and no incident
label. The benchmark covers one simulator scenario and provides no estimate
of real-world alert rates or generalization to other incident types.
