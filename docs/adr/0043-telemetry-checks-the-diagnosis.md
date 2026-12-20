# ADR-0043: The run's own telemetry checks the diagnosis, its category and its confidence

- **Status:** accepted
- **Date:** 2026-12-20
- **Story:** review follow-up (diagnostic accuracy, P0)

## Context

The first live numbers (10 nightly scenarios, before the ADR-0039 fixes) were 70% top-1
service accuracy but only 30% top-1 root-cause accuracy: the report usually named the right
service and the wrong kind of fault, and in cascades it often named the alerting service, which
only failed because a service it calls failed. The report's confidence was the model's own
number, which says 0.9 about a symptom as readily as about the cause, so early exit
(ADR-0032) could stop a run on a wrong answer, and a fix could be proposed for it.

Two gaps made this worse:

1. The metrics agent asked only for the golden signals (error ratio, p95, memory, up). The demo
   also exports `db_query_duration_seconds` and `dependency_errors_total{target, reason}`, the
   two series that separate a database fault from an application fault and a network fault from
   a failing dependency. Nobody asked for them.
2. Everything the model got wrong reached the report, because nothing checked a claim's
   category or causal role against the evidence the run already held.

## Decision

The evidence store is read a second time, without a model, and the report is built against it.

- **More discriminating evidence.** The metrics agent also asks for the p95 database query time
  and failed calls by target and reason. Prompt `metrics/v3` says which signal decides which
  category.
- **Signals** (`domain/telemetry.py`). Each metric series, log line and commit becomes a typed
  signal (errors, latency, slow queries, memory growth, down, a timed-out or failing call to a
  named service, a configuration error, a commit in the two hours before the alert), read only
  from the observation's own query and summary. Where a metric series exists, log lines of the
  same kind are ignored, so a few error lines from a healthy service are not a fault.
- **Causes and symptoms** (`domain/causal.py`). A service whose trouble is explained by a failing
  service it calls is a symptom, unless it also shows something it cannot inherit (slow queries,
  memory growth, being down, a configuration error). A timed-out call to a healthy service is a
  network fault (either end is accepted). A failing dependency with no metrics and no logs is
  *silent*. Every other unhealthy service is a hypothesis, and its own signals decide the
  category, in a fixed order: down, recent change, configuration error, memory growth, slow
  queries, timeout, application. With two faults at once, the one whose signals explain the
  alert ranks first.
- **Ranking** (`domain/ranking.py`). A finding the telemetry agrees with gains up to 3 points; one
  about a symptom loses 3 and leaves the front tier even if the critic called it a cause. A claim
  the critic verified but was unsure about can be named when the telemetry backs its service and
  category at 0.7 or more.
- **Category correction** (`review.reconcile`). Where the telemetry backs one category for the
  claim's own service at 0.7 or more, the claim keeps its words and evidence and takes that
  category. The report lists every correction.
- **Calibrated confidence** (`domain/confidence.py`). `confidence` is now built from checkable
  facts (telemetry agreement, critic role, independent sources, the lead over the next
  explanation, contradictions), with the model's number worth 0.1 at most and kept in
  `model_confidence`. Four levels: `high` (0.75+), `medium` (0.5+), `low` (0.2+) and
  `insufficient_evidence`.
- **Abstaining.** No cause is named when the best claim is disputed, when the only explanation
  runs through a silent dependency, or when the calibrated confidence is under 0.2. The report
  says why in `insufficient_reasons`.
- **Remediation guard.** A patch is proposed only for a `high` or `medium` code-change cause backed
  by a commit or diff, which the telemetry neither calls a symptom nor clearly places elsewhere.
  Configuration guidance needs `high` or `medium`. Early exit now compares the calibrated
  confidence with its bar, so a model sure of a symptom no longer ends a run early.

## Alternatives considered

| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| Better prompts only | No new code | Still trusts the model's category and confidence; no way to abstain on evidence | Tried in ADR-0039; the category gap stayed |
| Let the telemetry name causes no model claimed | Higher accuracy offline | A claim nobody verified reaches the report, against ADR-0014 | Telemetry re-ranks, corrects and abstains; it never invents a cause |
| Learn the weights from the benchmark | Fitted calibration | 79 scenarios, one demo, overfits; the live labels need the Groq key | Fixed, documented weights; checked offline, to be checked live |
| A second model call to judge causality | Flexible | More latency and cost, and still an uncalibrated number | Deterministic rules are free and testable |

## Consequences

- `make bench-offline` scores the deterministic part on all 79 scenarios in seconds, against a
  simulation of the demo's telemetry (see `benchmark/offline.py` for what it models and what it
  assumes). It cannot replace `make bench`; the live numbers still need a run with a Groq key.
- Reports carry `certainty`, `model_confidence`, `confidence_reasons`, `insufficient_reasons`,
  `telemetry` and `adjustments`. Older stored reports read back with these empty.
- Fewer runs exit early (only telemetry-backed causes clear 0.85), so the median time may rise
  slightly where the model alone was confident. A run that would have exited on a symptom now
  goes on and gets it right.
- Fewer fixes are proposed: a code-change claim with no commit behind it gets none.
- The signal thresholds (5% errors, 0.4 s p95, 0.15 s query p95, 1.4x and 40 MB memory growth,
  0.02 failed calls per second) suit the demo. Another system needs its own values, which belong
  in configuration before IncidentPilot watches one.
