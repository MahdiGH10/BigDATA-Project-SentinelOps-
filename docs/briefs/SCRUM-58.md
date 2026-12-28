# SCRUM-58 — Authentication detection worker

Approved for implementation. Stack this branch on Kafka PR #24 and link the
first detection slice to SCRUM-37 and SCRUM-39.

- Read normalized events with a dedicated Kafka consumer group. Process failures
  whose category is authentication and whose action is login.
- Detect five distinct event IDs for one source IP in a configurable fixed
  UTC window, five minutes by default. Keep at most five IDs per IP and window.
- Save one simulated incident in MongoDB with the five event IDs and window.
  This slice records the simulation for analysts and has no network side effects.
- Store the Kafka offset after the MongoDB writes succeed. Reprocessing an
  event must count once, including after a worker restart.
- Scope: worker, optional Compose service, unit and integration tests, CI and README.
  ML training and the incident inbox have separate milestones.

## Acceptance

Four unique failures and a duplicate create no incident. A fifth unique
failure creates one incident with exactly five evidence IDs. Replay the Kafka
partition after a worker restart and verify that the incident remains unique.
Successful logins, other event categories and other IPs cannot trip the rule.
