# ADR-0069: Urgent runs first, one call for one question, and a daily clean-up

- **Status:** proposed
- **Date:** 2026-12-29
- **Story:** app checklist (job priority, cache stampedes, archiving old data)

## Context
A worker takes one run at a time, in the order they came. In a storm of alerts a critical one could wait
behind twenty warnings, for minutes each.

The steps of a run work side by side (ADR-0032). When two of them asked for the same thing at the same moment,
the cache (ADR-0034) had no answer for either yet, and both paid for it.

Rows were never deleted. Sessions that had ended stayed, and so did the step results of a run whose
owner had deleted their account, although the site says that everything is deleted.

## Decision
**Priority.** The queue has two lines. Runs for alerts with the severity `critical` stand in the urgent one,
which is served first. After three urgent runs in a row one of the others gets its turn. A run that comes
back, because its worker stopped, returns to its own line.

**One call.** The first caller for a cache key announces it; the others wait and read its answer from the
cache, at no cost. If the first one fails, the others all ask for themselves at once, as before.

**Clean-up.** At start and then once a day a worker deletes sessions that have ended and step results whose
run is gone. With `INCIDENTPILOT_KEEP_RUNS_DAYS` set, it also deletes runs that finished longer ago than
that and are in nobody's history. That is off by default, because it cannot be undone.

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| A score for every run (Redis sorted set) | any number of levels | the order needs tuning, and the queue's scripts all change | two lines are enough for three severities |
| Stop a running investigation for an urgent one | a critical alert never waits | what the stopped one spent is partly lost | a second worker does more (ADR-0049) |
| A lock in Redis for each cache key | also works between processes | a lost lock keeps everyone waiting, and one process does all of a run | not needed |
| Move old runs to files or cheap storage | nothing is lost | a second place to read runs from; storage outside the server costs money | the backups hold two weeks, and the incident memory keeps the lesson |

## Consequences
- With only critical alerts, or none, the order is the same as before. The live demo's alerts are all critical.
- API and workers have to be upgraded together, as the deploy does: an older worker does not look at the
  urgent line. To go back to an older version, let the queue run empty first.
- Two workers may clean up at the same moment. The second finds nothing left.
