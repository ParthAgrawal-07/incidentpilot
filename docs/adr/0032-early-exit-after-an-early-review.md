# ADR-0032: Stop early once an early critic confirms the alerting service's cause

- **Status:** accepted
- **Date:** 2026-12-19
- **Story:** IP-25

## Context
A run plans steps on the alerting service and on the services it calls, then one critic
reviews everything (ADR-0016). On Groq's base plan a run needs about 15,000 prompt tokens
against 8,000 tokens a minute, so time per incident is set by tokens, not by how many steps run
at once (docs/perf/fanout-sweep.md). Many incidents are caused by the alerting service itself;
for those, the other services' steps and a second full review are paid for but change nothing.
The story asked for an early exit "after each critic pass", but the critic runs once, after
every investigator, so there is no earlier pass to exit from.

## Decision
With the `parallel_early_exit` optimization (ADR-0031):

1. The planner adds an **early critic** (`critic-early`, `domain/early_exit.py`) over the
   alerting service's steps and the steps they depend on.
2. The other services' steps and the final critic **wait for it**. They become join steps that
   also depend on the early critic, so a failed early review only delays them.
3. The early critic judges what it was given, with no follow-ups. If the top verified cause has
   confidence at or above `INCIDENTPILOT_EARLY_EXIT_CONFIDENCE` (0.85), it writes the report
   (and adds a fix step when one fits) and returns `StepResult.cancel` with the waiting steps.
   Otherwise it writes no report and the run goes on exactly as in v1.
4. The scheduler cancels every named step that has not finished: pending ones are marked
   `cancelled`, running ones have their task cancelled at its current await. A step depending
   on a cancelled step is cancelled too. `cancelled` counts as done for the run's outcome, so
   an early exit ends SUCCEEDED.
5. v2 runs up to `INCIDENTPILOT_FANOUT_CONCURRENCY` (6) steps at once; v1 keeps
   `INCIDENTPILOT_WORKER_CONCURRENCY`.

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| Run everything at once and cancel what is still running | No added latency when there is no exit | Every step starts at once and queues in the token bucket in arrival order, so the other services' calls usually go first and nothing is saved (measured) | Saves nothing on the base plan |
| Critic after every step | Earliest possible exit | One more model call per step | Costs more than it saves |
| Exit on the investigators' own confidence | No extra call | Skips the critic's check, the reason reports can be trusted | Breaks FR on reviewed findings |
| Priorities inside the scheduler | No graph change | A new scheduling concept for one rule | The graph already expresses "wait for" |

## Consequences
- An early exit saves the other services' calls and the final review (41% fewer prompt tokens,
  75% less time in the simulation). Without an exit v2 pays one extra critic call and, on a
  higher rate-limit tier, starts the other services' steps a few seconds later.
- Accuracy risk: a cascade whose real cause is another service can be cut short if the early
  critic is confident about the alerting service. The threshold and the cross-service rows of
  `make bench-compare` watch this; lower-confidence reviews never exit.
- A cancelled running step may already have sent its model request; Groq may count those
  tokens although the run never charges them, since a call is charged when it returns.
- Runs and events gain the `cancelled` step status (stored as text, no migration needed).
