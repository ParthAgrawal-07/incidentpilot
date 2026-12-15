# ADR-0004: Demo services and fault injection design

- **Status:** accepted
- **Date:** 2026-12-15
- **Story:** IP-3

## Context
IncidentPilot needs a system to break on purpose (FR-8). The demo is a test fixture: it must be
small (each service under 150 lines), cheap to run (NFR-6), and realistic enough that a
diagnosis has to use evidence.

## Decision
- Four FastAPI services (gateway, orders, payments, inventory) share one application factory
  (`demo/common/app.py`) that adds `/health`, `/metrics`, `/inject-fault`, `/clear-faults`,
  JSON logs with a propagated `X-Trace-Id`, and the fault middleware.
- Six fault types live in one `FaultInjector` per service. Every fault expires
  (`duration_s`, 1 s to 1 h) so a forgotten fault cannot break later runs.
- **Faults leave evidence, not confessions.** No metric, log line or response header says which
  fault is active. IncidentPilot must infer it from latency, errors, memory, slow queries and
  dependency failures, as in a real incident. Only `POST /inject-fault`'s own response echoes it.
- One `Dockerfile` with a `SERVICE` build argument instead of four copies; dependencies come
  from the `demo` group in `uv.lock`.

## Alternatives considered
| Option | Why not |
| --- | --- |
| An existing microservice demo (e.g. a large shop demo) | Far heavier than a 16 GB laptop budget allows, and hard to label ground truth |
| A chaos tool such as Toxiproxy or Chaos Mesh | Covers network faults only, or needs Kubernetes; config and slow-query faults still need code |
| A metric that exposes the active fault | Leaks the answer to the agents and makes the benchmark meaningless |
| One Dockerfile per service | Four near-identical files to keep in sync |

## Consequences
- The services stay tiny; shared behaviour is tested once.
- Benchmark ground truth (IP-5) is recorded outside the services, in `benchmark/faults.yaml`.
- A fault in the shared factory affects all services, so it has its own tests.
