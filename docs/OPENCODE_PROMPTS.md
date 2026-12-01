# Prompts for opencode (copy-paste)

Model note: free models are weak at long tasks. One prompt = one small job. Switch to **Plan** mode (Tab) for
the first read-only prompt, **Build** mode for the rest.

---
## PROMPT 0 — first boot check (run once, tonight)

```
Read AGENTS.md and docs/PLAYBOOK.md first.

Goal: bring the stack up and verify it. You are in VERIFY mode: do NOT edit any file in elk/, docker-compose.yml
or webapp/ unless I explicitly say so. If something fails, report it, do not fix it.

Steps:
1. make setup
2. make up        (first image download takes several minutes, wait for it)
3. make ps        (every service must be healthy; es-init must be Exited 0)
4. curl -s localhost:8000/health
5. make seed && make ingest-sample
6. wait 60 seconds, then make count   (expect about 6000 documents; 3 files x ~2010 events)
7. make logs s=logstash  (last 60 lines only)

Print exactly:
- table: service | status
- /health JSON
- the make count output
- any ERROR or WARN lines from Logstash (verbatim)
- "VERDICT: PASS" or "VERDICT: FAIL + the single most likely cause"
Then stop and wait for me.
```

---
## PROMPT TEMPLATE — implement a story (the brief comes from Claude)

```
Read AGENTS.md, then docs/briefs/SCRUM-NN.md.
Implement exactly that brief: only the files it lists, the contracts it gives.
First show me a plan of at most 10 lines and wait for "go".
After "go": write the code, run make test, fix until green.
Rules: no refactoring outside the brief, no new dependencies unless the brief lists them,
commit message "type(scope): <summary>" (Conventional Commits, no Jira key), no AI attribution lines.
At the end print: files changed, make test output, anything you could not do.
```

---
## PROMPT — fix after Claude's review

```
Read AGENTS.md and docs/briefs/SCRUM-NN.md again.
Apply ONLY these review fixes, nothing else:
<paste Claude's review points here>
Run make test, then print files changed and the test output.
```

---
## PROMPT — when something fails (diagnose, do not guess)

```
Do not change any file. Run: <failing command>. Show the full error, then show the 3 most relevant files.
Explain in 5 lines what is wrong. I will decide the fix.
```
