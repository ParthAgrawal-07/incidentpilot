# ADR-0007: Testing strategy and tools for every test level

- **Status:** accepted
- **Date:** 2026-12-15
- **Story:** testing framework (before IP-6)

## Context
Sprint 2 builds the orchestrator: concurrency, retries, budgets, checkpointing and an LLM
adapter. Bugs there are timing-dependent and expensive to find later. The requirements also
make claims that only some kinds of test can check: resilience (NFR-10), latency (NFR-1),
footprint (NFR-6), quality (NFR-8). We need one framework that covers unit, integration,
system, GUI, black-box, white-box, mutation, load and stress testing, runs the cheap parts on
every commit and keeps the expensive parts affordable on GitHub's free Actions minutes.

## Decision
- **pytest stays the single runner** for every level. Folders decide the level
  (`tests/conftest.py` adds markers), so `pytest -m <level>` selects a whole level and a plain
  `pytest` runs only fast offline tests.
- **Black-box and white-box are design techniques, not levels.** They have their own folders
  and markers so a reviewer can see which tests come from the spec and which from the code.
- **Hypothesis** for property-based tests, with `dev`, `ci` and `mutation` profiles.
- **pytest-asyncio** (auto mode) and **pytest-timeout** for the async orchestrator.
- **coverage.py branch coverage** as the white-box measure: domain at least 90%, whole package
  at least 85%, enforced by `make test`.
- **Testcontainers** for integration tests against real Postgres and Redis.
- **System tests** in pytest with httpx against the `make up` stack.
- **Playwright** (pytest-playwright) for GUI tests, with page objects.
- **Locust** for load and stress tests, run as a subprocess and judged by pytest from its
  CSV output, so thresholds live in code review like any other assertion.
- **mutmut 3** for mutation testing of the core, with an 80% score gate
  (`tools/mutation_score.py`).
- **CI split by cost:** `make check` (fast tests and gates) and integration on every PR;
  system and GUI tests share the full-stack job that already starts the stack; load, stress
  and mutation run weekly, by hand, and on PRs that touch what they test.
- Extra tools go in their own dependency groups (`perf`, `gui`, `mutation`) so `uv sync` and
  the default CI job stay small.

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| k6 or JMeter for load | Fast load generators, good reports | Another language (JS or XML) and runtime | Locust is Python, so the traffic model reuses our knowledge and tools |
| Selenium for GUI | Widely known | Slower, flakier waits, no built-in tracing | Playwright auto-waits and records traces of failures |
| Cosmic Ray for mutation | Distributed runs | More setup (sessions, config) | mutmut 3 is one command and fast enough for our core |
| Separate tox or nox sessions per level | Isolated envs | A second entry point beside make | `make` is already the single entry point (ADR-0003) |
| All levels on every PR | Maximum safety | Load, stress and mutation would cost ~15 extra minutes per PR on a 2000-minute free plan | Scheduled plus path-filtered runs catch regressions within a week at a fraction of the cost |

## Consequences
- Every new behaviour needs a decision about which level tests it; `docs/testing.md` has the
  guide.
- PR CI time grows by a few minutes (Chromium install and system/GUI tests in the full-stack
  job).
- A performance or mutation regression can reach `main` and be caught by the weekly run; the
  path filters keep the common cases on the PR itself.
- Contributors need Docker for integration, system, GUI and performance tests.
