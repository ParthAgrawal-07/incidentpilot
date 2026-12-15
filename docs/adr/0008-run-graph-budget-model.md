# ADR-0008: Run, task graph and budget domain model

- **Status:** accepted
- **Date:** 2026-12-15
- **Story:** IP-6

## Context
The orchestrator (IP-7) fans an incident out to specialist agents that run in parallel, each
with its own time and token budget (FR-2), and a slow or failing agent must degrade the report,
never block it (NFR-10). Runs must survive a worker crash (IP-8), so their state has to be
saved and reloaded exactly. Every claim in the report needs cited evidence (FR-3, FR-4), and
spend per incident is tracked against a budget (NFR-3). All of this logic should be testable
with no I/O.

## Decision
Model runs as **immutable Pydantic values in the domain**, in four small modules:

- **`graph.py`**: a `Step` names an action and the step ids it depends on, plus its timeout
  and attempt limit. A `TaskGraph` is built with `TaskGraph.of(...)`, which raises a specific
  `GraphError` (duplicate id, unknown dependency, or `CycleError` naming the loop). The same
  check runs when a graph is loaded from JSON. `topological_order()` uses Kahn's algorithm with
  a heap, so ties break by id and the order never depends on input order. `ready(completed,
  started)` gives the steps a scheduler may start next.
- **`run.py`**: `Run` holds the graph, budget, status, usage and one `StepState` per step.
  Status changes go through a transition table (`PENDING` to `RUNNING`; `RUNNING` to
  `WAITING_APPROVAL`, `SUCCEEDED`, `FAILED` or `PARTIAL`; `WAITING_APPROVAL` to `RUNNING`,
  `SUCCEEDED` or `FAILED`; the three end states are final), drawn in
  `docs/architecture/run-lifecycle.md` and kept equal by a test. `outcome()` derives the end
  state from step results. `idempotency_key(step)` is `"{run id}:{step id}"`, stable across
  retries and restarts.
- **`budget.py`**: `Usage` (tokens, cost as `Decimal`, steps, wall seconds) adds with `+`;
  `Budget` holds optional limits. `exhausted_by` says a limit has no room left (stop starting
  steps), `exceeded_by` says it was passed. Limits are checked in a fixed order so the reason
  recorded on a run is predictable.
- **`findings.py`**: `Evidence` keeps source, query, summary and time; a `Finding` cannot be
  built without at least one piece of evidence. `RootCauseCategory` matches the benchmark's
  ground-truth categories.

A test parses every domain module and allows only pure imports (standard library value types
and Pydantic), on top of the import-linter contracts.

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| Mutable dataclasses updated in place | Less copying | Easy to checkpoint a half-updated run; harder to reason about concurrency | Immutable copies are cheap at our size and make checkpoints exact |
| networkx for the DAG | Ready-made algorithms | Heavy dependency in the domain; order of ties not guaranteed | Kahn plus DFS is ~60 lines and fully tested |
| Raise `ValidationError` only | One error type | Callers cannot tell a cycle from a typo | `TaskGraph.of` raises specific `GraphError`s; loading JSON still validates |
| Float for cost | Simpler | Rounding drift across many small LLM charges | `Decimal` keeps cents exact (NFR-3) |
| A workflow engine (Temporal, Prefect) | Retries, persistence out of the box | Large runtime, hides the logic the project is meant to show | Revisit if our own scheduler (IP-7, IP-8) falls short |

## Consequences
- IP-7's scheduler only moves runs through `move_to`, `with_step` and `charge`, so every
  intermediate state is a valid `Run` that IP-8 can save as JSON.
- Agents must attach evidence to each finding; the critic (later sprint) can rely on it.
- The run state diagram is now executable documentation like the incident one; changing a
  transition means changing the table, the diagram and the black-box spec together.
