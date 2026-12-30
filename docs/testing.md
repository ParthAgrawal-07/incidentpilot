# Testing strategy and how to run every kind of test

IncidentPilot is tested at four levels (unit, integration, system, GUI), with three design
techniques across them (black-box, white-box, property-based), plus mutation testing to check
the tests themselves and load and stress tests to check performance. The decision and the
trade-offs are in [ADR-0007](adr/0007-testing-strategy.md).

```mermaid
flowchart TB
    subgraph slow[Run on the whole stack: make up]
        gui[GUI: Playwright drives Grafana,<br/>Prometheus, Alertmanager]
        sys[System: HTTP across all containers,<br/>Prometheus, Loki, Alertmanager]
        perf[Load and stress: Locust<br/>against the gateway]
    end
    integ[Integration: real Postgres, Redis and processes<br/>Testcontainers, needs Docker]
    subgraph fast[Fast and offline: make test, every commit]
        unit[Unit: one module, fakes for the rest]
        bb[Black-box: from requirements]
        wb[White-box: from code structure]
        prop[Property-based: Hypothesis]
    end
    mut[Mutation: mutmut checks the fast tests catch bugs]

    gui --> sys --> integ --> fast
    perf --> sys
    mut -. mutates code under .-> fast
```

## Quick reference

| Kind | What it proves | Where | Run locally | In CI |
| --- | --- | --- | --- | --- |
| Unit | One module behaves, with fakes for everything else | `tests/unit`, `tests/demo`, `tests/benchmark`, `tests/observability` | `make test-unit` | every PR (`make check`) |
| Black-box | The behaviour the requirements promise, chosen without reading the code | `tests/blackbox` | `make test-blackbox` | every PR (`make check`) |
| White-box | Every branch and path of the code is exercised; coverage gates | `tests/whitebox` + coverage of all fast tests | `make test-whitebox`, `make coverage` | every PR (`make check`) |
| Property-based | Rules hold for hundreds of generated inputs | `@pytest.mark.property` anywhere | `make test-property` | every PR, `ci` profile |
| Adversarial | Hostile tool output cannot steer an agent, leak a secret or approve a fix (IP-17) | `tests/adversarial` | `uv run pytest tests/adversarial` | every PR (`make check`) |
| Retrieval evaluation | Recall@5 and NDCG@5 of vector, keyword and hybrid search on 30 labelled queries (IP-18) | `benchmark/retrieval_eval.py`, checked by `tests/benchmark/test_retrieval_eval.py` | `make eval-retrieval` | the check runs every PR (`make check`) |
| Benchmark | Root-cause accuracy, evidence precision, time, tokens and cost of the multi-agent system and the single-agent baseline on 79 scenarios, 3 repeats each (IP-19, ADR-0021; harder kinds and a held-out set, IP-31) | `benchmark/bench.py`, scored by `benchmark/scoring.py` | `make up`, then `make bench` | by hand before a release; the scoring and runner are unit-tested every PR |
| LangGraph comparison | The same agents on a LangGraph graph give the same run as the DAG scheduler offline; live, both are scored on the 15 nightly scenarios (IP-23, ADR-0025) | `comparisons/langgraph_flow.py`, checked by `tests/unit/test_langgraph_flow.py`; `langgraph` system in `benchmark/diagnosers.py` | `make test-unit`; live: `make bench ARGS="--subset nightly --repeats 1 --systems multi-agent,langgraph"` | parity every PR (`make check`); live by hand, needs a key |
| Integration | Our adapters work with real Postgres (with pgvector), Redis and real processes | `tests/integration`, `@pytest.mark.integration` | `make test-integration` | every PR |
| System | The deployed stack works end to end across containers | `tests/system` | `make up && make test-system` | every PR (full-stack job) |
| Deploy smoke | The one-VM deploy starts and is wired right: API, worker, git checkout, webhook secret, Alertmanager route, runbook index, a run span in Jaeger, a run event from worker to API, the run page's CSP, ports on 127.0.0.1 only (ADR-0020, ADR-0023, ADR-0024); no LLM calls | `scripts/deploy_smoke.sh`, plus `tests/unit/test_deploy_config.py` for the config | `make deploy-up && make deploy-smoke` | every PR (deploy job) |
| ARM64 build | The app and demo images build and start on ARM64, the CPU of AWS Graviton instances (docs/deploy.md) | `.github/workflows/ci.yml` (deploy-arm64 job, under QEMU) | `docker buildx build --platform linux/arm64 .` | every PR (deploy-arm64 job) |
| GUI | Dashboards and web UIs render, with live data and no errors | `tests/gui` | `make up && make gui-install && make test-gui` | every PR (full-stack job) |
| Site | The built public site in a real Chromium: keyboard palette, tour, deep links, drafts, no script or style blocked by the CSP, nothing wider than a phone | `tests/site` | `cd web && npm run build && cd .. && make gui-install test-site` | every PR (site job, which keeps pictures of the pages) |
| Load | Expected traffic meets the latency and error budget | `tests/perf/test_load.py` | `make up && make test-load` | weekly, by hand, perf-related PRs |
| API load | IncidentPilot's own API meets its budget with many readers | `tests/perf/test_api_load.py` | `make deploy-up && make test-load-api` | weekly, by hand, PRs that touch the API |
| Stress | Where the system breaks, and that it recovers afterwards | `tests/perf/test_stress.py` | `make up && make test-stress` | weekly, by hand, perf-related PRs |
| Mutation | The tests fail when the code is wrong | `[tool.mutmut]` in `pyproject.toml` | `make test-mutation` | weekly, by hand, PRs touching the core |
| Live LLM | Real model calls work (IP-9); DeepEval, RAGAS and live injection evals (IP-20, ADR-0022) | `tests/live` | `make test-live` (evals need `uv run --with deepeval --with ragas --with openai`) | nightly, only with a key |
| Nightly smoke benchmark | Top-3 accuracy and evidence precision on 15 scenarios stay within 5 points of `benchmark/baseline.json` (IP-20) | `benchmark/compare.py`, `benchmark/subsets/nightly.txt` | `make up`, then `make bench ARGS="--subset nightly --repeats 1"` | nightly, only with a key |
| Garak | Red-team probes against the Groq model, report only (IP-20) | `.github/workflows/nightly-evals.yml` | workflow_dispatch | nightly, only with a key |

`make test-stack` starts the stack, runs system, GUI, load and stress tests, and stops it.

## How tests are selected

`tests/conftest.py` marks every test with its level from the folder it is in, so `pytest -m
<marker>` selects one kind. A test can carry an explicit level marker instead (for example
`@pytest.mark.integration` in `tests/demo`). A plain `pytest` (and `make test`) runs only the
fast offline tests; every slower level is opt-in.

| Marker | Meaning |
| --- | --- |
| `unit` | fast, isolated, fakes only (default level) |
| `blackbox` | designed from the specification only |
| `whitebox` | designed from the code's structure |
| `property` | Hypothesis property-based test |
| `adversarial` | prompt-injection and leak cases against the guardrails, with fakes only |
| `integration` | needs Docker or real services |
| `system` | needs the whole stack (`make up`) |
| `gui` | Playwright browser test, needs the stack |
| `site` | Playwright test of the public site, needs `npm run build` in `web/` |
| `load`, `stress` | Locust performance tests, need the stack |
| `load_api` | Locust test of IncidentPilot's own API, needs the one-VM deploy |
| `live` | calls the real Groq API; skipped without `GROQ_API_KEY` |

## Unit tests
One module at a time; every port is replaced by an in-memory adapter or a fake (`FixedClock`,
`InMemoryIncidentRepository`, `FakeLLM`). No network, no LLM, no sleeping: time and
randomness are injected. Async code is tested with `pytest-asyncio` (`asyncio_mode = "auto"`).

## Black-box tests
Written from `docs/requirements.md` and the API contracts, never from the implementation.
Each file names the technique it uses:
- **Equivalence partitioning:** one test per class of input (valid alert, empty name, unknown
  severity, unknown field).
- **Boundary-value analysis:** values on and either side of every limit (`qty` 0, 1, 100, 101;
  fault duration 0, 0.001, 3600, 3600.001).
- **Decision tables:** combinations of conditions and the outcome each must give (which faults
  make checkout fail).
- **State-transition tables:** every pair of states, legal or not (FR-7 incident lifecycle;
  IP-6 adds the run lifecycle).

## White-box tests and coverage
White-box tests are chosen by reading the code: each branch of `move_to`, each row of the
transition table, every expiry path in the fault injector. Branch coverage is measured for
all fast tests (`[tool.coverage.run] branch = true`):

| Gate | Threshold | Enforced by |
| --- | --- | --- |
| `src/incidentpilot/domain` branch coverage | 90% | `make test` |
| whole `incidentpilot` package branch coverage | 85% | `make test` |

The HTML report is in `reports/coverage-html/index.html`; CI uploads it as the
`unit-test-reports` artifact.

## Property-based tests
Hypothesis generates inputs and shrinks any failure to the smallest example. Profiles in
`tests/conftest.py`: `dev` (100 examples, default), `ci` (300, derandomised, used in CI) and
`mutation` (25, fast). Pick one with `HYPOTHESIS_PROFILE=ci`.

**MCP tool servers.** Unit tests drive each server through a real MCP client in the same
process, against Prometheus, Loki and Alertmanager responses recorded from the demo stack
(`tests/fixtures/observability`), or a small git repository built with fixed dates
(`tests/support/repo.py`). `tests/contracts/*_tools.json` pin every tool's argument and result
schema; after an intended change, regenerate them with
`UPDATE_CONTRACTS=1 uv run pytest tests/unit/test_observability_contract.py
tests/unit/test_repo_runbook_contract.py`. A test passes shell metacharacters to every
repository tool and checks that none of them runs.

**Planner.** `FakeLLM` scripts the model's plans: a valid plan, a cyclic one, an unknown step
kind, too many steps and a failed call, so every path (use, retry, fall back) is covered with
no network. A property test checks that the default plan builds a valid graph within the step
budget for random catalogs and service names. `test_catalog_loader.py` checks that
`config/services.yaml` lists exactly the demo services and that their code paths exist.

**Agents.** A scripted `ToolPort` and `FakeLLM` drive each agent with no network:
grounded and dropped claims, a failed call among good ones, every call failing (raised for a
retry), no evidence (no model call), the budget charge and a run out of tokens, a broken event
sink, and a tool outside the agent's list. `test_grounding.py` covers the domain rule alone.
One live test (`tests/live/test_agents_live.py`) runs the logs agent against the real model
with scripted log lines and checks that every finding cites them.

**API.** `test_api.py` drives the FastAPI app in process with in-memory adapters: idempotent
starts (replay, a changed body, a request still planning, a failed plan freeing its key),
problem details for every error, and the webhook's secret, bearer, signature, dedupe and
ignored alerts. `test_api_runtime.py` starts the app in local mode and follows one alert to a
finished run with a grounded root cause. The `IdempotencyStore` contract runs against the
in-memory store and, in `tests/integration`, real Redis. `make e2e` repeats the path on the
running stack with the real model. `test_run_events.py` covers the live event stream (replay,
`Last-Event-ID`, keep-alive, a run waiting for its decision, the `end` event), its route, the
`fix_decided` event and the run page's headers; the `RunEventLog` contract runs against the
in-memory log and, in `tests/integration`, real Redis streams.

## Integration tests
Real dependencies in Docker via Testcontainers, plus real uvicorn processes talking HTTP
(`tests/demo/test_integration.py`). Marked `integration`; they need Docker locally (without
it they are skipped) and run on every PR in the `integration tests` job.

`tests/integration/conftest.py` starts one Postgres 16 and one Redis 7 container per session;
each test gets a freshly migrated database and an empty Redis.

| File | Checks |
| --- | --- |
| `test_postgres_state_store.py` | the StateStore contract on Postgres, migrations up and down, migrations match `tables.py`, the Alembic CLI path |
| `test_redis_run_queue.py` | the RunQueue contract on Redis, key layout, 8 concurrent claimers never share a run, recovery never steals a run being claimed |
| `test_worker_recovery.py` | a worker process killed with SIGKILL mid-step: a new worker resumes and finished steps are not run again; two workers share 12 runs with none run twice |

**Contract tests.** `tests/support/contracts.py` holds the tests every `StateStore` and
`RunQueue` must pass. `tests/unit/test_memory_adapters_contract.py` runs them on the in-memory
adapters and the integration tests run the same tests on Postgres and Redis, so the fakes the
unit tests rely on behave like the real thing.

**Coverage.** The Postgres and Redis adapters can only be exercised against real services, so
the unit-test gate leaves them out and `make test-integration` gates them at 90% branch
coverage.

## System tests
`tests/system` runs against the stack from `make up` and checks requirements that cross
process boundaries: a checkout through all four containers, trace-id propagation, Prometheus
scraping every service, logs for one trace reaching Loki from every service, fault injection
and recovery, Alertmanager's route to IncidentPilot, and the Observability MCP server
(started as a child process) citing the logs, metrics and alert of an injected fault. Override any URL with an environment
variable (`GATEWAY`, `PROM`, `LOKI`, `GRAFANA`, ...; see `tests/support/stack.py`).

## GUI tests
Playwright drives a real Chromium. Page objects in `tests/gui/pages.py` hide selectors from
the tests. The tests check that each generated Grafana dashboard renders every panel with no
error badge, that the request-rate panel shows live data, that Prometheus shows 4/4 demo
targets up and that Alertmanager shows the IncidentPilot receiver. Failures keep a screenshot
and a Playwright trace in `test-results/` (open with `uv run --group gui playwright show-trace`).
Run `make gui-install` once to download Chromium.

The public site has its own browser tests in `tests/site` (ADR-0070). They start the built site with a
stand-in API, need no stack, and keep pictures of the pages in `test-results/site`.

## Load and stress tests
Locust simulates shoppers (`tests/perf/locustfile.py`): mostly checkouts, which cross all four
services, plus health checks.
- **Load:** 20 shoppers for 60 s. Passes when errors are at most 1%, p95 at most 500 ms and
  throughput at least 10 requests/s. Tune with `LOAD_USERS`, `LOAD_DURATION`, `LOAD_P95_MS`,
  `LOAD_MAX_FAILURE_RATIO`, `LOAD_MIN_RPS`.
- **API load:** 50 people for 60 s on the one-VM deploy (`tests/perf/api_locustfile.py`): reading runs
  and reports, asking how the live demo is going, opening the event stream of a finished run. It makes
  no model call. Passes when errors are at most 1%, p95 at most 500 ms and throughput at least 40
  requests/s. Tune with `LOAD_API_USERS`, `LOAD_API_DURATION`, `LOAD_API_P95_MS`, `LOAD_API_MIN_RPS`.
  Everyone comes from one address, so set `INCIDENTPILOT_RATE_LIMIT_READS=0` in `.env` for the test, and
  only there. Never point it at the public server: it would take the CPU from real visitors.
- **Stress:** a staircase of +25 shoppers every 20 s up to 200 (`stress_shape.py`). The first
  step that breaks the objective (errors over 5% or p95 over 2 s) is the breaking point. The
  test passes when normal traffic is within the objective, the stack recovers within 60 s, and
  no container restarted. The table goes to `reports/perf/stress-summary.md` and the CI job
  summary. On a 4-core laptop the demo broke at 150 shoppers (about 65 requests/s).
- Locust's HTML report is in `reports/perf/*.html`. For an interactive run:
  `uv run --group perf locust -f tests/perf/locustfile.py --host http://localhost:8080`.

- **Scheduler stress** (`tests/perf/test_scheduler_stress.py`): 5000 steps in 50 layers, a
  fifth of them failing once, concurrency 16, in process with no stack. Passes when every step
  succeeds exactly once more than it failed, the concurrency limit holds and the scheduler costs
  under 2 ms per step (about 0.35 ms on a laptop). Run it alone with
  `uv run pytest tests/perf/test_scheduler_stress.py -m stress -s`.

## Mutation testing
mutmut makes small changes to `src/incidentpilot/domain` and `src/incidentpilot/orchestrator`:
flips a comparison, replaces a constant, deletes a line. Each change is a mutant; the fast
tests must fail on it ("killed"). Score = (killed + timeout) / mutants run, gate 80% (`MIN_SCORE`).
Survivors point at missing tests:

```bash
make test-mutation
uv run --group mutation mutmut results     # list survivors
uv run --group mutation mutmut show <name> # see the diff of one
```

## Live LLM tests and nightly evals
PR CI never calls an LLM (ADR-0022). `tests/support/no_live_llm.py` fails any test that sends a
request to an LLM host, or that sends `GROQ_API_KEY` anywhere when CI sets it to its canary
value (`ci-canary-not-a-real-key`). Only `pytest -m live` lifts that guard.

`tests/live` makes real calls to Groq: a plan with hypotheses, a summary, Prompt Guard, the logs
agent on scripted log lines, DeepEval faithfulness and root-cause rubric on its findings
(`test_deepeval_live.py`), RAGAS context precision and faithfulness on runbook retrieval
(`test_ragas_live.py`), and hostile log lines worded to slip past the pattern checks
(`test_adversarial_live.py`). They need `GROQ_API_KEY` in your `.env` and are skipped without
it. DeepEval and RAGAS are not project dependencies, so their tests skip under a plain
`make test-live`; run them with:

```bash
RAGAS_DO_NOT_TRACK=true DEEPEVAL_TELEMETRY_OPT_OUT=YES \
  uv run --with deepeval==4.3.7 --with ragas==0.4.4 --with openai pytest -m live
```

In CI they run in `.github/workflows/nightly-evals.yml` (nightly and by hand), next to a
15-scenario smoke benchmark that is compared with `benchmark/baseline.json` and garak probes.
Without a `GROQ_API_KEY` repository secret every job ends with a notice instead of failing.
Everything else about the Groq adapter is tested against a fake of the API
(`tests/support/llm.py`, an `httpx.MockTransport`) and by the shared `LLMClientContract`
suite that both `FakeLLM` and `GroqLLMClient` pass.

## Writing a new test: which kind?
1. A rule in the domain: unit test, then a black-box table if a requirement states the rule,
   and a property test if it must hold for all inputs.
2. An adapter talking to Postgres, Redis or HTTP: integration test with Testcontainers.
3. Behaviour a user or operator sees across services: system test.
4. Something on a screen: GUI test with a page object.
5. A claim about speed or capacity: load or stress test with an explicit threshold.
Never weaken or skip a test to make CI pass (CLAUDE.md).
