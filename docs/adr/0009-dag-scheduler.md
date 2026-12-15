# ADR-0009: Async DAG scheduler with retries, timeouts, budgets and events

- **Status:** accepted
- **Date:** 2026-12-15
- **Story:** IP-7

## Context
An incident fans out to specialist agents that should run at the same time, each within a time
and token budget (FR-2). LLM and tool calls fail now and then, so steps need timeouts and
retries, and a slow or failing agent must degrade the report rather than block it (NFR-10).
IP-8 adds crash recovery, which only works if a step can run again without doing its work
twice. Operators and tracing (NFR-5) need to see what each run is doing.

## Decision
A new layer, `incidentpilot.orchestrator`, between `agents` and `domain` (import-linter
enforces it), with one entry point: `DagScheduler.execute(run) -> Run`.

- **Concurrency:** asyncio tasks for ready steps, limited by an `asyncio.Semaphore` of size
  `concurrency` (default 4). The main loop waits for the first task to finish and then starts
  whatever became ready, so one slow agent never holds up unrelated steps.
- **Timeouts:** `asyncio.timeout` per attempt, set to the step's `timeout_s` or the wall time
  left in the budget, whichever is shorter.
- **Retries:** up to `Step.max_attempts`, with exponential backoff and full jitter
  (`RetryPolicy`: delay is a random value up to `min(cap, base x multiplier^(n-1))`). The slot is
  released while waiting. `NonRetryableStepError` and budget errors are not retried.
- **Idempotency:** each step has the key `"{run id}:{step id}"`. Before calling a handler the
  scheduler asks the `StateStore` for a stored result under that key and reuses it; after a
  success it stores the result before saving the run. Handlers also get the key, so a handler
  with outside effects can pass it on (for example as an idempotency header).
- **Budgets:** a `BudgetTracker` per execution adds up steps (counted once per step, not per
  attempt or resume), tokens and cost (charged by handlers, e.g. the LLM client in IP-9) and
  wall time (from an injected monotonic clock, added to time used before a resume). No step
  starts once a limit has no room left; a charge past a limit fails that step. The run ends
  PARTIAL (FAILED if nothing succeeded) with the limit as its reason.
- **Events (Observer):** the `EventSink` port receives RunStarted, StepStarted, StepFinished,
  StepRetrying, StepFailed, StepSkipped and RunFinished. Sinks: in-memory, logging, and fan-out
  to several. A sink that raises is logged and ignored.
- **Persistence:** every change is saved through the `StateStore` port under a lock, so saves
  arrive in order. The in-memory store is used until IP-8 adds Postgres.
- **Testability:** sleep, random, monotonic clock and wall clock are injected, so retries and
  budgets are tested without waiting. An in-process stress test runs 5000 steps.

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| `asyncio.gather` per layer of the DAG | Very simple | A slow step in a layer blocks every step of the next layer | First-completed loop starts dependents as soon as they are ready |
| Hold the slot during backoff | Simpler code | A retrying step blocks a healthy one for seconds | Release the slot between attempts |
| Plain exponential backoff, no jitter | Predictable | Many steps hitting the same failing service retry in lockstep | Full jitter spreads them out (the AWS architecture blog's recommendation) |
| Celery, Temporal or Prefect | Mature retries, persistence, UI | Heavy infrastructure for a laptop demo (NFR-6), and hides the logic the project should show | Our scheduler is about 300 lines and fully tested; revisit if needs grow |
| Count every attempt against the step budget | Simpler accounting | A flaky step uses up the budget for healthy ones | Count a step once; tokens and time already capture the cost of retries |

## Consequences
- Agents are plain async callables registered by action name; they never see concurrency or
  retries.
- A handler's side effects can happen more than once if a worker dies after the effect but
  before the result is stored (at-least-once). Handlers with outside effects must use the
  idempotency key.
- Recomputing derived graph data on every loop made 2000 steps take 20 s in the first stress
  run; `TaskGraph` now caches its order, index and dependents (the graph is immutable), and
  5000 steps take under 2 s.
- IP-8 implements `StateStore` in Postgres and resumes RUNNING runs; IP-9's LLM client charges
  tokens and cost to `StepContext.budget`.
