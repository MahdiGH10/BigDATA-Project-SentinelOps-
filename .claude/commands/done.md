---
description: Close a story after Mahdi merged its PR (sync main, Jira → Done)
argument-hint: SCRUM-NN
---
Story: $ARGUMENTS

1. `gh pr list --state merged --search "$ARGUMENTS"` — confirm the PR is merged. If not, stop and say so.
2. `git switch main && git pull && git branch -d <story branch>` (also delete the remote branch if it still exists).
3. Jira (Atlassian MCP): add a comment "Merged in <PR link>, commit <short sha>", then transition $ARGUMENTS to **Done**.
4. If this story closes all stories of its epic, tell Mahdi (he decides whether to close the epic).
5. Print the next story in the active sprint by priority, in one line.
