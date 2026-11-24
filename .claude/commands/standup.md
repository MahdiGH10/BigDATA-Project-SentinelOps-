---
description: Daily standup from Jira + git (copy-paste ready)
---
Build Mahdi's standup:
- From Jira (active sprint of project SCRUM): stories Done since yesterday, In Progress, To Do; sprint points done/total.
- From git: `git log --since=yesterday --oneline --all`.
- Compare against today's line in `docs/PLAYBOOK.md`; flag if behind and propose what to cut (use the cut order there).

Output exactly, nothing else:
```
Yesterday: …
Today: …
Blockers: …
Sprint: X/Y pts · on track | behind (cut: …)
```
