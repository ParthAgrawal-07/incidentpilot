# One entry point for every check. CI runs exactly `make check`.
.DEFAULT_GOAL := help
SRC := src tests demo

.PHONY: help install lint format typecheck arch test test-integration check docs-check \
	demo-up demo-down demo-load demo-smoke clean
COMPOSE := docker compose -f demo/docker-compose.yml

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

demo-up: ## Build and start the demo services (gateway on :8080)
	$(COMPOSE) up --build --detach --wait

demo-down: ## Stop the demo
	$(COMPOSE) down

demo-load: ## Send steady traffic to the gateway (RPS=5 DURATION=600)
	uv run python -m demo.loadgen --rps $${RPS:-5} --duration $${DURATION:-600}

demo-smoke: ## Check the running demo end to end, including one injected fault
	./scripts/demo_smoke.sh

clean: ## Remove caches
	rm -rf .mypy_cache .pytest_cache .ruff_cache .coverage htmlcov
