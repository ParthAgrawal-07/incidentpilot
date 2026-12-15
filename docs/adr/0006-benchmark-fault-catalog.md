# ADR-0006: Fault catalog and scenario runner

- **Status:** accepted
- **Date:** 2026-12-15
- **Story:** IP-5

## Context
IncidentPilot is scored on whether it names the right root cause (FR-8, NFR-2). That needs a
fixed set of incidents with known answers that anyone can replay, including bad commits, since
the Code agent has to find a diff and not only a metric.

## Decision
- **`benchmark/faults.yaml` is the ground truth.** Each of the 10 scenarios lists its injection
  steps, the alert it must fire, the true root-cause service, a category and a short gold
  explanation. A typed model (`benchmark/catalog.py`, pydantic, `extra="forbid"`) rejects typos,
  duplicate ids, unknown fault types and unknown alerts.
- **Three kinds of injection step**: an HTTP fault on a service (`fault`), a **bad commit**
  applied as a git patch and rebuilt into the container (`code_change`), and stopping a
  container (`stop_service`). Two scenarios are bad commits.
- **Seven root-cause categories**: code_change, config, application, resource, database,
  network, availability. One scenario (orders timing out on inventory) accepts either service,
  because the evidence honestly points at the link between them.
- **The runner talks to two ports.** `ScenarioRunner` depends on a `Stack` protocol and a
  `LoadGenerator` protocol. The Docker/HTTP/git adapters live in `benchmark/stack.py`, so the
  sequencing, timeouts and cleanup are unit-tested with fakes and no Docker.
- **Clean runs.** Before injecting, the runner waits until Prometheus has no demo alert pending
  or firing, warms up with load, then clears the alert sink. Whatever happens, it stops the load,
  clears faults, reverts patches, rebuilds and restarts what it touched, and keeps undoing even
  if one undo step fails.
- **Results are JSON files** in `benchmark/results/` (git-ignored): status, seconds to alert, the
  matching alert, the whole Alertmanager webhook payload, the injection and the ground truth.
  Later stories feed the payload to IncidentPilot and compare its answer with the ground truth.
- **CI runs every scenario as its own job** when the benchmark, the demo or the alert rules
  change, or by hand. It does not run on every PR, because each scenario needs the whole stack
  for several minutes.

## Alternatives considered
| Option | Why not |
| --- | --- |
| Bad commits as real commits on a branch | The runner would rewrite git history in the developer's checkout; a reversible patch gives the same diff without that risk |
| Chaos tooling (Chaos Mesh, Pumba, toxiproxy) | Needs Kubernetes or extra containers; the demo's own fault injector already covers these faults and fits the 6 GB budget |
| Ground truth in Python code | YAML is easier to review and to extend without touching the runner |
| One CI job running all 10 in a row | About 45 minutes in one job, and one broken scenario hides the rest |

## Consequences
- Patches must keep applying to the demo services. A unit test runs `git apply --check` on each
  one, so a demo change that breaks a bad commit fails `make check`.
- A `code_change` run edits the working tree for a few minutes and puts it back. Run it on a
  clean checkout, not in the middle of your own edits to the same file.
- The benchmark workflow uses about 80 Actions minutes per full run, so it is path-filtered.
