# LangGraph comparison (IP-23)

IncidentPilot drives its agents with its own orchestration core: a `DagScheduler` with a run
store, a queue, workers with leases, budgets, retries and events. This page asks whether
LangGraph, the most used open-source framework for agent graphs, would have been the better
choice. To answer it fairly, `comparisons/langgraph_flow.py` rebuilds the same investigation on
LangGraph and changes nothing else: the same planner, logs, metrics and code agents, critic,
prompts, guardrails, LLM client and tool servers. Design and limits:
[ADR-0025](adr/0025-langgraph-comparison.md).

```text
plan -> dispatch -> investigator (one per ready step, in parallel) --+
                 -> critic (when its inputs are done) -------------+-> collect -> dispatch
                 -> finish (nothing left to start, or the budget is used up)
```

The graph's state is the domain `Run`, so the report comes from the same `build_report` and
the benchmark scores both systems with the same scorer.

## Results

| | Custom core (`DagScheduler`) | LangGraph flow |
|---|---|---|
| Top-1 / top-3 service accuracy, 10 scenarios (interim, pre-fix code) | 70% / 100% | 60% / 100% |
| Top-1 / top-3 root-cause accuracy (interim, pre-fix code) | 30% / 60% | 30% / 60% |
| Evidence precision, old definition (interim, pre-fix code) | 98.9% | 93.7% |
| Median (p95) time per diagnosis, live (interim) | 84.9 s (388.8 s) | 152.0 s (271.4 s) |
| Tokens and cost per diagnosis, live (interim) | 24,251 tokens, $0.0065 | 24,390 tokens, $0.0064 |
| Same run on the offline test cases (status, step results, findings, tokens) | reference | identical in all 6 cases |
| Orchestration time per run, instant fake agents, median of 200 | 5.1 ms (1 step), 6.6 ms (2 steps) | 18.3 ms (1 step), 21.3 ms (2 steps) |
| Import time of the orchestrator module | 0.18 s | 0.73 s |
| Lines of orchestration code (no blank lines, comments or docstrings) | 394 (`scheduler.py` 372, `retry.py` 22) | 208 (`langgraph_flow.py`) |
| Extra dependencies | none | 18 packages in the lock file, about 46 MB installed |

The live rows are interim and describe the code before the review fixes (PR #66): ten
scenarios, one repeat, measured on 2026-12-18 on Groq's free tier with
`INCIDENTPILOT_MAX_EVIDENCE=20` (see below). Read them with four limits:

- **Old code.** PR #66 since changed the critic (causal roles, prompt v3), the evidence shown
  to agents and the ranking, so the current product may score differently. The precision row
  uses the old definition (citations backed by evidence the critic kept); the bench now
  reports citation validity instead.
- **Old subset.** PR #66 also replaced five nightly scenarios with cross-service cascades.
  Seven of these ten are still in `subsets/nightly.txt`; none of the cascades has been run.
- **Incident memory was on.** The API remembered each diagnosed scenario and could show it to
  the planner in later ones, while the LangGraph diagnoser starts every diagnosis with an empty
  memory. That can only have helped the custom core. Runs from now on switch memory off.
- **Small sample.** With one repeat and ten scenarios, one scenario is ten points, so the
  accuracy tie says only that neither system is clearly ahead.

One of the 20 diagnoses failed: the custom core on `latency-gateway-1500ms-w20-noisy` used 64k
tokens and stopped at the run's 60k token budget, which is also its p95 time. Both systems
ran under the same budget. Neither system returned a report without a root cause.

Both share `budget_tracker.py` and `context.py`, so they are not counted on either side. The
208 lines also leave out what the scheduler does and the flow does not (see below), so the real
saving is smaller than the counts suggest.

The offline cases are the unit tests in `tests/unit/test_langgraph_flow.py`, which run both
systems with the same fake LLM and tools: four critic verdicts with one and two steps (the
rejected ones add follow-up steps to the graph), an agent whose tools always fail (three
attempts, then a PARTIAL run), and a budget too small to start any step. The orchestration
overhead of about 15 ms per run is small next to a single LLM call, so it would not change the
live time column. Measured with `PYTHONPATH=. uv run python` on the fakes in that test file.

### Filling in the live rows

With `GROQ_API_KEY` in `.env` and the stack up (`make up`, API started with
`INCIDENTPILOT_LLM_TEMPERATURE=0` and `INCIDENTPILOT_INCIDENT_MEMORY_ENABLED=false`, the
second so neither system learns from earlier scenarios; export both for the bench too):

```bash
make bench ARGS="--subset nightly --repeats 1 --systems multi-agent,langgraph --name langgraph-vs-custom"
```

On Groq's free tier, set `INCIDENTPILOT_MAX_EVIDENCE=20` and `INCIDENTPILOT_MAX_EVIDENCE_CHARS=16000`
for both the API and the bench (IP-29, IP-33).
The free tier refuses any request over 8,000 tokens, and with the default of 60 evidence items
an agent's request reached 13,800, so steps failed with HTTP 413. Twenty items kept requests
under the limit before log context and metric trends made items longer; 16,000 characters of
evidence (about 4,000 tokens, plus 2,048 for the reply) is an estimate, not yet measured
live, so check the first scenario for 413s. The free tier also allows
about 6 to 8 of these scenarios a day. Add `--limit N` to stop early, and run the same command
again later: the bench skips the scenarios its journal already has.

The `langgraph` system runs in the bench process itself with the product's settings, tool
servers and temperature 0; `multi-agent` goes through the API as before. Each scenario's fault
is injected once and both systems diagnose the same alert while it is active, so they see the
same telemetry. Copy the service and root-cause accuracy, citation validity, "no root cause
named", time and cost rows from `benchmark/results/langgraph-vs-custom.md` into the table
above, and drop the "interim" and "pre-fix code" notes.

## What LangGraph gave for free

- **Checkpointing.** Every superstep is saved under the run's id by the checkpointer, with the
  history kept (`aget_state_history`). The custom core needed `StateStore`, its Postgres
  adapter, idempotency keys per step and leases to get the same resume after a crash. For a
  durable version LangGraph needs the separate `langgraph-checkpoint-postgres` package; the
  comparison uses the in-memory saver.
- **Interrupts.** `interrupt()` pauses a graph and `Command(resume=...)` continues it, which is
  what the fix approval step needs. The custom core built this as the `WAITING_APPROVAL` state,
  the approval endpoint and a second worker pass.
- **Parallel fan-out with `Send`.** Starting every ready step at once and joining their results
  with a reducer took a few lines, and `max_concurrency` caps how many run together.
- **Graph tooling.** The compiled graph draws itself (`get_graph().draw_mermaid()`), and
  LangSmith or LangGraph Studio can show runs step by step if you use them.

## What the custom core does better

- **Budget control.** The scheduler checks the budget before every step starts and stops
  starting steps the moment a limit has no room, then skips the rest and ends the run PARTIAL
  with the limit as its reason. LangGraph has no budget concept: the flow checks between
  supersteps, so all the steps of one wave start together and can overspend together before the
  next check.
- **Parallel fan-out policy.** The scheduler starts a step as soon as its own dependencies are
  done. LangGraph runs in supersteps: a wave waits for its slowest step before the next wave
  starts, so a fast step's follow-up waits for an unrelated slow one. On a real incident with
  one slow code search this is visible in the run's wall time.
- **Per-step failure handling.** LangGraph's `RetryPolicy` raises out of the whole graph when a
  node runs out of attempts. An investigation should record that one step failed and carry on
  with the rest, so the flow had to write its own retry loop with backoff and timeout, which is
  most of what `retry.py` already did.
- **Events and the run page.** The scheduler announces every step, retry and skip to the
  `EventSink`, which feeds the logs, traces and the live run page (IP-22). The flow could do the
  same with LangGraph's stream modes, but that is extra code, not free.
- **Footprint.** No extra dependencies, a lighter import and about 3 ms of orchestration per
  run instead of about 18 ms. This matters little for speed, more for the ARM64 image size and
  for how much code an on-call engineer has to read when a run misbehaves.

## What I would choose in a company, and why

For a new team building its first agent workflow I would choose LangGraph. Checkpointing,
interrupts for human approval and the debugging tools are worth far more than 15 ms and 46 MB,
and the flow here shows that the same agents fit into it in about 200 lines. A team that can
hire for LangGraph also does not have to own a scheduler.

For a system like IncidentPilot, where spending limits, partial results when one data source is
down, and step-level events for on-call engineers are the product, I would keep the custom
core, or use LangGraph only for the outer plan, approve and fix flow and keep the step
scheduler inside one node. Those three needs are the parts LangGraph left for me to build here,
and they are where an incident tool fails in ways people notice. This is a judgment from
building both; the live accuracy, time and cost rows above should be checked before relying on
it.

## Not in the LangGraph flow

It keeps no run store, queue or workers, publishes no events, proposes no fixes and writes no
resolved incidents to memory. It is a comparison of orchestration, not a second product, and
the product image does not install LangGraph (it is in the `comparison` dependency group, which
the Dockerfile leaves out).
