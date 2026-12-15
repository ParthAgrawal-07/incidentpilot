# One entry point for every check. CI runs exactly `make check`.
.DEFAULT_GOAL := help
SRC := src tests

.PHONY: help install lint format typecheck arch test test-integration check docs-check clean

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

test-integration: ## Integration tests (need Docker)
	uv run pytest -m integration

check: lint typecheck arch test ## Everything CI runs

docs-check: ## Parse every Mermaid UML diagram in docs/ (needs Node 20+)
	cd tools/mermaid-check && npm ci --silent
	node tools/mermaid-check/check.mjs $$(grep -rl '```mermaid' docs README.md)

clean: ## Remove caches
	rm -rf .mypy_cache .pytest_cache .ruff_cache .coverage htmlcov
