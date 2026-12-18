# ADR-0026: An approved fix makes its incident human-confirmed in incident memory

- **Status:** accepted
- **Date:** 2026-12-18
- **Story:** IP-30

## Context
Incident memory (FR-9, ADR-0019) stores every resolved run whose critic verified a root cause,
and the planner is shown the most similar ones. A wrong diagnosis the critic let through is
therefore repeated to later investigations. The review fixes added a provenance to each past
incident (`critic`, `human`, `resolution`) and rank `human` and `resolution` first, but nothing
ever stored anything but `critic`, so the ranking had nothing to prefer.

There was a second gap: a run that waits for a fix decision is not resolved when its worker
finishes, and the decision is taken by the API, not a worker, so these runs were never
remembered at all.

## Decision
When a person approves a run's tested fix, the run is remembered with provenance `human`. A
rejected fix leaves the provenance `critic`: rejecting a patch does not say whether the
diagnosis was right. `past_incident` reads the provenance from the run's approval, and
`RunService.decide` remembers the decided run, logging and never raising if memory fails, as
the worker does. `resolution` stays reserved for a later confirmation that the incident is
actually resolved.

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| A "confirm root cause" API endpoint | Confirms diagnoses that have no fix | A new endpoint, token and UI control nobody uses yet | Approval already is a person's judgement on the diagnosis; add this if runs without fixes need confirming |
| Treat a rejection as "the diagnosis is wrong" and drop the incident | Keeps doubtful incidents out | A fix is often rejected for its patch, not its diagnosis | Over-reads the decision |
| Keep only human-confirmed incidents | No model-only conclusions in memory | Memory is almost empty until fixes are approved | Ranking confirmed ones first gets most of the benefit |

## Consequences
- Approved incidents rank above critic-verified ones when the planner looks for similar past
  incidents; runs that waited for a decision now reach incident memory too.
- `RunService` takes the incident memory; `bootstrap` passes the same one the planner uses.
- Benchmark and comparison runs should still switch incident memory off, so scenarios do not
  learn from each other (`INCIDENTPILOT_INCIDENT_MEMORY_ENABLED=false`).
