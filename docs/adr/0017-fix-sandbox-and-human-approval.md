# ADR-0017: Fixes are tested in a locked-down container and only a person can approve them

- **Status:** accepted
- **Date:** 2026-12-16
- **Story:** IP-16 (Fix agent, sandbox and human approval)

## Context
When the critic's report says a code change caused the incident, the next useful thing is a
patch. A patch written by a model is untrusted code: it may be wrong, it may hang, and it may
try to reach the network or the host. It must be tested somewhere that limits what it can do,
and it must never reach a real branch without a person saying so. The run model already has a
`WAITING_APPROVAL` status (ADR-0008) that nothing used yet.

Lessons from my earlier Remote Code Runner project apply directly: limits set by the program
itself (`setrlimit`) are easy to get wrong and do not stop network access; a wall-clock
timeout has to be enforced from outside the process; and isolation has to cover the file
system, the network, processes and memory together, or the gaps are where things escape.

## Decision
- **A separate fix step, only for code changes.** With `INCIDENTPILOT_FIX_ENABLED`, the
  critic adds a `fix` step after its final report when the category is `code_change` and a
  service is named. The fix agent reads that service's code (`CodebasePort`), asks the model
  for a unified diff limited to the service module and `demo/common`, applies it in memory
  (one repair try if the diff does not apply), and runs the demo tests in the sandbox.
- **The sandbox is a fresh Docker container per run**, driven through the Engine HTTP API
  (`SandboxPort`, `DockerSandbox`): no network (`NetworkMode: none`), read-only root file
  system, user `nobody`, every capability dropped, `no-new-privileges`, 1 CPU, 512 MB memory
  with no swap, a process limit, small `tmpfs` mounts for `/work` and `/tmp` only, no volumes
  or bind mounts, killed at 120 s and always removed. Files go in as a tar in an environment
  variable, so no writable layer or copy step is needed. Docker enforces every limit from
  outside the process; the tests in `tests/integration/test_docker_sandbox.py` check each one
  against a real daemon.
- **A passing fix pauses the run.** The fix step's result is marked `needs_approval`; when the
  run would otherwise finish, the scheduler moves it to `WAITING_APPROVAL` and emits
  `ApprovalRequested`. A failing or missing fix ends the run as before, with the attempt kept
  in the step's output.
- **Only a person, through the API, decides.** `POST /v1/runs/{id}/approve` and `/reject`
  need a bearer token (`INCIDENTPILOT_APPROVAL_TOKEN`; the routes are off without one) and
  record who decided, when and why. One decision per run, claimed atomically. Approval
  re-reads the code, re-applies the tested patch (refusing if the code moved), then opens a
  change request: a draft GitHub PR when a token and repo are set, else a local branch made
  in a temporary worktree. Nothing is ever merged.
- **Code enforces the boundary.** An import-linter contract forbids `agents` and
  `orchestrator` from importing the approval use case, the change-request adapters or their
  port. No model output can approve a fix or reach GitHub, whatever it says.

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| `setrlimit` and a subprocess on the host | No Docker needed | No network or file-system isolation; limits set from inside | The gaps I hit in Remote Code Runner |
| Docker SDK for Python | Familiar API | Another dependency for six HTTP calls | httpx is already here and testable with `MockTransport` |
| gVisor or Firecracker | Stronger isolation | Extra runtime to install and operate | Right for multi-tenant; overkill for a demo repo, noted below |
| Copy files with `docker cp` / a volume | Larger workspaces | Needs a writable layer or host path | Environment-variable tar fits the demo and keeps root read-only |
| Approve by a chat command or the model | Fewer steps | A prompt injection could approve | Approval is an authenticated HTTP call, outside every agent |
| Push straight to `main` | Faster | No review | Draft PR or local branch only; a person merges |

## Consequences
- The API process (not the worker) needs git and, for GitHub, a token that can push branches
  and open PRs on one repository. The worker that runs fixes needs the Docker socket.
- Access to the Docker socket is equivalent to root on that host. In production the sandbox
  should use a rootless or dedicated Docker daemon, or a stronger runtime such as gVisor.
- The sandbox image (`make sandbox-image`) holds only the demo's locked dependencies and
  pytest; fixes are tested against those, not the full project.
- A run can now stay in `WAITING_APPROVAL` indefinitely; it ends only when a person decides.
