# ADR-0065: Refuse early when too much waits, and keep failed runs within reach

- **Status:** proposed
- **Date:** 2026-12-28
- **Story:** app checklist (backpressure, dead-letter queue)

## Context
Callers have limits (ADR-0050), but the work itself had none: a storm of alerts could queue runs without
end, each older than the last by the time a worker took it. Live pages, which each hold a connection to
Redis, had no limit either. A run that failed three times was saved as failed, but nothing listed those
runs. A run that killed its worker, for example by using up the memory, was not counted at all: its lease
expired, the next worker took it and died too, for ever.

## Decision
- **Queue:** with `INCIDENTPILOT_MOST_WAITING_RUNS` (100) runs waiting, a new one gets 503 with
  `Retry-After`. Its key is forgotten, so the same request works later. Alertmanager sends its alerts
  again by itself, and those that did start a run do not start another.
- **Live pages:** one API process keeps 200 streams open. Someone who gets a 503 for the stream still
  sees the run, because the page then asks for it every few seconds.
- **Lost workers:** the queue counts how often a run's lease expired. At three the next worker gives the
  run up. Handing a run back in good order, as a deploy does, is not counted.
- **Failed runs are the dead-letter queue:** they are in Postgres already, with their reason. A command
  lists them and starts one's alert again as a new run, which the audit log keeps.

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| A second Redis list for dead runs | the usual shape | the same fact in two places | Postgres has the run, its reason and its steps |
| A managed queue (SQS) with its own dead letters | nothing to write | a paid service, and another account | costs money |
| Drop the oldest waiting run | the newest alert is served | an alert is lost without a word | refusing tells the sender |
| Start failed runs again by themselves | nobody has to look | spends model calls on what just failed three times | a person decides |

## Consequences
- The limit on waiting runs is checked just before a run is queued, so a few at the same moment can go
  over it.
- A run started again uses the server's own Groq key, also when the first one ran on a visitor's.
