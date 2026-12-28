# SCRUM-40 · Alerting you can trust, ML monitoring, and PDF reports

Covers Module G (SCRUM-38 cooldown, SCRUM-40 notifications, SCRUM-41 incident workflow), a monitoring page for the Module I model
(SCRUM-60/62) and the Scenario C compliance report (SCRUM-48, "rapports de conformité mensuels pour l'audit"). Builds on SCRUM-32
(roles) and the shadow scorer.

## What it does
| Part | Behaviour |
|---|---|
| Notifications | A separate `alert-notifier` service turns every incident of the last 24 h into one row per channel (`notifications`, `_id = incident:channel`), so replay reuses the same outbox row. A crash after delivery and before the status write can cause a retry. E-mail (SMTP) and webhook (generic, Slack, Discord, Teams). Failures retry with doubling delays, 5 attempts, then `failed`. Cooldown per (rule, IP, channel): repeats are recorded as `suppressed`. |
| Health indicator | The detector and the notifier write heartbeats (`service_status`). `/alerts` shows each check as ok, warn, fail or unknown, what to do about it, and the Module G capability list (done, partial, missing). A header badge shows the worst state and the open incidents. |
| Incident workflow | Acknowledge, resolve, comment. Each is one atomic update that changes the state and appends who and when; a stale action gets 409. |
| ML monitoring | `/ml` answers whether the model runs, whether it finds what the rule finds (confusion matrix against rule incidents), whether its inputs drift from training, and why a window was flagged. The model stays in shadow mode: it creates no alert. The offline benchmark is measured when the image is built. |
| Reports | `/reports`, the API and `flask reports generate`: daily or monthly PDF, UTC closed-open range, aggregates only. A partial or failed data source fails the report. Each generation is recorded with the file's SHA-256. |

Roles: all roles read the alert, ML and report pages and may generate reports (the audit use case needs the auditor to). Only analysts
and administrators change incidents. Only administrators send test notifications.

## Decisions to confirm
1. Mailpit and a local webhook sink are the defaults, so nothing leaves the machine. Mailpit's inbox is published on 127.0.0.1:8025
   only (an addition to the "only 8000 and 5601" rule, as planned in the compose comment for SCRUM-40).
2. Cooldown is tracked in MongoDB rather than the planned Redis key `cooldown:<rule>:<key>`, so it survives a Redis restart and the
   suppressed notification stays visible.
3. The five-failure rule's incidents are the only reference the model can be compared with; they are not certain labels.
4. Reports say "mode observation" for the model and never present its signals as incidents.

## Not done (the pages list these too)
Rule creation interface, regex and silence rules, ML-triggered alerts, custom e-mail templates, chart attachments, snooze,
escalation levels, WebSocket push (the pages refresh every 30 s). No sign-in rate limiting yet (SCRUM-33).

## Verification
- Unit tests, plus real-MongoDB tests (`MONGO_TEST_URL`) for the outbox, concurrency, statistics and queries.
- `ML shadow pipeline` workflow: upload and TCP event through Kafka; incident; one e-mail and one webhook; health checks green; test
  notification; ML monitor sees the running scorer; PDF generated and audited; incident acknowledged and resolved.

The outbox selects up to 500 incidents with missing channel records per pass. The regression test checks that the next pass reaches incident 501.
