# ADR-0045: Compare the cause with past incidents, and say it in plain words

- **Status:** accepted
- **Date:** 2026-12-20
- **Story:** review follow-up (historical comparison, recurring faults, non-expert results; P1)

## Context

The planner already finds the past incidents most like a new alert and shows them to the model
(IP-18, ADR-0019), but the report never said whether the cause it found had happened before. A
fault that comes back needs a lasting fix, not another quick recovery, and a person who
confirmed the earlier diagnosis is worth knowing about.

The report was also written for the engineer who digs in: ranked findings, scores, signals and a
timeline. Someone paged at night who does not know the system first needs three answers: what
happened, what to do now, and how sure the tool is.

## Decision

- The planner puts the past incidents it found on the critic's step as `past_incidents`
  (`Precedent`: id, service, category, root cause, provenance, score). Every round of the critic,
  the recheck and the early critic carry them.
- `domain/recurrence.compare` sorts them into the *same* fault (same service and category) and
  *related* ones (same service or same category). One same-fault precedent makes the fault
  recurring. The report gets `recurrence` and one sentence about it. Precedents never change the
  ranking or the confidence: they are quoted data from earlier runs.
- `domain/plain.explain` writes `plain` (what happened, what to do, how sure, seen before) from
  the report's own fields with fixed wording per kind of fault. Nothing comes from a model. A
  step that changes production (restart, roll back, restore a setting) is only suggested at
  high or medium certainty; at low certainty the advice is to check the evidence first. With no
  cause named, it says why and where to look.
- The Markdown report, the self-hosted run page and the web run page show it first, as "In
  short".

## Alternatives considered

| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| Ask the model for a plain summary | Fluent text | Another call, and it can say more than the evidence | Fixed wording cannot overstate |
| Count recurrences with a new query over all runs | Complete history | A second search path beside hybrid retrieval | The planner's search already ranks by similarity |
| Let a recurrence raise the confidence | Uses more data | A past diagnosis may itself have been wrong | Kept as information only |

## Consequences

- Recurrence only shows when incident memory is on and has something in it
  (`INCIDENTPILOT_INCIDENT_MEMORY_ENABLED`); the benchmark keeps it off except in `core-memory`.
- `PastIncident` has no time, so the report says how often, not when. Adding the time needs a
  column in the incident store.
- New report fields `recurrence` and `plain` are optional, so stored reports still read back.
