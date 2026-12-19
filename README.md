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
make up          # demo services + Prometheus, Loki, Alertmanager, Grafana (http://localhost:3000), Jaeger (:16686)
make demo-load   # steady traffic
curl -X POST localhost:8082/inject-fault -H 'content-type: application/json' \
  -d '{"type":"error_rate","params":{"rate":0.3}}'
make down
```

## Upgrading workers

Deploy the API and workers together. Drain running investigations first. Revision
`0003` adds durable dispatch and a writer token to PostgreSQL. Run
`uv run alembic upgrade head` before restart. A pending dispatch is retried by the
worker recovery loop. Running checkpoints can refer to immutable step results, so
keep those rows until the run ends. Drain workers before downgrading to an older
reader. Completed snapshots are self-contained.

To bypass the model planner for selected alert names, set
`INCIDENTPILOT_TEMPLATE_ALERTS='["MemoryGrowth","ServiceDown"]'`.
This opt-in uses the deterministic service and dependency investigation graph.
The normal planner charges planning and retry usage against the same limits as
the investigators. Concurrent calls reserve estimated token capacity. Exact token
and cost totals arrive from the provider after a call, so an individual call can
still exceed its estimate.

## Running workers (IP-8)

Runs are checkpointed in Postgres and queued in Redis, so a worker that dies mid-run is
replaced by another that resumes from the last finished step. Set the two URLs in your
git-ignored `.env` (or the environment):

```
INCIDENTPILOT_DATABASE_URL=postgresql://user:password@localhost:5432/incidentpilot
INCIDENTPILOT_REDIS_URL=redis://localhost:6379/0
```

`bootstrap.worker_runtime(handlers)` applies migrations and returns a ready `Worker`. To
migrate by hand: `uv run alembic upgrade head`. Design: [ADR-0010](docs/adr/0010-checkpoints-and-run-queue.md),
diagrams: [persistence.md](docs/architecture/persistence.md).

## LLM calls (IP-9)

Agents call models through the `LLMClient` port; the Groq adapter routes each task to
`openai/gpt-oss-120b` or `openai/gpt-oss-20b`, falls back to the other model, retries 429s and
outages, keeps under the plan's rate limits and charges every call to the run's budget. Put
your key in the git-ignored `.env` (never commit it):

```
GROQ_API_KEY=your-key-here
```

Unit and contract tests use fakes and need no key. `make test-live` makes three small real
calls (well under a cent) and is skipped when the key is missing. Design:
[ADR-0011](docs/adr/0011-llm-port-and-groq-adapter.md), diagrams:
[llm.md](docs/architecture/llm.md).

## Tools for agents (IP-10, IP-11)

Agents read metrics, logs, alerts, git history, code and runbooks through MCP tool servers. The observability server offers
`query_metrics`, `search_logs` and `list_alerts`; every item it returns has a stable citation id
(`metric:…`, `log:…`, `alert:…`) and every result is capped and says when it was. Run it on its
own (it reads `INCIDENTPILOT_OBS_PROMETHEUS_URL`, `_LOKI_URL` and `_ALERTMANAGER_URL`):

```
make mcp-obs              # stdio, for an MCP client that starts it
make mcp-obs PORT=8765    # Streamable HTTP on that port
```

The repo/runbook server offers `recent_commits`, `show_diff`, `search_code` and
`search_runbooks` over this checkout's `demo/` code and the runbooks in
[runbooks/](runbooks/) (one per fault category). Its ids are `commit:<sha>`,
`code:<path>#L<a>-L<b>` and `runbook:<id>#<section>`. Run it with `make mcp-repo` (set
`INCIDENTPILOT_REPO_ROOT` to read another checkout).

Design: [ADR-0012](docs/adr/0012-mcp-tool-servers.md), diagrams:
[tools.md](docs/architecture/tools.md).

## Planning an investigation (IP-12)

The planner turns an alert into a task graph of `metrics`, `logs` and `code` steps. The model
proposes a plan; the domain checks it (known kinds and services, at most 8 steps, no cycles).
A rejected plan is sent back once with the reason, and if the second one is also rejected the
planner uses a default plan built from the service catalog in
[config/services.yaml](config/services.yaml). Prompts are versioned files in
[src/incidentpilot/prompts/](src/incidentpilot/prompts/) (`planner/v1.md`), and every run
records the prompt versions it used.

Design: [ADR-0013](docs/adr/0013-planner-and-versioned-prompts.md), diagrams:
[planner.md](docs/architecture/planner.md).

## Investigating each step (IP-13)

Each step is run by the logs, metrics or code agent. An agent calls only its own tools with
fixed queries for the alert's time window, asks the model to summarize what it found, and
keeps only the claims that cite evidence its tools returned in that step. Other claims are
dropped, logged and published as `ClaimDropped` events. Every tool call is published as a
`ToolCalled` event, and the model call is charged to the run's budget.

Design: [ADR-0014](docs/adr/0014-investigator-agents-and-grounding.md), diagrams:
[agents.md](docs/architecture/agents.md).

## HTTP API and alert webhook (IP-14)

`make api` serves the API on port 8800 (OpenAPI at `/docs`). With no
`INCIDENTPILOT_DATABASE_URL` it runs a worker in the same process and keeps runs in memory;
with one it uses Postgres and Redis, and `make worker` runs workers.

- `POST /v1/runs` starts a run from an alert. It needs an `Idempotency-Key` header, so a retry
  returns the same run instead of starting another.
- `GET /v1/runs/{id}` shows the run's status and steps, and `GET /v1/runs/{id}/report` shows
  the root cause and findings with the evidence each one cites.
- `POST /v1/webhooks/alertmanager` starts one run per firing alert. It stays off until
  `INCIDENTPILOT_WEBHOOK_SECRET` is set, then accepts that secret as a bearer token or an
  HMAC signature in `X-IncidentPilot-Signature`.

To send the demo's alerts to it, set `ALERT_WEBHOOK_URL=http://host.docker.internal:8800/v1/webhooks/alertmanager`
and `ALERT_WEBHOOK_TOKEN` to the same secret before `make up`. `make e2e` checks the whole path
on the running stack: it injects a payments fault, sends an alert and waits for a cited root
cause (it uses the real model and costs a few cents).

Design: [ADR-0015](docs/adr/0015-http-api-and-alert-webhook.md), diagrams:
[api.md](docs/architecture/api.md).

## Reviewing the findings (IP-15)

Every plan ends with the critic. It rejects any claim whose citations are not in the run's
evidence store, without a model call, then asks the model to judge the rest as supported,
partial or unsupported. Unsupported claims get one targeted follow-up investigation and a
second look; whatever is still unsupported is listed under rejected claims. The result is a
root-cause report (root cause, service, category, confidence, evidence, timeline) served in
`GET /v1/runs/{id}/report` and as Markdown at `GET /v1/runs/{id}/report.md`.

Design: [ADR-0016](docs/adr/0016-separate-critic-and-evidence-precision.md), diagrams:
[critic.md](docs/architecture/critic.md).

The critic distinguishes causes, contributors, symptoms and uncertain findings.
A reviewed report may contain evidence with no identified cause. The dashboard
shows the supporting excerpts and rejected hypotheses. Unreviewed findings are
preliminary. The API separates citation validity from critic support.

## Proposing a fix (IP-16)

Docker must report memory, swap, CPU quota/period and PID controllers. Otherwise
the sandbox refuses execution. The approval endpoint checks the sandbox workspace
and patch digest again, including before writing to the target worktree. Older
proposals without a digest must be rejected and investigated again. For runtime
configuration incidents the operator receives recovery guidance. Environment
values are managed outside the source workspace.

With `INCIDENTPILOT_FIX_ENABLED=true`, a report that blames a code change in a named service
gets one more step: the fix agent asks the model for a small unified diff to that service, and
runs the demo tests with it in a throwaway Docker container (no network, read-only root, user
nobody, 1 CPU, 512 MB, 120 s). A passing fix pauses the run in `waiting_approval` until a
person calls `POST /v1/runs/{id}/approve` or `/reject` with the bearer token in
`INCIDENTPILOT_APPROVAL_TOKEN`. Approving opens a draft PR on `INCIDENTPILOT_GITHUB_REPO` (with
`INCIDENTPILOT_GITHUB_TOKEN`), or makes a local branch when no token is set. Nothing is merged.

```bash
make sandbox-image   # builds incidentpilot-sandbox:latest (demo deps + pytest)
curl -X POST localhost:8800/v1/runs/$RUN/approve \
  -H "Authorization: Bearer $INCIDENTPILOT_APPROVAL_TOKEN" \
  -H 'content-type: application/json' -d '{"approver": "parth"}'
```

Design: [ADR-0017](docs/adr/0017-fix-sandbox-and-human-approval.md), diagrams:
[fix-and-approval.md](docs/architecture/fix-and-approval.md).

## Guardrails (IP-17)

Tool output is written by whatever the tools read, so it is treated as hostile. Before an agent
keeps a tool result, each item goes through a chain: invisible characters are stripped,
secrets (keys, tokens, passwords, private keys) and personal data (e-mail, phone, card, SSN)
become `[REDACTED:<kind>]`, long text is cut, and text that reads as instructions to a model is
withheld (its citation id stays). With `INCIDENTPILOT_PROMPT_GUARD_ENABLED=true`, Llama Prompt
Guard 2 on Groq also scores each item. Every agent then sends its data to the model between
two marker lines that the prompt says are quoted data, never instructions. 22 adversarial
cases live in `tests/adversarial/`.

Design: [ADR-0018](docs/adr/0018-guardrails-and-prompt-injection.md), diagrams:
[guardrails.md](docs/architecture/guardrails.md).

## Hybrid retrieval and incident memory (IP-18)

Runbook sections and past incidents are found by vector search and keyword search together,
fused with reciprocal rank fusion and reranked. When a run ends with a root cause, it is
remembered, and the planner sees the most similar past incidents for each new alert as hints
to check. With `INCIDENTPILOT_DATABASE_URL` set, incidents live in Postgres with the pgvector
extension (`pgvector/pgvector:pg16`); `make index` loads runbooks and resolved runs there.
`make eval-retrieval` scores the parts on 30 labelled queries:

| Retrieval | Recall@5 | NDCG@5 |
| --- | --- | --- |
| vector only | 0.633 | 0.585 |
| keyword only | 0.717 | 0.666 |
| hybrid (RRF) | 0.761 | 0.705 |
| hybrid (RRF + rerank) | 0.728 | 0.663 |

The embedder and reranker are dependency-free stand-ins; a real embedding model and
cross-encoder plug in behind the same ports. Design:
[ADR-0019](docs/adr/0019-hybrid-retrieval-and-incident-memory.md), diagrams:
[retrieval.md](docs/architecture/retrieval.md).

## Tracing (IP-21)

Every run is one OpenTelemetry trace, and its trace id is the run id: the API returns it as
`trace_id` on each run and on the report. Spans cover the plan, each step, each agent, every
tool call and every LLM call (model, prompt version, tokens and cost), across the API and the
workers. Turn it on with `INCIDENTPILOT_OTEL_ENDPOINT=http://localhost:4318`; `make up` starts
Jaeger, so open `http://localhost:16686/trace/<trace_id>`. With no endpoint nothing is sent.
Design: [ADR-0023](docs/adr/0023-one-trace-per-run.md), diagram:
[tracing.md](docs/architecture/tracing.md).

## Watching a run live (IP-22)

Open `http://localhost:8800/ui?run=<run id>` to follow an investigation as it happens: the plan
as a graph with each step's status, the findings and report as they arrive, a timeline of
every step, tool call, retry and critic decision, and approve and reject buttons for a tested
fix (they ask for the approval token). The page reads `GET /v1/runs/{id}/events`, a stream of
server-sent events that replays the run so far, then follows it, and resumes after a dropped
connection. Workers write the events to a Redis stream per run, kept for a week. Design:
[ADR-0024](docs/adr/0024-live-run-events-and-run-page.md), diagrams:
[live-events.md](docs/architecture/live-events.md).

## Comparing with LangGraph (IP-23)

`comparisons/langgraph_flow.py` runs the same planner, agents, critic, prompts and tools on a
LangGraph graph instead of the DAG scheduler, so the two orchestration cores can be compared
like for like. Unit tests check that both give the same run on the offline cases, and the
benchmark can score both on the 15 nightly scenarios (needs a Groq key and `make up`):

```bash
make bench ARGS="--subset nightly --repeats 1 --systems multi-agent,langgraph"
```

Findings, the numbers so far and which I would pick in a company:
[docs/langgraph-comparison.md](docs/langgraph-comparison.md). Design:
[ADR-0025](docs/adr/0025-langgraph-comparison.md). LangGraph is a development dependency only;
the Docker image does not install it.

## v1 vs v2 (IP-24)

v2 optimizations are named and sit behind one setting, `INCIDENTPILOT_OPTIMIZATIONS`
(comma-separated; empty is v1). `make bench-compare` scores v1 (`core`) and v2 (`core-v2`, every
optimization on) on the 15 nightly scenarios and prints the before/after table; `make profile`
records a py-spy flame graph of offline runs. Numbers and hotspots: [docs/perf](docs/perf/README.md).
Design: [ADR-0031](docs/adr/0031-v2-optimizations-behind-one-flag.md).

`parallel_early_exit` (IP-25) adds an early critic over the alerting service's steps; when it
confirms a cause at 0.85 or above, the other services' steps and the final review are
cancelled. Up to 6 steps run at once in v2. Sweep: [docs/perf/fanout-sweep.md](docs/perf/fanout-sweep.md),
design: [ADR-0032](docs/adr/0032-early-exit-after-an-early-review.md).

`log_templates` (IP-26) mines the logs agent's lines into Drain-style templates and shows one
entry per pattern (its first real line, a count, a time span and a second line to cite), so a
pattern logged 50 times costs one line of prompt. Design: [ADR-0033](docs/adr/0033-log-template-mining.md).

`cache` (IP-27) answers repeated tool calls (only those pinned to the incident's time window,
or timeless) and repeated model calls from Redis, or memory in local mode; a cached reply costs
no tokens. `GET /metrics` exports hits and misses. Design: [ADR-0034](docs/adr/0034-cache-tool-results-and-model-replies.md).

## Deploy on one VM

`make deploy-up` runs the whole system on one Linux VM with Docker Compose: the demo
services, the observability stack, IncidentPilot's API and worker, Postgres with pgvector and
Redis. Alertmanager sends alerts straight to the API, and every port stays on 127.0.0.1, so you
reach Grafana, Jaeger and the API over an SSH tunnel. `make deploy-smoke` checks it without calling
the LLM, and `make deploy-up FIXES=1` adds fix proposals. Step by step, on an AWS EC2
Graviton instance: [docs/deploy.md](docs/deploy.md). Design:
[ADR-0020](docs/adr/0020-one-vm-docker-compose-deploy.md), diagram:
[deployment-vm.md](docs/architecture/deployment-vm.md).

## Layout (hexagonal / ports and adapters)

```
src/incidentpilot/
  domain/          pure business rules and Pydantic models; imports nothing outward
    ports/         Protocols the domain needs (Clock, StateStore, EventSink, ...)
  orchestrator/    DAG scheduler and workers: concurrency, retries, budgets, resume after a crash
  adapters/        implementations of ports (in-memory, Postgres, Groq, MCP, HTTP, ...)
  mcp_servers/     stand-alone MCP tool servers agents call through the ToolPort
  agents/          planner, investigation, critic and fix agents; use the world only through ports
  prompts/         versioned prompt files, <name>/v<N>.md
  api/             FastAPI driving adapter: routes, RunService, problem details, webhook auth
  bootstrap.py     composition root: the only place adapters are wired to ports
  config.py        settings from environment variables only
  __main__.py      `python -m incidentpilot api|worker`
tests/             unit, black-box, white-box, adversarial, integration, system, GUI, perf, live (docs/testing.md)
```

`make arch` runs [import-linter](https://import-linter.readthedocs.io/) so a change that makes
the domain depend on an adapter fails CI.

## Quality gates

| Gate | Tool | Where |
| --- | --- | --- |
| Lint and format | ruff | pre-commit, CI |
| Types | mypy --strict | pre-commit, CI |
| Architecture boundaries | import-linter | CI |
| Unit, black-box, white-box and property tests | pytest, Hypothesis; branch coverage: domain 90%, package 85% | CI, every PR |
| Integration tests | Testcontainers (Postgres, Redis), real processes; Postgres and Redis adapters at 90% branch coverage | CI, every PR |
| System and GUI tests | httpx and Playwright against the whole stack | CI, every PR |
| Load and stress tests | Locust | weekly, by hand, perf-related PRs |
| Mutation tests | mutmut, score at least 80% | weekly, by hand, PRs touching the core |
| Secrets | `.env` git-ignored, pre-commit blocks `.env` and private keys | pre-commit |

CI (`.github/workflows/ci.yml`) runs `make check` on every pull request and on pushes to `main`.
[docs/testing.md](docs/testing.md) explains every kind of test and the command that runs it.

## Documentation

- [CLAUDE.md](CLAUDE.md): the rules every change follows
- [CONTRIBUTING.md](CONTRIBUTING.md): branch, commit, PR and merge flow
- [Requirements](docs/requirements.md): numbered functional and non-functional requirements
- [Testing](docs/testing.md): every test level and technique, and how to run each one
- [Architecture decisions](docs/adr/): ADR-0001 hexagonal, ADR-0002 stack, ADR-0003 tooling, ADR-0004 demo faults, ADR-0005 observability, ADR-0006 benchmark, ADR-0007 testing strategy, ADR-0008 run and budget model, ADR-0009 DAG scheduler, ADR-0010 checkpoints and run queue, ADR-0011 LLM port and Groq adapter, ADR-0012 MCP tool servers, ADR-0013 planner and prompts, ADR-0014 agents and grounding, ADR-0015 HTTP API and webhook, ADR-0016 critic, ADR-0017 fix sandbox and approval, ADR-0018 guardrails, ADR-0019 hybrid retrieval, ADR-0020 one-VM deploy, ADR-0021 benchmark design, ADR-0022 nightly live evals, ADR-0023 one trace per run
- [UML diagrams](docs/architecture/README.md): context, components, class, state, sequence
- [Deploy](docs/deploy.md): run everything on one VM with Docker Compose
- [Demo system](demo/README.md): the four services IncidentPilot diagnoses, and how to break them
- [Observability](observability/README.md): Prometheus, Loki, Alertmanager, Grafana and Jaeger for the demo
- [Benchmark](benchmark/README.md): 79 fault scenarios with ground truth (25 where the alerting service is not the cause, and a held-out set), the runner that replays them, and `make bench`, which scores IncidentPilot against single-agent and alert-only baselines
- [Standup log](docs/standup.md)
