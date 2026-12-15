# ADR-0001: Hexagonal architecture (ports and adapters)

- **Status:** accepted
- **Date:** 2026-12-15
- **Story:** IP-2

## Context
IncidentPilot mixes fast-moving pieces (LLM providers, agent frameworks, observability backends,
tool protocols) with rules that should stay stable (incident lifecycle, what counts as evidence,
how a report is judged). We need to:
- unit-test the reasoning without calling an LLM or a network (NFR-8, CLAUDE.md test rules);
- swap the LLM provider or the orchestrator without rewriting the domain (ADR-0002);
- keep the code explainable line by line in a review or an interview.

## Decision
Use a hexagonal architecture.
- `domain/` holds Pydantic models, the incident state machine and use cases. It imports nothing
  from outer layers.
- `domain/ports/` declares `typing.Protocol` interfaces (LLM, tools, repositories, clock).
- `adapters/` implement ports (Groq, Postgres, Redis, Prometheus, Loki, in-memory fakes).
- `agents/` contain investigation logic and depend only on ports.
- `api/` is a driving adapter (FastAPI).
- `bootstrap.py` is the single composition root that chooses adapters.
- import-linter contracts in `pyproject.toml` enforce the dependency direction in CI (`make arch`).

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| Layered MVC (routes, services, models) | Familiar, less ceremony | Services end up importing SDKs directly; hard to fake the LLM | Testability is the main requirement |
| Framework-first (put everything in LangGraph nodes) | Fast start | Domain rules live inside framework callbacks; switching framework means a rewrite | We want to compare our orchestrator with LangGraph (ADR-0002), so the domain must not depend on either |
| Clean architecture with separate entities and use-case packages | Stricter | More layers than a project this size needs | Hexagonal gives the same dependency rule with fewer folders |

## Consequences
- Every new external system needs a port and at least one fake adapter; slightly more code.
- Unit tests stay fast and offline; integration tests cover the real adapters.
- Wiring mistakes surface in one file (`bootstrap.py`).
- Boundary violations fail CI instead of relying on review.
