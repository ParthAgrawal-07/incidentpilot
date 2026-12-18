# ADR-0025: Compare the custom orchestration core with LangGraph, outside the product

- **Status:** accepted
- **Date:** 2026-12-18
- **Story:** IP-23

## Context
IncidentPilot runs its agents on its own core: `DagScheduler`, a run store, a queue, workers
with leases, budgets, retries and events. A reviewer will ask why we did not use LangGraph,
which offers graphs of agents, checkpointing and human-in-the-loop out of the box. The story
asks for the same workflow rebuilt on LangGraph, run on the 15 nightly scenarios through the
same scorer, and a written comparison.

## Decision
- **Rebuild only the orchestration.** `comparisons/langgraph_flow.py` is a `StateGraph` of
  plan, investigator, critic, collect and finish nodes. It reuses the planner, the agents from
  `investigator_handlers`, the prompts, the guardrails, the LLM client, the tool port,
  `BudgetTracker` and `StepContext`, so any difference in results comes from orchestration.
- **The state is the domain `Run`.** The graph carries the `Run` and a list of the current
  wave's step outcomes, folded in by a reducer. The report comes from the same `build_report`,
  so the benchmark scores both systems the same way.
- **Fan-out with `Send`, one wave per superstep.** `dispatch` sends every ready step to its node
  at once; `collect` applies the outcomes, adds the steps the critic asked for and dispatches
  again. `max_concurrency` matches the scheduler's `worker_concurrency`.
- **Own retry loop.** LangGraph's `RetryPolicy` fails the whole graph when a node runs out of
  attempts; an investigation must record the failed step and go on. Each step therefore retries
  inside its node with exponential backoff and the step's timeout.
- **Checkpointing per run.** The graph is compiled with a checkpointer (in memory by default)
  and the run's id is the thread id, so every superstep is saved and can be inspected.
- **Same parity tests, then the benchmark.** Unit tests run the flow and the scheduler on the
  same fakes and require the same run. `benchmark/diagnosers.py` adds a `langgraph` system that
  runs the flow in the bench process with the product's settings at temperature 0, so
  `make bench ARGS="--subset nightly --repeats 1 --systems multi-agent,langgraph"` scores both.
- **Kept out of the product.** LangGraph is in a `comparison` dependency group. It is installed
  for development and CI but not in the Docker image, which syncs with `--no-default-groups`.
  The import-linter contracts do not cover `comparisons/`, and nothing in `src/` imports it.

## Consequences
- The comparison is honest about what each side costs, because the same agents run on both.
- LangGraph's waves mean a step can wait for an unrelated slow step, and the budget is checked
  between waves, not before each step; both are written up as findings, not fixed.
- The flow has no run store, queue, events, fix step or memory write. It is a comparison, not
  a second way to run the product.
- The live accuracy, time and cost numbers need a Groq key and the running stack, so they are
  filled in by running the bench, not by CI. CI checks parity and the diagnoser offline.
- Results and the recommendation are in [docs/langgraph-comparison.md](../langgraph-comparison.md).
