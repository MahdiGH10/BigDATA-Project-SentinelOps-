# SCRUM-20 (+ 22, 43) — Controllable Scenario C simulator and the five log types

Jira: SCRUM-20, SCRUM-22, SCRUM-43 · PDF p.3 (Scenario C), p.8 (M2), p.12 (H), p.19 (test data with Faker)

## Goal
One command produces realistic traffic of all five Scenario C log types, with attacks chosen by the operator, as files or as a live
stream, repeatable from a seed, with a written statement of what each run planted and which alerts it should raise.

## Decisions (proposed: change anything before approving)
1. **Control by command line** (`make sim ...`), run in its own container (compose profile `sim`, never started by `make up`). A web "lab" page
   is not included: the app has no login yet, so anyone could trigger traffic.
2. **No change to the index template or the CSV header.** JSON gains two optional keys, `category` and `dst_ip`, mapped to the existing
   `event.category` and `destination.ip`. When `category` is absent it is derived from `action`.
3. **Ground truth stays out of the data.** Events carry no "this is an attack" marker, so alert rules and ML cannot cheat. It is written to a manifest file.
4. **Faker** for names and hosts (`scripts/requirements.txt`, pinned; not added to the web app image).
5. **Fictional data only.** Attacks are log lines; nothing is ever sent to a real host.

## The five log types
| category | actions | file form |
|---|---|---|
| authentication | login, logout, mfa, password_change | `authentication_events.csv` |
| intrusion_detection | ids_alert, sqli_attempt, brute_force_signature, port_scan | `firewall_ids_events.jsonl` |
| network (firewall) | firewall_allow, firewall_deny | `firewall_ids_events.jsonl` |
| file / database access | file_read, file_download, db_query (paths under `/confidential`, `/db/payroll`) | `system_audit.txt` |
| configuration / admin (audit) | user_create, role_change, config_change, log_disable | `system_audit.txt` |

TXT keeps today's line layout, so the existing grok parses it. Each dataset also has a `*_malformed` variant.

## Scenarios (combinable)
| name | what it plants | expected alert (for module G) |
|---|---|---|
| `baseline` | normal traffic only, with a day/night rhythm | none |
| `brute_force` | at least 5 failures from one IP within 5 minutes, then a success | brute force; simulated block of that IP |
| `sqli` | SQL-injection payloads in paths | intrusion, CRITICAL |
| `port_scan` | one IP denied on many ports | firewall scan |
| `forbidden_country` | successful login from a public IP outside `ALLOWED_COUNTRIES` | SOC geo alert |
| `sensitive_access` | unusual user reads confidential files at night | sensitive access |
| `admin_abuse` | privilege escalation, then audit logging disabled | compliance, CRITICAL |
| `silence` | one service stops logging for a while | silence alarm |
| `volume_spike` | sudden flood of events | anomaly (module I) |

Foreign addresses must really resolve in GeoIP to the intended country; the live check proves it. No country is ever written by the generator.

## Command
```
python -m simulator generate --scenario brute_force,sqli --count 2000 --days 7 --seed 42 --out data/sim
python -m simulator stream   --scenario baseline --rate 5 [--duration 600]
python -m simulator list
```
`--count` = number of baseline events; attacks are added on top. Timestamps always end at the present, never in the future.
Same seed + same `--end` gives byte-identical files. `stream` sends JSON lines to `logstash:5044` (internal network) and stops cleanly on Ctrl+C;
pressing a scenario again means running a second short command beside a baseline stream.

Each `generate` writes `manifest.json`: seed, parameters, rows per file, malformed rows, and per planted attack its type, IP, user, time window and expected alert.
A copy for the reference seed is committed under `datasets/expected-incidents/`.

## Pipeline work (SCRUM-22)
- `90-normalize.conf`: `category` and `dst_ip` mapping (invalid IP dropped and tagged), category derivation for the new actions, GeoIP unchanged (public source IPs only).
- `99-output.conf`: dead letter queue enabled, so a document Elasticsearch rejects is kept and countable, never silently dropped.

## Files
`scripts/simulator/` (new), `scripts/requirements.txt`, `scripts/gen_logs.py` (kept as a thin compatible wrapper), `docker-compose.yml` (profile `sim`; dead letter queue setting),
`elk/logstash/pipeline/90-normalize.conf`, `99-output.conf`, `Makefile` (`sim`, `sim-stream`), `datasets/expected-incidents/`, `webapp/tests/test_simulator.py`, `.github/workflows/ci.yml` (install `scripts/requirements.txt`), `README.md`.

## Done when
- [ ] SCRUM-20: three datasets plus malformed variants; `--seed` and `--count`; benign traffic, 5-failure brute force, SQLi, sensitive access, silence gap; expected counts and incidents documented
- [ ] SCRUM-22: `firewall_ids_events.jsonl` and `system_audit.txt` indexed; bad lines tagged and counted; `file.id` on file events; GeoIP only on public IPs
- [ ] SCRUM-43: the stream indexes continuously into `security-logs-*` with the same schema, at the requested rate
- [ ] tests: determinism, per-scenario properties (for example brute force really has 5 failures within 5 minutes), no future timestamps, manifest matches the files
- [ ] live proof: for every scenario, upload or stream it, and the Elasticsearch counts equal the manifest, with zero rejected documents beyond the planted malformed lines

## Out of scope
Alert rules and the blocking itself (module G), live browser updates (SCRUM-44/45), ML jobs (module I), a web control page, new dashboard pages.
