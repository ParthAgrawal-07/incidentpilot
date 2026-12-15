# CLAUDE.md: rules for every change in IncidentPilot

Read this before any story. Every story prompt says "follow CLAUDE.md".

## Architecture
- Hexagonal (ports and adapters). `src/incidentpilot/domain` holds pure business rules and
  Pydantic models and imports nothing from `adapters`, `api`, `agents` or `bootstrap`.
- The domain talks to the outside world only through `typing.Protocol` ports in `domain/ports`.
- Adapters implement ports. Agents depend on ports, never on concrete adapters.
- Wiring happens only in `src/incidentpilot/bootstrap.py`.
- Every message between agents is a Pydantic model. No free-text parsing.
- `make arch` (import-linter) enforces these boundaries in CI.

## Code
- Python 3.12, type hints everywhere, `mypy --strict` passes, ruff passes.
- Small functions, one responsibility per module. No global state.
- Config only from environment variables (pydantic-settings). Secrets never in code or logs;
  use `SecretStr`. The Groq key lives only in the local, git-ignored `.env`.

## Tests
- pytest. Unit tests use FakeLLM and in-memory adapters; they never call Groq or the network.
- Integration tests use Testcontainers and are marked `@pytest.mark.integration`.
- Live LLM tests are marked `@pytest.mark.live` and only run in the nightly workflow.
- Coverage of `src/incidentpilot/domain` stays at or above 85% (`make test` enforces it).

## Process
- One story per branch: `ip-<n>-<slug>`. Conventional commits (`feat:`, `fix:`, `test:`, `docs:`,
  `refactor:`, `build:`, `ci:`).
- Start by replying with a short plan and wait for approval.
- Any significant design choice gets an ADR in `docs/adr/NNNN-title.md` (context, decision,
  alternatives, consequences). Copy `docs/adr/0000-template.md`.
- Keep the UML diagrams in `docs/architecture/` true: update them in the same PR that changes
  the structure they show.
- Finish by opening a PR that uses `.github/pull_request_template.md`, closes the issue, and lists
  how each acceptance criterion is met.
- Never weaken or skip a test to make CI pass.
- No AI co-author or attribution lines in commits or PR descriptions.

## Definition of done
All acceptance criteria met; unit tests added and passing; `make check` green in CI; ADR written
if a design choice was made; README or docs updated if behaviour changed; PR reviewed by Parth
and merged.
