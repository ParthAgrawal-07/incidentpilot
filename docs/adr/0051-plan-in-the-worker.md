# ADR-0051: A run is planned in the worker, not in the API request

- **Status:** proposed
- **Date:** 2026-12-25
- **Story:** engineering checklist (move heavy work to a job queue)

## Context
`POST /v1/runs` and the Alertmanager webhook planned the run before they answered. Planning
calls the model, up to twice, and waits for rate limits, so one request could hold a connection
for minutes. A webhook with several alerts planned them one after the other, past the time
Alertmanager waits before it sends the same alerts again. Everything after planning already ran
in workers from the queue.

## Decision
The API saves a run whose graph has one step, `plan`, queues it and answers 202 at once. A
worker runs that step like any other: `PlanAgent` plans the investigation, and the scheduler
adds the planned steps to the run (`StepResult.new_steps`, the way the critic adds follow-ups).

- The step is checkpointed, so a worker that dies while planning is replaced by another.
- Planning is charged to the run's own budget. If the budget or 180 s run out, or the model is
  down, the default plan from the service catalog is used, as before.
- Planned steps do not depend on `plan`, so the agents' prompts are the same as before.
- The API makes no model call. With a database it no longer needs `GROQ_API_KEY`.
- A visitor's own key (ADR-0037) is used for planning by the worker, as for every other step.

`plan` is now a reserved step id: a model plan that uses it is sent back like any invalid plan.

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| Plan in a background task of the API | small change | lost when that process stops; still needs the key there | the queue already survives restarts |
| A second queue for planning | planning scales on its own | another queue, lease and state to keep | one step in the same run does it |
| A `planning` run status | explicit | new state in the domain, database and pages | `pending`, then a running `plan` step, says the same |

## Consequences
- A new run shows only `plan` at first. Clients that read the steps from the 202 answer must
  read the run again, or follow its events.
- The plan counts as one step of the budget; the default step limit went up by one.
- In a trace, the span `plan` is now `step plan`.
- Upgrade the API and the workers together: an old worker cannot run the `plan` step. Runs
  queued before the upgrade are not affected.
