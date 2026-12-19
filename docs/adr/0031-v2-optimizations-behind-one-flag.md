# ADR-0031: v2 optimizations are named and sit behind one flag

- **Status:** accepted
- **Date:** 2026-12-19
- **Story:** IP-24

## Context
Sprint 6 makes IncidentPilot faster and cheaper (IP-25 parallel fan-out and early exit, IP-26
log templates, IP-27 caching) with a hard bar: top-3 accuracy within one point of v1 or better
(NFR on accuracy in `docs/requirements.md`, sprint definition of done). Each optimization must
be measured against an unchanged v1 on the same scenarios, and it must be possible to turn any
one of them off when it hurts accuracy, without reverting code.

## Decision
One setting, `INCIDENTPILOT_OPTIMIZATIONS`, holds a set of names. Each v2 story adds one member
to the `Optimization` enum in `config.py` and changes behaviour only when its member is in the
set (`Settings.optimized`). Empty, the default, is v1. Unknown names are refused at start-up.

The benchmark gets one more system, `core-v2`: the in-process pipeline (as `core`) with every
member of `Optimization` on. `core` always runs with none, whatever the environment says.
`make bench-compare` scores both on the 15 nightly scenarios with one repeat and prints
`benchmark/v2_compare.py`'s table: median and p95 time, tokens, cost, top-1 and top-3
accuracy, citation validity, and whether v2 kept top-3 accuracy within one point.

The v1 profile comes from `tools/profile_run.py`, an offline run of the real pipeline with a
scripted model and tools, recorded by py-spy (`make profile`, `docs/perf/`).

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| One boolean `v2` flag | Simplest | Cannot isolate the optimization that costs accuracy | We need per-optimization ablations |
| A boolean setting per optimization | Familiar | Settings grow per story; "all of v2" must be listed by hand | The enum gives "all" for free |
| A git branch or tag for v1 | No flag code | v1 cannot run in the same bench process; drifts as main moves | The tag stays as a reference only |
| Profile a live run | Real latency mix | Needs Groq and the stack; dominated by network waits | The offline run isolates our own CPU time |

## Consequences
- Every v2 story adds an enum member, a test that the system is unchanged with it off, and a
  `make bench-compare` table in its PR.
- `core-v2` changes as stories land, so a bench-compare result is tied to its commit; the
  results file records the systems and settings.
- `make bench-compare` needs Groq and the stack, so its numbers come from Parth's runs; CI
  checks the harness with unit tests only.
