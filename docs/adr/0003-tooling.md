# ADR-0003: Developer tooling and quality gates

- **Status:** accepted
- **Date:** 2026-12-15
- **Story:** IP-1 (recorded in IP-2)

## Context
Every story ends as a reviewed PR, and CI must catch what a solo reviewer can miss (NFR-8).
Tools must be fast enough to run on every commit.

## Decision
- **uv** for Python, dependencies and the lock file (`uv.lock` committed; CI uses `uv sync --locked`).
- **ruff** for linting and formatting, with bugbear, bandit (security) and pytest rules on.
- **mypy --strict** with the Pydantic plugin.
- **pytest** with markers `integration` and `live`, which are skipped by default.
- **import-linter** to enforce ADR-0001's dependency rule.
- **pre-commit** hooks that call the same locked tool versions through `uv run`, plus checks that
  block `.env` files and private keys.
- **make** as the single entry point: CI runs exactly `make check`.

## Alternatives considered
| Option | Why not |
| --- | --- |
| Poetry | Slower resolver and installs; uv covers the same features |
| black + isort + flake8 | Three tools where ruff is one, and slower |
| pyright | Good, but mypy's Pydantic plugin is mature and the playbook names mypy |
| Review-only boundary checks | Easy to miss; import-linter makes them a failing test |

## Consequences
- Contributors need uv installed.
- Strict typing slows the first draft of a module but catches agent-message mismatches early.
