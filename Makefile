# One entry point for every check. CI runs exactly `make check`.
.DEFAULT_GOAL := help
SRC := src tests demo tools benchmark comparisons

.PHONY: help install lint format typecheck arch test test-integration check docs-check sandbox-image \
	test-unit test-blackbox test-whitebox test-property coverage test-system gui-install \
	test-gui test-site test-load test-load-api test-stress test-mutation test-stack test-live \
	up down demo-up demo-down demo-load demo-smoke dashboards obs-check obs-smoke \
	access-key bench-list bench-one bench-all bench bench-compare bench-offline profile bench-generate bench-check clean api worker e2e eval-retrieval index \
	deploy-up deploy-down deploy-logs deploy-index deploy-smoke deploy-clean \
	deploy-backup deploy-backups deploy-restore deploy-flags deploy-plan deploy-failed deploy-reload
COMPOSE := docker compose -f demo/docker-compose.yml
# One-VM deploy (docs/deploy.md). FIXES=1 adds fix proposals and gives the worker Docker;
# PUBLIC=1 adds the read-only public proxy (ADR-0035). WORKERS=n and APIS=n run several copies, the
# APIs behind a load balancer (ADR-0056); .env can hold them, so that every target and the
# automatic deploy agree.
WORKERS ?= $(shell sed -n 's/^DEPLOY_WORKERS=//p' .env 2>/dev/null | tail -n 1)
APIS ?= $(shell sed -n 's/^DEPLOY_APIS=//p' .env 2>/dev/null | tail -n 1)
BALANCED := $(filter-out 0 1,$(APIS))
SCALE := $(if $(WORKERS),--scale worker=$(WORKERS)) $(if $(BALANCED),--scale api=$(APIS))
DEPLOY := HOST_UID=$$(id -u) HOST_GID=$$(id -g) DOCKER_GID=$$(stat -c %g /var/run/docker.sock 2>/dev/null) \
	$(if $(BALANCED),API_UPSTREAM=balancer:8800) \
	docker compose -f compose.yaml -f compose.deploy.yaml $(if $(FIXES),-f compose.fixes.yaml) \
	$(if $(PUBLIC),-f compose.public.yaml) $(if $(BALANCED),-f compose.balanced.yaml)
PROMTOOL := docker run --rm -v $(CURDIR)/observability/prometheus:/etc/prometheus:ro -w /etc/prometheus \
	--entrypoint promtool prom/prometheus:v3.1.0
AMTOOL := docker run --rm -v $(CURDIR)/observability/alertmanager:/a \
	--entrypoint /bin/sh prom/alertmanager:v0.28.0 -c

help: ## Show this help
	@grep -E '^[a-zA-Z0-9_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-18s %s\n", $$1, $$2}'

install: ## Install every dependency group from uv.lock and the git hooks
	uv sync --locked --all-groups
	uv run pre-commit install

lint: ## Ruff lint and format check
	uv run ruff check $(SRC)
	uv run ruff format --check $(SRC)

format: ## Auto-fix lint issues and format code
	uv run ruff check --fix $(SRC)
	uv run ruff format $(SRC)

typecheck: ## mypy --strict
	uv run mypy --strict $(SRC)

arch: ## Enforce hexagonal import boundaries
	uv run lint-imports

# ---------- tests (docs/testing.md explains every level) ----------
PYTEST := uv run pytest
# Adapters that only real Postgres or Redis can exercise: gated by test-integration instead.
NEEDS_SERVICES := */adapters/postgres/*,*/adapters/redis_queue.py,*/adapters/redis_cache.py
REPORTS := reports

test: ## Every fast offline test (unit, black-box, white-box, property) + coverage gates
	$(PYTEST) --cov=incidentpilot --cov-report=term-missing --cov-report=xml --cov-report=html \
		--junitxml=$(REPORTS)/junit-unit.xml
	uv run coverage report --include='src/incidentpilot/domain/*' --fail-under=90 > /dev/null \
		|| { echo "domain branch coverage is below 90%"; exit 1; }
	uv run coverage report --omit='$(NEEDS_SERVICES)' --fail-under=85 > /dev/null \
		|| { echo "package branch coverage is below 85%"; exit 1; }

test-unit: ## Unit tests only (one module at a time, fakes for everything else)
	$(PYTEST) -m unit

test-blackbox: ## Black-box tests: written from requirements (partitions, boundaries, tables)
	$(PYTEST) -m blackbox

test-whitebox: ## White-box tests: written from code structure; branch coverage report
	$(PYTEST) -m whitebox --cov=incidentpilot --cov-branch --cov-report=term-missing

test-property: ## Property-based tests (Hypothesis), deeper "ci" profile
	HYPOTHESIS_PROFILE=ci $(PYTEST) -m property

coverage: test ## White-box coverage report: open reports/coverage-html/index.html
	@echo "HTML report: $(REPORTS)/coverage-html/index.html"

test-integration: ## Integration tests: real Postgres, Redis and processes (needs Docker)
	$(PYTEST) -m integration --cov --cov-report=term-missing \
		--junitxml=$(REPORTS)/junit-integration.xml
	uv run coverage report --include='$(NEEDS_SERVICES)' --fail-under=90 > /dev/null \
		|| { echo "Postgres and Redis adapter branch coverage is below 90%"; exit 1; }

test-system: ## System tests against the running stack (run `make up` first)
	$(PYTEST) -m system --junitxml=$(REPORTS)/junit-system.xml

gui-install: ## Download Chromium for the GUI tests (once per machine)
	uv run --group gui playwright install --with-deps chromium

test-gui: ## GUI tests: Playwright drives Grafana, Prometheus and Alertmanager (stack running)
	uv run --group gui pytest -m gui --tracing retain-on-failure \
		--screenshot only-on-failure --output test-results --junitxml=$(REPORTS)/junit-gui.xml

test-site: ## Browser tests of the public site (needs `npm run build` in web/ first)
	uv run --group gui pytest -m site --tracing retain-on-failure --output test-results/failures

test-load: ## Load test: 20 shoppers for 60 s must meet p95 and error budget (stack running)
	uv run --group perf pytest -m load --junitxml=$(REPORTS)/junit-load.xml

test-load-api: ## Load test of IncidentPilot's own API: 50 people reading for 60 s (make deploy-up running)
	LOAD_API_RUNS=$$($(DEPLOY) exec -T api python /repo/tests/perf/seed_api.py | tail -n 1) \
		uv run --group perf pytest -m load_api --junitxml=$(REPORTS)/junit-load-api.xml

test-stress: ## Stress test: ramp past capacity, report the breaking point, check recovery
	uv run --group perf pytest -m stress --junitxml=$(REPORTS)/junit-stress.xml

test-live: ## Live LLM tests against the real Groq API (needs GROQ_API_KEY in .env; costs cents)
	$(PYTEST) -m live --junitxml=$(REPORTS)/junit-live.xml -rs

test-mutation: ## Mutation testing of the core with mutmut; fails under the score gate
	uv run python tools/clean_mutants.py
	HYPOTHESIS_PROFILE=mutation uv run --group mutation mutmut run --max-children $${JOBS:-4}
	uv run --group mutation mutmut export-cicd-stats
	uv run python tools/mutation_score.py mutants/mutmut-cicd-stats.json --min $${MIN_SCORE:-80}

test-stack: up ## Start the stack, run system, GUI, load and stress tests, then stop it
	$(MAKE) test-system test-gui test-load test-stress; status=$$?; $(MAKE) down; exit $$status

check: lint typecheck arch test ## Everything CI runs

docs-check: ## Parse every Mermaid UML diagram in docs/ (needs Node 20+)
	cd tools/mermaid-check && npm ci --silent
	node tools/mermaid-check/check.mjs $$(grep -rl '```mermaid' docs README.md)

access-key: ## Make an access key (ADR-0048): make access-key NAME=parth ROLE=approver [TEAM=platform]
	uv run python -m incidentpilot.adapters.access_file "$(NAME)" "$(ROLE)" --team "$(or $(TEAM),default)"

sandbox-image: ## Build the fix sandbox image (IP-16): Python, demo deps and pytest only
	docker build -f sandbox/Dockerfile -t incidentpilot-sandbox:latest .

up: ## Start everything: demo services, observability, alert sink (Grafana on :3000)
	docker compose up --build --detach --wait

down: ## Stop everything started by `make up`
	docker compose down

deploy-up: ## One-VM deploy: the stack plus API, worker, Postgres, Redis on 127.0.0.1 (FIXES=1, PUBLIC=1, WORKERS=n, APIS=n)
	$(DEPLOY) up --build --detach --wait $(SCALE)

deploy-reload: ## Restart the monitoring containers, so that they read their changed config files
	$(DEPLOY) restart prometheus loki alertmanager alloy grafana

deploy-down: ## Stop the one-VM deploy (data volumes are kept)
	$(DEPLOY) down

deploy-logs: ## Follow the API and worker logs of the one-VM deploy
	$(DEPLOY) logs --follow --tail=100 api worker

deploy-index: ## Index runbooks and resolved incidents in the one-VM deploy's Postgres
	$(DEPLOY) exec worker python -m incidentpilot index

deploy-plan: ## The plan of an account on the running deploy, or a change: make deploy-plan EMAIL=a@b.c TO=pro (free, pro, team)
	$(DEPLOY) exec -T api python -m incidentpilot plan $(EMAIL) $(TO)

deploy-flags: ## Feature flags of the running deploy: list them, or make deploy-flags NAME=sign_up TO=off (on, off, default)
	$(DEPLOY) exec -T api python -m incidentpilot flags $(NAME) $(TO)

deploy-failed: ## Failed runs of the running deploy: list them, or start one again with RUN=<id>
	$(DEPLOY) exec -T api python -m incidentpilot failed $(RUN)

deploy-audit: ## Check that nobody changed the audit log of the running deploy
	$(DEPLOY) exec -T api python -m incidentpilot audit

deploy-smoke: ## Check the running one-VM deploy: API, worker, git checkout, webhook, index
	./scripts/deploy_smoke.sh

deploy-backup: ## Back up the one-VM deploy's Postgres now and test that it restores (daily by itself)
	@if $(DEPLOY) ps --status running --services | grep -qx postgres; then \
		$(DEPLOY) run --rm --no-deps backup once; \
	else echo "Postgres is not running, so there is nothing to back up"; fi

deploy-backups: ## List the backups, newest first
	@$(DEPLOY) run --rm --no-deps backup list

deploy-restore: ## Put a backup in place of the database: make deploy-restore FILE=incidentpilot-....dump
	@test -n "$(FILE)" || { echo "Say which one: make deploy-restore FILE=... (see make deploy-backups)"; exit 1; }
	$(DEPLOY) stop api worker backup
	$(DEPLOY) run --rm --no-deps backup restore "$(FILE)"; status=$$?; \
		$(DEPLOY) up --detach --wait $(SCALE) && exit $$status

deploy-clean: ## Free disk after a deploy: untagged images, and build cache above 1 GB (keeps volumes)
	docker image prune --force
	docker builder prune --all --force --max-used-space 1gb

dashboards: ## Regenerate Grafana dashboards from tools/gen_dashboards.py
	uv run python tools/gen_dashboards.py

obs-check: ## Validate Prometheus config, alert rule unit tests and Alertmanager config (Docker)
	$(PROMTOOL) check config prometheus.yml
	$(PROMTOOL) check config --syntax-only scrape/incidentpilot.yml
	$(PROMTOOL) test rules tests/demo-alerts.test.yml tests/incidentpilot-alerts.test.yml
	$(AMTOOL) 'sed -e "s|__ALERT_WEBHOOK_URL__|http://alert-sink:8000/alerts|" \
		-e "s|__ALERT_WEBHOOK_TOKEN__|change-me|" \
		/a/alertmanager.yml.tmpl > /tmp/am.yml && amtool check-config /tmp/am.yml'

obs-smoke: ## Check the running stack: scrapes, logs, an alert within 2 min, RAM under 6 GB
	./scripts/obs_smoke.sh

mcp-obs: ## Run the Observability MCP server (stdio, or Streamable HTTP with PORT=8765)
	uv run python -m incidentpilot.mcp_servers.observability $(if $(PORT),--http $(PORT))

mcp-repo: ## Run the Repo/Runbook MCP server (stdio, or Streamable HTTP with PORT=8766)
	uv run python -m incidentpilot.mcp_servers.repo_runbook $(if $(PORT),--http $(PORT))

api: ## Run the HTTP API on :8800 (local mode runs the worker in-process; needs .env)
	uv run python -m incidentpilot api $(if $(PORT),--port $(PORT))

worker: ## Run one queue worker (external mode: INCIDENTPILOT_DATABASE_URL and Redis set)
	uv run python -m incidentpilot worker

e2e: ## Alert to report end to end on the running stack with the real LLM (costs cents)
	./scripts/e2e.sh

demo-up: ## Build and start only the demo services (gateway on :8080)
	$(COMPOSE) up --build --detach --wait

demo-down: ## Stop the demo
	$(COMPOSE) down

demo-load: ## Send steady traffic to the gateway (RPS=5 DURATION=600)
	uv run python -m demo.loadgen --rps $${RPS:-5} --duration $${DURATION:-600}

demo-smoke: ## Check the running demo end to end, including one injected fault
	./scripts/demo_smoke.sh

eval-retrieval: ## Recall@5 and NDCG@5 of vector, keyword and hybrid search on 30 labelled queries
	uv run python -m benchmark.retrieval_eval

index: ## Index runbooks and resolved runs into Postgres for hybrid search (needs pgvector)
	uv run python -m incidentpilot index

bench-list: ## List the fault scenarios in benchmark/faults.yaml
	uv run python -m benchmark.run_scenario --list

bench-one: ## Run one scenario against the running stack (SCENARIO=payments-error-rate)
	@test -n "$(SCENARIO)" || { echo "usage: make bench-one SCENARIO=<id>  (see make bench-list)"; exit 2; }
	uv run python -m benchmark.run_scenario $(SCENARIO)

bench-all: ## Run all 10 scenarios one after another (about 45 minutes)
	uv run python -m benchmark.run_scenario --all

COMPARE_NAME ?= compare-$(shell date -u +%F)
bench-compare: ## v1 vs v2 on the 15 nightly scenarios, one repeat, then the before/after table (make up, GROQ_API_KEY)
	uv run python -m benchmark.bench --subset nightly --repeats 1 --systems core,core-v2 \
		--name $(COMPARE_NAME) $(ARGS)
	uv run python -m benchmark.v2_compare benchmark/results/$(COMPARE_NAME).json

profile: ## py-spy flame graph of offline runs (scripted model and tools) -> docs/perf/$(PROFILE).svg
	uv run --group perf py-spy record --rate 250 --subprocesses --format flamegraph \
		--output docs/perf/$${PROFILE:-v1}.svg -- python -m tools.profile_run $(ARGS)

bench-offline: ## Score the deterministic diagnosis on all 79 scenarios, simulated telemetry, no stack or model (seconds)
	uv run python -m benchmark.offline $(ARGS)

bench-generate: ## Rewrite benchmark/scenarios.yaml (50+ labelled variants) from faults.yaml
	uv run python -m benchmark.generate

bench-check: ## Fail if benchmark/scenarios.yaml is out of date
	uv run python -m benchmark.generate --check

bench: ## Score multi-agent vs single-agent, 3 repeats, every scenario (make up; ARGS=--limit 15, --systems multi-agent,langgraph)
	uv run python -m benchmark.bench $(ARGS)

clean: ## Remove caches
	rm -rf .mypy_cache .pytest_cache .ruff_cache .coverage htmlcov
