---
description: Start and implement a Jira story end-to-end (Jira → branch → code → tests → PR)
argument-hint: SCRUM-NN
---
Story: $ARGUMENTS

1. **Read the story** with the Atlassian MCP (site mgharbi031.atlassian.net, project SCRUM): summary, description,
   acceptance criteria, labels, parent epic. If the MCP is not connected, tell Mahdi to run `/mcp` and stop.
2. **Jira → In Progress** (transition the issue). Assign it to Mahdi if unassigned.
3. **Branch**: `git switch main && git pull`, then `git switch -c feat/$ARGUMENTS-<short-slug>`.
4. **Plan**: show Mahdi a ≤10-line plan (files touched, approach, tests, any design decision with options).
   **Wait for "go".** Do not write code before that.
5. **Implement** following CLAUDE.md (contracts, ADRs, conventions). Write/extend tests for every acceptance criterion.
6. **Verify**: `make test` and `docker compose config -q` must pass. If the stack is running, smoke-test the feature
   (curl / Kibana) and paste the evidence in the PR.
7. **Commit** (as Mahdi, no AI trailers): `$ARGUMENTS: <imperative summary>` + a short WHY body. Small logical commits are fine.
8. **Push + PR**: `git push -u origin HEAD`, then `gh pr create --base main --title "$ARGUMENTS: …" --body-file <filled copy of
   .github/pull_request_template.md>` (What / Why / How to test / Acceptance criteria checklist / Jira link).
9. **Jira comment**: PR link + 2-line summary + test evidence.
10. **Journal**: append 3–5 lines to `docs/JOURNAL.md` (what, why, what Mahdi must be able to explain).
11. Stop and tell Mahdi in 3 lines: PR link, what to review first, anything he must decide.
