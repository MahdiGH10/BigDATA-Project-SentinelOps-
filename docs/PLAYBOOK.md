# SentinelOps — Build Playbook (24 → 30 Nov 2026)

Hard deadline **Mon 30 Nov**. The Jira sprints keep their stories; only their dates move.
Safety net: tag **`v0.9-mvp` on Fri 27** = mandatory modules M1–M5 (15/20). Everything after is bonus.

## Day-by-day (aligned with Jira sprints)

| Day | Sprint | Stories | Done when |
|---|---|---|---|
| **Tue 24** (tonight) | S1 | 15 repo · 16 compose · 17 Flask · 18 template · 19 CSV pipeline · 20 generator | `make up` green, sample visible in Kibana Discover |
| **Wed 25** | S1→S2 | 11 prof email · 12/13/14 docs (Claude drafts from plan, Mahdi edits) · 21 upload · 22 JSON+TXT | upload a file in the UI → docs in ES |
| **Thu 26** | S2 | 23 reconciler · 24 search · 25 stats · 26 tests+CI · 27–30 UI pages | search + overview page work end-to-end |
| **Fri 27** | S3 | 31 Kibana dashboard · 32 auth · 33 Redis cache/rate-limit · 34 Swagger · **35 MVP gate → tag v0.9-mvp** | clean-machine `make up` passes J1–J3 |
| **Sat 28** | S3 | 36 rules · 37 worker · 38 dedup/cooldown · 39 Scenario C rules · 40 email/webhook | brute-force sample → incident + Mailpit mail |
| **Sun 29** | S4 | 41 incident inbox · 43 stream · 44 Socket.IO · 45 live tail · 48 compliance report | live generator → browser updates < 2 s |
| **Mon 30** | S4 | 49 regression + tag v1.0 · 50 report, slides, demo video | submitted before evening |

**Cut order if behind** (drop from the top): 46 browser notifications → 42 escalation → 47 latency test →
regex rule editor (part of 36) → 41 snooze/comments (keep ack/resolve).

## The loop for every story (Claude Code)
```
/story SCRUM-21     # reads Jira, In Progress, branch, plan → you say "go" → code + tests → PR + Jira comment
(review the PR on GitHub, run it, merge it yourself)
/done SCRUM-21      # sync main, Jira → Done, next story
```
Start of day: `/standup` (paste it to the teacher if he asks). Before the defense: `/explain <module>`.

## How Jira stays updated
- Claude Code talks to Jira through the official **Atlassian plugin** (enabled in `.claude/settings.json`;
  first run: `/mcp` → atlassian → log in).
- Status moves: To Do → In Progress (`/story`) → Done (`/done`, only after *you* merged).
- Every PR link and test evidence is commented on the issue → the teacher sees traceability.
- Optional, 2 min: install **GitHub for Atlassian** (Jira → Apps) so branches/commits/PRs with `SCRUM-NN`
  appear in each issue's Development panel automatically.

## How GitHub stays updated
- `main` is protected by habit: one branch per story, PR, you merge. CI (`.github/workflows/ci.yml`) runs tests on each PR.
- Commit format `SCRUM-NN: summary` is enforced by `.githooks/commit-msg`.
- Tags: `v0.9-mvp` (Fri 27), `v1.0` (Mon 30).

## Your touch (what makes this *your* project)
- **Authorship**: every commit is `Mahdi Gharbi <mgharbi031@gmail.com>`. Claude Code attribution is off
  (`.claude/settings.json` → `attribution`) and the hook strips any AI trailer as a second lock.
- **Decisions are yours**: Claude stops at design choices with options; you pick. Log them in `docs/JOURNAL.md`.
- **Write the detection logic yourself** (SCRUM-39: brute-force window/threshold, allowed countries). It's ~40 lines
  and it's the first thing a professor will ask about.
- **Review every PR**: run it, read the diff, ask "why" in the PR. Merge yourself.
- **Defense prep**: `/explain` each module once; you must be able to draw the architecture from memory.

## Run it
```bash
make setup         # hooks, author, .env, data dirs
make up            # first pull ~2.5 GB; ES needs ~1 GB RAM (Docker Desktop: give it ≥ 6 GB)
make seed && make ingest-sample
make count         # expect ≈ 6 000 docs (3 formats × ~2 010)
```
Kibana → Stack Management → Data views → create `security-logs-*` (time field `@timestamp`) → Discover.
