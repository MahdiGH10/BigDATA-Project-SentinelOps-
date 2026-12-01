# Git workflow

```
feat/SCRUM-NN-slug ──PR──► develop ──PR──► staging ──PR──► main ──tag vX.Y.Z
   (dev)                     (dev)         (staging)       (prod)
```
- **Never commit to `develop`, `staging` or `main`.** Work on `feat/SCRUM-NN-short-slug`, open a PR, CI must pass, you merge.
- **Commit subject:** Conventional Commits, `type(scope): imperative summary`, e.g. `feat(upload): add validation service`
  (types: feat, fix, docs, style, refactor, perf, test, build, ci, chore, revert; the `commit-msg` hook rejects anything else
  and strips AI trailers). One logical change per commit. The Jira key goes in the branch name and the PR description, not in commits.
- **PR:** use the template, link the Jira issue, paste evidence (curl output / screenshot).
- **Tags:** `v0.9-mvp` when M1-M5 pass acceptance (SCRUM-35), `v1.0` for the final delivery (SCRUM-49).
- **Hotfix:** branch from `main`, PR to `main`, then merge `main` back into `develop`.

## GitHub settings to apply once (Settings → Branches)
Protect `main`, `staging`, `develop`: require a pull request, require the `ci` checks (`test`, `compose`),
block force pushes. Default branch: `develop`.
