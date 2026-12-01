# START HERE — tonight (Ubuntu VM or WSL2)

## 0. VM sizing
8 GB RAM, 4 CPUs, 40 GB disk, Ubuntu 24.04. (WSL2: put `memory=6GB` and
`kernelCommandLine=sysctl.vm.max_map_count=262144` in `%UserProfile%\.wslconfig`, then `wsl --shutdown`.)

## 1. Get the project into the VM (Linux filesystem, never /mnt/c)
```bash
mkdir -p ~/projects && cd ~/projects
unzip ~/Downloads/sentinelops.zip && cd sentinelops
```

## 2. Install everything (once)
```bash
./scripts/vm-setup.sh
# log out and log back in (docker group), then:
cd ~/projects/sentinelops
gh auth login
```

## 3. Start opencode in the repo
```bash
opencode
```
Pick your free model, press Tab for Plan mode, and paste **PROMPT 0** from `docs/OPENCODE_PROMPTS.md`.
(You can also run the commands yourself: `make setup && make up && make seed && make ingest-sample && make count`.)

## 4. Verify yourself (2 min)
- `make ps` → everything healthy, `es-init` Exited (0)
- http://localhost:8000 → page shows "healthy — elasticsearch: up · mongodb: up · redis: up"
- `make count` → about 6000
- Kibana http://localhost:5601 → Stack Management → Data views → create `security-logs-*`, time field `@timestamp` → Discover shows events

## 5. Create the GitHub repo and push
```bash
gh repo create MahdiGH10/sentinelops --private --source=. --push
```

## 6. Come back to Claude (claude.ai) with
- `make ps` and `make count` output (or opencode's VERDICT)
- If FAIL: `make logs s=logstash` (last 60 lines)
Then ask: **brief SCRUM-21** and the loop starts (see docs/PLAYBOOK.md).

## Rules for the coding agent
- It never edits elk/ or docker-compose.yml while only verifying.
- `git status` + `git diff` before every commit; you merge, not the agent.
- One small story per session; commit format `type(scope): summary`, e.g. `feat(upload): add validation service` (hook-enforced).
