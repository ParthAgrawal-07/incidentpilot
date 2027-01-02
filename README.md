# IncidentPilot

When a production alert fires, an on-call engineer spends the first half hour opening
dashboards, grepping logs and reading recent commits to find out what broke. IncidentPilot does
that first half hour. It turns the alert into an investigation plan, runs logs, metrics and code
agents in parallel against the real observability stack, has a separate critic reject every
claim that is not backed by evidence, and returns a ranked root-cause report in which every
sentence cites a log line, a metric series or a commit. For a code change it also proposes a
fix, tests it in a locked-down sandbox and waits for a person to approve it. It is measured on
a benchmark of 79 injected incidents with known causes.

<!-- 30-second demo GIF: docs/media/demo.gif (shot list in docs/demo-script.md) -->

## Architecture

**System context (C4 level 1).** Who uses IncidentPilot and what it talks to.

```mermaid
flowchart LR
    oncall["On-call engineer<br/>[person]"]
    alertmanager["Alertmanager<br/>[external system]<br/>fires alerts"]
    ip["IncidentPilot<br/>[software system]<br/>investigates alerts, reports<br/>the cause, proposes fixes"]
    obs["Prometheus and Loki<br/>[external systems]<br/>metrics and logs"]
    git["Git repository and runbooks<br/>[external systems]"]
    groq["Groq<br/>[external system]<br/>LLM inference"]
    gh["GitHub<br/>[external system]<br/>draft PRs for approved fixes"]
    alertmanager -- "webhook" --> ip
    oncall -- "reads reports, approves fixes<br/>(HTTP, run page)" --> ip
    ip -- "PromQL, LogQL" --> obs
    ip -- "commits, diffs, runbooks" --> git
    ip -- "chat completions" --> groq
    ip -- "approved fix" --> gh
```

**Containers (C4 level 2).** What runs, and where state lives.

```mermaid
flowchart LR
    subgraph ip[IncidentPilot]
        api["API<br/>[FastAPI]<br/>runs, reports, approvals,<br/>run page, /metrics"]
        worker["Worker<br/>[Python, asyncio]<br/>planner, agents, critic,<br/>DAG scheduler"]
        obsmcp["Observability tools<br/>[MCP server]"]
        repomcp["Repo and runbook tools<br/>[MCP server]"]
        pg[("Postgres + pgvector<br/>runs, checkpoints,<br/>incident memory")]
        redis[("Redis<br/>run queue, events,<br/>idempotency, cache")]
        sandbox["Fix sandbox<br/>[Docker, no network]"]
    end
    alertmanager[Alertmanager] --> api
    api -- "enqueue run" --> redis
    worker -- "claim run, lease" --> redis
    worker -- "checkpoints" --> pg
    api -- "read runs" --> pg
    worker -- "tool calls" --> obsmcp
    worker -- "tool calls" --> repomcp
    worker -- "test patch" --> sandbox
    worker -- "LLM calls" --> groq[Groq]
    obsmcp --> prom[Prometheus, Loki]
    worker -. "one trace per run" .-> jaeger[Jaeger]
```

Hexagonal inside: the domain imports nothing outward, adapters implement ports, and
import-linter fails CI on any shortcut ([ADR-0001](docs/adr/0001-hexagonal-architecture.md)).
Every UML diagram (class, state, sequence) is in [docs/architecture](docs/architecture/README.md).

## How a run works

1. **Alert in.** Alertmanager's webhook (or `POST /v1/runs`) creates a run once per alert, even
   when it is delivered twice.
2. **Plan.** The planner turns the alert and the service catalog into a validated DAG of steps:
   logs, metrics and code for the alerting service and the services it calls.
3. **Investigate in parallel.** A worker claims the run and the DAG scheduler runs the steps
   with retries, timeouts, a token, cost and time budget, and a checkpoint after every change,
   so a crashed worker resumes where it stopped.
4. **Ground.** Each agent sees screened, quoted tool output and must cite evidence ids; a claim
   citing anything it was not shown is dropped before it becomes a finding.
5. **Review.** A separate critic judges every finding against its evidence, sends weak ones for
   one targeted follow-up, and ranks the survivors by causal evidence.
6. **Fix and approve.** For a code change, the fix agent writes a patch, runs the tests in a
   network-less container and waits; only a person with the approval token can turn it into a
   draft PR.

## Results

Every number below names the command that produces it. Where the live model has not produced a
number on the current code yet, the table says so instead of estimating one.

**Benchmark** (`make bench`, 79 scenarios, 3 repeats, temperature 0). Interim: 10 nightly
scenarios on the code before the review fixes, one repeat, Groq free tier
([docs/langgraph-comparison.md](docs/langgraph-comparison.md)):

| Metric | IncidentPilot (DAG scheduler) | Same agents on LangGraph |
| --- | ---: | ---: |
| Top-1 / top-3 service accuracy | 70% / 100% | 60% / 100% |
| Top-1 / top-3 root-cause accuracy | 30% / 60% | 30% / 60% |
| Median (p95) time per diagnosis | 84.9 s (388.8 s) | 152.0 s (271.4 s) |
| Tokens and cost per diagnosis | 24,251, $0.0065 | 24,390, $0.0064 |

**Offline, all 79 scenarios** (`make bench-offline`, 3 repeats, seconds, no stack or model;
[ADR-0043](docs/adr/0043-telemetry-checks-the-diagnosis.md)). The run's metrics, logs and
commits are simulated from how the demo behaves, so this scores the deterministic part of the
diagnosis (signals, causes versus symptoms, ranking, calibration, abstaining), not the model:

| Metric | Alert-only rule | Telemetry alone | Report before | Report after |
| --- | ---: | ---: | ---: | ---: |
| Top-1 / top-3 service accuracy | 68.4% / 68.4% | 94.9% / 95.8% | 64.6% / 76.8% | 95.4% / 97.0% |
| Top-1 / top-3 root-cause accuracy | 44.3% / 67.1% | 95.8% / 96.6% | 45.1% / 51.9% | 94.5% / 96.2% |
| No root cause named | 0% | 3.4% | 22.8% | 2.5% |
| Brier score of the named cause (lower is better) | n/a | 0.041 | 0.286 | 0.046 |

"Report before" and "after" build the critic's report from the same synthetic investigator
claims (a stated noise model that often names the wrong kind of fault or a symptom), with the
telemetry check off and on. The live table above is the one that counts; it needs a new
`make bench` run with a Groq key.

**Single vs multi-agent** (`make bench ARGS="--systems multi-agent,single-agent,alert-only"`):
not run on the current code yet.

**v1 vs v2** (`make bench-compare` gives the live table; not run yet). Offline, the real
pipeline with a scripted model and Groq's base-plan rate limits simulated
([docs/perf](docs/perf/README.md)):

| Five-step run | v1 | v2 |
| --- | ---: | ---: |
| Prompt tokens (estimated) | 14,733 | 5,644 (-62%) |
| Model calls | 7 | 5 |
| Time under base-plan limits, cause confirmed early | 52.4 s | 13.2 s (-75%) |
| The same run repeated (cache) | 53.2 s | 1.7 s |

**Retrieval** (`make eval-retrieval`, 30 labelled queries over runbooks and past incidents):

| Retrieval | Recall@5 | NDCG@5 |
| --- | ---: | ---: |
| Vector only | 0.633 | 0.585 |
| Keyword only (BM25) | 0.717 | 0.666 |
| Hybrid (reciprocal rank fusion) | **0.761** | **0.705** |
| Hybrid + rerank | 0.728 | 0.663 |

## Design decisions

| Decision | ADR |
| --- | --- |
| Hexagonal architecture, enforced by import-linter | [0001](docs/adr/0001-hexagonal-architecture.md) |
| Own async DAG scheduler with retries, timeouts, budgets and events | [0009](docs/adr/0009-dag-scheduler.md) |
| Checkpoints in Postgres, a leased run queue in Redis | [0010](docs/adr/0010-checkpoints-and-run-queue.md), [0030](docs/adr/0030-incremental-checkpoints-in-rows.md) |
| One LLM port; Groq with routing, fallback and client-side rate limits | [0011](docs/adr/0011-llm-port-and-groq-adapter.md) |
| Agents reach observability and code only through MCP tool servers | [0012](docs/adr/0012-mcp-tool-servers.md) |
| The planner proposes, the domain validates; prompts are versioned files | [0013](docs/adr/0013-planner-and-versioned-prompts.md) |
| Only grounded claims become findings; a separate critic reviews them | [0014](docs/adr/0014-investigator-agents-and-grounding.md), [0016](docs/adr/0016-separate-critic-and-evidence-precision.md) |
| Rank causes by causal evidence, the model's confidence last | [0028](docs/adr/0028-rank-root-causes-by-causal-evidence.md) |
| The run's own telemetry checks the cause, its category and its confidence | [0043](docs/adr/0043-telemetry-checks-the-diagnosis.md) |
| No follow-up round once the metrics confirm the cause; v2 on the VM | [0044](docs/adr/0044-fewer-rounds-once-the-cause-is-confirmed.md) |
| Compare the cause with past incidents; the report in plain words | [0045](docs/adr/0045-past-incidents-and-plain-words.md) |
| Fixes tested in a locked-down container; only a person approves | [0017](docs/adr/0017-fix-sandbox-and-human-approval.md), [0046](docs/adr/0046-sandbox-checks-what-docker-created.md) |
| Starting a run never waits for a model: the worker plans it first | [0051](docs/adr/0051-plan-in-the-worker.md) |
| Several workers and API processes: drain on stop, heartbeats, readiness | [0049](docs/adr/0049-several-workers-and-api-processes.md) |
| Named access keys with roles; an audit log of starts, decisions and refusals | [0048](docs/adr/0048-team-access-roles-and-audit-log.md) |
| Parts of the live server switched on and off without a restart | [0060](docs/adr/0060-feature-flags-in-postgres.md) |
| Errors grouped in Sentry, on its free plan and with nothing about people in them | [0062](docs/adr/0062-error-tracking-with-sentry.md) |
| The API ends live streams and puts the demo shop back before it stops | [0063](docs/adr/0063-the-api-stops-in-good-order.md) |
| A broken part of a page stays small, and pages back off while the server is down | [0064](docs/adr/0064-the-site-recovers-by-itself.md) |
| Ctrl+K, a tour of a report, and links to one observation | [0070](docs/adr/0070-a-palette-a-tour-and-drafts-in-the-tab.md) |
| Investigations that only the person who started them can read | [0071](docs/adr/0071-private-investigations.md) |
| People investigate their own incidents from logs and metrics they give | [0072](docs/adr/0072-investigate-your-own-incident.md) |
| Plans with a monthly limit, set by hand until people pay | [0073](docs/adr/0073-plans-and-monthly-limits.md) |
| Privacy, terms and contact pages that appear once approved | [0074](docs/adr/0074-legal-pages-only-once-approved.md) |
| The first investigation is free and needs no key | [0075](docs/adr/0075-the-first-investigation-is-free.md) |
| Critical alerts first, no question paid for twice, and old rows cleared away | [0069](docs/adr/0069-urgent-runs-first-and-a-daily-clean-up.md) |
| See where you are signed in, and sign a device out | [0068](docs/adr/0068-a-list-of-signed-in-devices.md) |
| An audit log that only grows and shows when someone changed it | [0067](docs/adr/0067-an-audit-log-that-shows-tampering.md) |
| The databases on a network of their own, with no way out to the internet | [0066](docs/adr/0066-a-closed-network-for-the-databases.md) |
| New runs are refused when too many wait, and failed runs can be started again | [0065](docs/adr/0065-refuse-early-and-keep-failed-runs.md) |
| Two-factor sign-in with an authenticator app | [0061](docs/adr/0061-two-factor-with-an-authenticator-app.md) |
| Row level security: the database itself keeps people's rows apart | [0059](docs/adr/0059-row-level-security-for-accounts.md) |
| Take investigations off your history, one or several, with Undo | [0058](docs/adr/0058-undo-instead-of-are-you-sure.md) |
| A light theme, short messages, and form errors at the field | [0057](docs/adr/0057-light-theme-toasts-and-errors-at-the-field.md) |
| Several API processes behind a load balancer on the VM | [0056](docs/adr/0056-several-api-processes-behind-a-load-balancer.md) |
| Daily Postgres backups, each one restored before it counts | [0055](docs/adr/0055-daily-tested-backups.md) |
| Long lists in pages, runs loaded in batches, Brotli for reports | [0054](docs/adr/0054-pages-batches-and-compression.md) |
| JSON logs, request spans and an alert on the API's p95 latency | [0053](docs/adr/0053-json-logs-and-request-latency.md) |
| Time limits on every call; circuit breakers for Groq and Cognito | [0052](docs/adr/0052-time-limits-and-circuit-breakers.md) |
| Production needs a key to start runs; every caller has a request limit | [0050](docs/adr/0050-closed-by-default-and-request-limits.md) |
| Finished runs announced in Slack and PagerDuty, with no raw evidence | [0047](docs/adr/0047-slack-and-pagerduty-notifications.md) |
| Tool output screened and quoted against prompt injection | [0018](docs/adr/0018-guardrails-and-prompt-injection.md) |
| Hybrid retrieval over runbooks and past incidents | [0019](docs/adr/0019-hybrid-retrieval-and-incident-memory.md) |
| Benchmark design, harder scenarios and a held-out fault type | [0021](docs/adr/0021-benchmark-design-and-limits.md), [0029](docs/adr/0029-harder-scenarios-and-a-held-out-set.md) |
| PR checks never call an LLM; live evals run nightly | [0022](docs/adr/0022-live-evals-run-nightly.md) |
| One OpenTelemetry trace per run; live events over SSE | [0023](docs/adr/0023-one-trace-per-run.md), [0024](docs/adr/0024-live-run-events-and-run-page.md) |
| The custom core compared with LangGraph | [0025](docs/adr/0025-langgraph-comparison.md) |
| v2: named optimizations behind one flag; early exit; log templates; caching | [0031](docs/adr/0031-v2-optimizations-behind-one-flag.md), [0032](docs/adr/0032-early-exit-after-an-early-review.md), [0033](docs/adr/0033-log-template-mining.md), [0034](docs/adr/0034-cache-tool-results-and-model-replies.md) |

They are all in [docs/adr](docs/adr/).

## Quick start

Needs Python 3.12, [uv](https://docs.astral.sh/uv/), Docker with Compose v2 and a free
[Groq](https://console.groq.com/) API key.

```bash
make install           # uv sync --locked + pre-commit hooks
cp .env.example .env   # add GROQ_API_KEY; .env is git-ignored
make check             # offline: lint, types, architecture boundaries, 1,700+ tests
make up                # docker compose up: demo services, Prometheus, Loki, Grafana, Jaeger
make e2e               # starts the API, injects a fault, sends the alert, prints the report
```

`make e2e` costs a few cents of Groq usage. To keep the API running, `make api` serves it on
:8800 with the run page at http://localhost:8800/ui; Grafana is at http://localhost:3000. Turn
v2 on with `INCIDENTPILOT_OPTIMIZATIONS=parallel_early_exit,log_templates,cache` in `.env`.
One-VM deploy: [docs/deploy.md](docs/deploy.md). Every feature, setting and command:
[docs/guide.md](docs/guide.md).

## Testing

| Level | What | Where it runs |
| --- | --- | --- |
| Unit, black-box, white-box, property | pytest with fakes and Hypothesis; branch coverage gates (domain 90%, package 85%) | every PR (`make check`) |
| Integration | Testcontainers Postgres and Redis, real processes | every PR |
| System and GUI | httpx and Playwright against the whole stack | every PR |
| Fault scenarios | each catalogued fault fires its alert | every PR |
| Mutation | mutmut on the core, score at least 80% | every PR |
| Live evals | DeepEval, RAGAS and red-team cases against Groq | nightly |
| Load and stress | Locust | by hand |

[docs/testing.md](docs/testing.md) explains every level and technique.

## Limitations

- The benchmark injects faults into four small demo services; real incidents are messier, and
  the live numbers above come from few scenarios.
- Groq's free tier sets the pace: a run needs about 15,000 prompt tokens against 8,000 a minute.
- Accuracy is scored against labelled causes, so the benchmark does not yet test a system that
  should abstain when the evidence is missing.
- The fix agent only proposes patches for code and config changes in the demo repository.

## What I would add next

- A topology agent over a service graph (GraphRAG), so cascades are reasoned about as paths.
- Agent-to-agent (A2A) interfaces, so the investigators can be other teams' agents.
- Shadow mode on real incidents: run beside the on-call engineer and score against what they
  found.

## Documentation

[Feature guide](docs/guide.md) · [Requirements](docs/requirements.md) ·
[Architecture](docs/architecture/README.md) · [ADRs](docs/adr/) · [Testing](docs/testing.md) ·
[Benchmark](benchmark/README.md) · [Performance](docs/perf/README.md) ·
[Demo script](docs/demo-script.md) ·
[Changelog](CHANGELOG.md) · [CLAUDE.md](CLAUDE.md) · [CONTRIBUTING.md](CONTRIBUTING.md)
