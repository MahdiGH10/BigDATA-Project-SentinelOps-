.PHONY: sim sim-stream setup up down ps logs test seed ingest-sample count reset hooks config-all check-env

# Environment: make <target> ENV=dev|staging|prod   (default dev)
#   dev     -> .env          + compose/dev.yml      (hot reload, debug)
#   staging -> .env.staging  + compose/staging.yml  (prod-like, ports 8100/5701)
#   prod    -> .env.prod     + compose/prod.yml     (limits, read-only webapp)
ENV ?= dev
ENV_FILE := $(if $(filter dev,$(ENV)),.env,.env.$(ENV))
DC = docker compose --env-file $(ENV_FILE) -f docker-compose.yml -f compose/$(ENV).yml

setup:            ## one-time: hooks, author, .env, data dirs
	./scripts/setup-dev.sh

check-env:        ## fail if the env file is missing or still has placeholder secrets
	@test -f $(ENV_FILE) || { echo "x $(ENV_FILE) missing: cp $(if $(filter dev,$(ENV)),.env.example,env/$(ENV).env.example) $(ENV_FILE)"; exit 1; }
	@if [ "$(ENV)" != "dev" ] && grep -qi 'change-me' $(ENV_FILE); then echo "x $(ENV_FILE) still contains change-me placeholders"; exit 1; fi

up: check-env     ## start the whole stack for ENV
	$(DC) up -d --build
	@set -a; . ./$(ENV_FILE); set +a; echo "[$(ENV)] web http://localhost:$${WEB_PORT:-8000}  ·  kibana http://localhost:$${KIBANA_PORT:-5601}"

down:
	$(DC) down

ps:
	$(DC) ps

logs:             ## make logs s=logstash
	$(DC) logs -f --tail=100 $(s)

test:
	cd webapp && python -m pytest -q

.PHONY: test-integration test-cov
INTEGRATION_BASE_URL ?= http://localhost:8000

test-integration:
	cd webapp && INTEGRATION_BASE_URL=$(INTEGRATION_BASE_URL) python -m pytest -qs tests/integration

test-cov:
	cd webapp && python -m pytest -q --cov=app --cov-fail-under=85 --cov-report=term-missing --cov-report=html

seed:             ## regenerate synthetic samples
	python3 scripts/gen_logs.py --out data/samples --n 2000

ingest-sample:    ## drop the samples into the watch folders (until the upload UI exists)
	@for f in csv:csv json:jsonl txt:txt; do \
	  fmt=$${f%%:*}; ext=$${f##*:}; id=$$(python3 -c "import uuid;print(uuid.uuid4().hex)"); \
	  cp data/samples/auth_sample.$$ext data/staging/$$id.$$ext && mv data/staging/$$id.$$ext data/watch/$$fmt/$$id.$$ext; \
	  echo "$$fmt → $$id"; done

count:            ## docs indexed in ES
	$(DC) exec -T elasticsearch curl -s 'localhost:9200/security-logs-*/_count?pretty'

reset:            ## DANGER: wipe all volumes of ENV
	$(DC) down -v

config-all:       ## validate every environment's compose config (used by CI)
	docker compose --env-file .env.example -f docker-compose.yml -f compose/kafka.yml -f compose/detection.yml -f compose/alerting.yml -f compose/ml-shadow.yml --profile ml-shadow config -q
	docker compose --env-file .env.example -f docker-compose.yml -f compose/dev.yml config -q
	docker compose --env-file env/staging.env.example -f docker-compose.yml -f compose/staging.yml config -q
	docker compose --env-file env/prod.env.example -f docker-compose.yml -f compose/prod.yml config -q
	docker compose --env-file .env.example -f docker-compose.yml -f compose/kafka.yml config -q
	docker compose --env-file .env.example -f docker-compose.yml -f compose/kafka.yml -f compose/detection.yml config -q
	@echo "OK: dev, staging, prod, Kafka and detection compose configs are valid"

hooks:
	git config core.hooksPath .githooks && chmod +x .githooks/*

SCENARIO ?= baseline
ARGS ?=

sim:              ## files: make sim SCENARIO=brute_force,sqli ARGS="--count 2000"  -> data/sim/
	@mkdir -p data/sim
	$(DC) --profile sim run --rm --build sim generate --scenario $(SCENARIO) $(ARGS)

sim-stream:       ## live: make sim-stream SCENARIO=baseline,port_scan ARGS="--rate 5 --duration 60"
	@mkdir -p data/sim
	$(DC) --profile sim run --rm --build sim stream --scenario $(SCENARIO) $(ARGS)

.PHONY: kafka-live-up kafka-live kafka-live-stop
KAFKA_DC = $(DC) -f compose/kafka.yml -f compose/detection.yml

kafka-live-up:    ## start the Kafka source, ELK and rule worker
	$(KAFKA_DC) up -d --build --wait

kafka-live:       ## send 10,000 synthetic events, two per second
	@mkdir -p data/sim
	$(KAFKA_DC) --profile sim run --rm --build --name sentinelops-live-producer sim stream --bootstrap-servers kafka:9092 --scenario $(SCENARIO) --rate 2 --count 10000 $(ARGS)

kafka-live-stop:  ## stop the simulator and leave the pipeline running
	docker stop sentinelops-live-producer
