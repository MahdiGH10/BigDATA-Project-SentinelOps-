.PHONY: setup up down ps logs test seed ingest-sample count reset hooks

setup:            ## one-time: hooks, author, .env, data dirs
	./scripts/setup-dev.sh

up:               ## start the whole stack
	docker compose up -d --build
	@echo "web http://localhost:8000  ·  kibana http://localhost:5601"

down:
	docker compose down

ps:
	docker compose ps

logs:             ## make logs s=logstash
	docker compose logs -f --tail=100 $(s)

test:
	cd webapp && python -m pytest -q

seed:             ## regenerate synthetic samples
	python3 scripts/gen_logs.py --out data/samples --n 2000

ingest-sample:    ## drop the samples into the watch folders (until the upload UI exists)
	@for f in csv:csv json:jsonl txt:txt; do \
	  fmt=$${f%%:*}; ext=$${f##*:}; id=$$(python3 -c "import uuid;print(uuid.uuid4().hex)"); \
	  cp data/samples/auth_sample.$$ext data/staging/$$id.$$ext && mv data/staging/$$id.$$ext data/watch/$$fmt/$$id.$$ext; \
	  echo "$$fmt → $$id"; done

count:            ## docs indexed in ES
	docker compose exec elasticsearch curl -s 'localhost:9200/security-logs-*/_count?pretty'

reset:            ## DANGER: wipe all volumes
	docker compose down -v

hooks:
	git config core.hooksPath .githooks && chmod +x .githooks/*
