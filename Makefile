# One entry point for every check. CI runs exactly `make check`.
.DEFAULT_GOAL := help
SRC := src tests demo tools benchmark

.PHONY: help install lint format typecheck arch test test-integration check docs-check \
	up down demo-up demo-down demo-load demo-smoke dashboards obs-check obs-smoke \
	bench-list bench-one bench-all clean
COMPOSE := docker compose -f demo/docker-compose.yml
PROMTOOL := docker run --rm -v $(CURDIR)/observability/prometheus:/etc/prometheus:ro -w /etc/prometheus \
	--entrypoint promtool prom/prometheus:v3.1.0
AMTOOL := docker run --rm -v $(CURDIR)/observability/alertmanager:/a \
	--entrypoint /bin/sh prom/alertmanager:v0.28.0 -c

help: ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-18s %s\n", $$1, $$2}'

install: ## Install dependencies from uv.lock and the git hooks
	uv sync --locked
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

test: ## Unit tests with domain coverage gate (>= 85%)
	uv run pytest --cov=incidentpilot --cov-report=term-missing
	uv run coverage report --include='src/incidentpilot/domain/*' --fail-under=85

test-integration: ## Integration tests (real processes; later stories add Docker)
	uv run pytest -m integration

check: lint typecheck arch test ## Everything CI runs

docs-check: ## Parse every Mermaid UML diagram in docs/ (needs Node 20+)
	cd tools/mermaid-check && npm ci --silent
	node tools/mermaid-check/check.mjs $$(grep -rl '```mermaid' docs README.md)

up: ## Start everything: demo services, observability, alert sink (Grafana on :3000)
	docker compose up --build --detach --wait

down: ## Stop everything started by `make up`
	docker compose down

dashboards: ## Regenerate Grafana dashboards from tools/gen_dashboards.py
	uv run python tools/gen_dashboards.py

obs-check: ## Validate Prometheus config, alert rule unit tests and Alertmanager config (Docker)
	$(PROMTOOL) check config prometheus.yml
	$(PROMTOOL) test rules tests/demo-alerts.test.yml
	$(AMTOOL) 'sed "s|__ALERT_WEBHOOK_URL__|http://alert-sink:8000/alerts|" \
		/a/alertmanager.yml.tmpl > /tmp/am.yml && amtool check-config /tmp/am.yml'

obs-smoke: ## Check the running stack: scrapes, logs, an alert within 2 min, RAM under 6 GB
	./scripts/obs_smoke.sh

demo-up: ## Build and start only the demo services (gateway on :8080)
	$(COMPOSE) up --build --detach --wait

demo-down: ## Stop the demo
	$(COMPOSE) down

demo-load: ## Send steady traffic to the gateway (RPS=5 DURATION=600)
	uv run python -m demo.loadgen --rps $${RPS:-5} --duration $${DURATION:-600}

demo-smoke: ## Check the running demo end to end, including one injected fault
	./scripts/demo_smoke.sh

bench-list: ## List the fault scenarios in benchmark/faults.yaml
	uv run python -m benchmark.run_scenario --list

bench-one: ## Run one scenario against the running stack (SCENARIO=payments-error-rate)
	@test -n "$(SCENARIO)" || { echo "usage: make bench-one SCENARIO=<id>  (see make bench-list)"; exit 2; }
	uv run python -m benchmark.run_scenario $(SCENARIO)

bench-all: ## Run all 10 scenarios one after another (about 45 minutes)
	uv run python -m benchmark.run_scenario --all

clean: ## Remove caches
	rm -rf .mypy_cache .pytest_cache .ruff_cache .coverage htmlcov
