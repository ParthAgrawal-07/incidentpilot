# ADR-0044: No follow-up round once the metrics confirm the cause, and v2 on the VM

- **Status:** accepted
- **Date:** 2026-12-20
- **Story:** review follow-up (investigation latency, P1)

## Context

The first live runs took 84.9 s at the median and 388.8 s at p95 on Groq's free tier. Almost all
of that is waiting for the model, under per-minute request and token limits (docs/perf). Two
things made runs longer than they needed to be:

1. When the critic found any claim unsupported, it added a follow-up investigation and a second
   critique (ADR-0016), even when the claims it had verified already named the cause. The
   doubtful claims were usually about symptoms, so the extra round rarely changed the answer and
   always cost two to four model calls.
2. The v2 optimizations (parallel steps with early exit, log templates, caching; ADR-0031) were
   off unless `.env` turned them on, and early exit trusted the model's confidence, so turning
   it on by default was not safe. ADR-0043 changed that: early exit now needs a calibrated
   confidence, which only a telemetry-backed cause reaches.

## Decision

- In round one, if the verified claims already give a report of **high** certainty whose
  service and category the run's telemetry backs, the critic adds no follow-ups. The unsupported
  claims are rejected with the reason "not followed up: ... already confirmed", announced as
  `ClaimRejected` events, and the report is written at once.
- `compose.deploy.yaml` sets `INCIDENTPILOT_OPTIMIZATIONS` to every v2 optimization unless `.env`
  sets it, so the VM runs v2. An empty value in `.env` is still v1. The library default stays v1,
  as ADR-0031 requires, so `make bench-compare` and the tests keep their baseline.

## Alternatives considered

| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| Never follow up | Fewest calls | Loses the second look that rescues a weak but true cause | Follow-ups still run whenever the cause is not confirmed |
| Make v2 the library default | One switch | Breaks ADR-0031's v1 baseline and its tests | Done in the deploy file instead |
| Follow up in the background after the report | Fast first answer | The report changes after people read it | Not worth the confusion |

## Consequences

- Offline, with the critic doubting the two orders claims (`tools/profile_run.py --doubt
  --simulate-groq --concurrency 4`, v1, one run): 10 model calls, 9 steps, about 21,200 prompt
  tokens and 91.3 simulated seconds before; 7 calls, 6 steps, about 14,400 tokens and 48.0 s
  after. With v2 on, the same run exits early in 13.4 s, as before ADR-0043, because the metrics
  back the payments cause.
- A run whose cause is not backed by the metrics follows up exactly as before.
- The live median and p95 need a new `make bench-compare` run with a Groq key.
