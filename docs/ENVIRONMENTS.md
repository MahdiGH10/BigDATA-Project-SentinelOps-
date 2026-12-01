# Environments

One codebase, three environments. Compose layers `docker-compose.yml` (base) + `compose/<env>.yml` (override),
read with `--env-file`. Select with `ENV=` (default `dev`).

| | **dev** | **staging** | **prod** |
|---|---|---|---|
| Git branch | `feat/*` → `develop` | `staging` | `main` (+ tag `vX.Y.Z`) |
| Env file | `.env` ← `.env.example` | `.env.staging` ← `env/staging.env.example` | `.env.prod` ← `env/prod.env.example` |
| Compose project | `sentinelops` | `sentinelops-staging` | `sentinelops-prod` |
| Web / Kibana ports | 8000 / 5601 | 8100 / 5701 | 8000 / 5601 |
| Webapp | gunicorn `--reload`, code mounted, `FLASK_DEBUG=1` | 2 workers, no debug | 4 workers, read-only fs, `restart: always` |
| Memory limits | none | ES 2g · LS 1g · Kibana 1g | ES 3g · LS 1.5g · Kibana 1g |
| Log rotation | default | 10 MB × 3 | 20 MB × 5 |
| Secrets | throwaway | real, not committed | real, not committed |

Each environment has its own project name, so **its own volumes** (ES, Mongo, Redis): staging data never mixes with dev.
Only the web and Kibana ports are published, on `127.0.0.1` (ADR-6). Put nginx/TLS in front if you expose them.

## Commands
```bash
make up                    # dev
cp env/staging.env.example .env.staging   # edit: replace every change-me
make up ENV=staging
cp env/prod.env.example .env.prod         # edit: openssl rand -base64 32 for each secret
make up ENV=prod
make ps ENV=staging        # every target takes ENV
make config-all            # validate the three compose configs (CI runs this)
```
`make up` refuses to start staging or prod while the env file is missing or still contains `change-me`.

## Promotion
`feat/*` → PR → `develop` → PR → `staging` (deploy, run the acceptance checks) → PR → `main` → tag `vX.Y.Z` (prod).
See `docs/GIT_WORKFLOW.md`.

## Limits worth knowing
- Elasticsearch security is disabled in every environment (single node, never published). Fine for the lab, not for the internet.
- Memory limits are sized for an 8 GB host; raise `ES_HEAP`/limits on a bigger machine (heap ≈ half the ES limit).
- There is no automatic deploy yet: staging/prod run on whichever host you `make up` on.
