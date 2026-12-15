# IncidentPilot

Multi-agent incident responder: when a production alert fires, IncidentPilot returns an
evidence-backed root-cause report and a sandbox-tested fix proposal.

**Product goal:** median diagnosis under 60 seconds, measured on a benchmark of 50+ injected incidents.

## Quick start

Needs Python 3.12 and [uv](https://docs.astral.sh/uv/).

```bash
make install        # uv sync --locked + pre-commit hooks
cp .env.example .env  # then add your GROQ_API_KEY locally; .env is git-ignored
make check          # ruff, mypy --strict, import boundaries, pytest + coverage gate
```

Run `make help` for every target.

## Run the demo

Needs Docker with Compose v2.

```bash
make up          # demo services + Prometheus, Loki, Alertmanager, Grafana (http://localhost:3000)
make demo-load   # steady traffic
curl -X POST localhost:8082/inject-fault -H 'content-type: application/json' \
  -d '{"type":"error_rate","params":{"rate":0.3}}'
make down
```

## Layout (hexagonal / ports and adapters)

```
src/incidentpilot/
  domain/          pure business rules and Pydantic models; imports nothing outward
    ports/         Protocols the domain needs (Clock, IncidentRepository, ...)
  adapters/        implementations of ports (in-memory, Postgres, Groq, HTTP, ...)
  agents/          investigation agents; use the world only through ports
  api/             FastAPI driving adapter
  bootstrap.py     composition root: the only place adapters are wired to ports
  config.py        settings from environment variables only
tests/unit/        fast tests with fakes; no network, no LLM
```

`make arch` runs [import-linter](https://import-linter.readthedocs.io/) so a change that makes
the domain depend on an adapter fails CI.

## Quality gates

| Gate | Tool | Where |
| --- | --- | --- |
| Lint and format | ruff | pre-commit, CI |
| Types | mypy --strict | pre-commit, CI |
| Architecture boundaries | import-linter | CI |
| Tests | pytest, domain coverage at or above 85% | CI |
| Secrets | `.env` git-ignored, pre-commit blocks `.env` and private keys | pre-commit |

CI (`.github/workflows/ci.yml`) runs `make check` on every pull request and on pushes to `main`.

## Documentation

- [CLAUDE.md](CLAUDE.md): the rules every change follows
- [CONTRIBUTING.md](CONTRIBUTING.md): branch, commit, PR and merge flow
- [Requirements](docs/requirements.md): numbered functional and non-functional requirements
- [Architecture decisions](docs/adr/): ADR-0001 hexagonal, ADR-0002 stack, ADR-0003 tooling, ADR-0004 demo faults, ADR-0005 observability, ADR-0006 benchmark
- [UML diagrams](docs/architecture/README.md): context, components, class, state, sequence
- [Demo system](demo/README.md): the four services IncidentPilot diagnoses, and how to break them
- [Observability](observability/README.md): Prometheus, Loki, Alertmanager and Grafana for the demo
- [Benchmark](benchmark/README.md): 10 fault scenarios with ground truth, and the runner that replays them
- [Standup log](docs/standup.md)
