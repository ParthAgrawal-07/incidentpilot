# Fix, sandbox and human approval (IP-16)

When the critic's report blames a code change in a named service, a fix step proposes a patch
and tests it in a locked-down container. A passing fix pauses the run until a person approves
or rejects it through the API (ADR-0017). Nothing is merged automatically.

## Classes

```mermaid
classDiagram
    direction LR
    class FixAgent {
        +action = "fix"
        +__call__(ctx) StepResult
    }
    class CodebasePort {
        <<port>>
        +workspace(service) Workspace?
    }
    class SandboxPort {
        <<port>>
        +run(job) SandboxResult
    }
    class ChangeRequestPort {
        <<port>>
        +open(request) ChangeRequest
    }
    class RepoCodebase
    class DockerSandbox
    class LocalGitChangeRequest
    class GitHubChangeRequest
    class FixReview {
        +CodebasePort codebase
        +ChangeRequestPort change_requests
    }
    class RunService {
        +decide(run_id, decision, approver, comment) Run
    }
    class Approval {
        +Decision decision
        +str approver
        +str comment
        +datetime decided_at
        +str step_id
        +ChangeRequest change_request
    }
    FixAgent --> CodebasePort
    FixAgent --> SandboxPort
    CodebasePort <|.. RepoCodebase
    SandboxPort <|.. DockerSandbox
    ChangeRequestPort <|.. LocalGitChangeRequest
    ChangeRequestPort <|.. GitHubChangeRequest
    GitHubChangeRequest --> LocalGitChangeRequest
    RunService --> FixReview
    FixReview --> CodebasePort
    FixReview --> ChangeRequestPort
    RunService ..> Approval : records
    RunService --> IncidentMemory : remember
```

`agents` and `orchestrator` may not import the change-request port, its adapters or the
approval use case (an import-linter contract), so no agent can approve or open a PR.

## From report to decision

```mermaid
sequenceDiagram
    autonumber
    participant Cr as critic step
    participant F as fix step
    participant Cb as RepoCodebase
    participant M as LLM
    participant Sb as DockerSandbox
    participant Sc as scheduler
    participant P as person
    participant API as approve / reject
    participant CR as change request

    Cr->>Sc: report (code_change, service) + new step "fix"
    Sc->>F: run fix step
    F->>Cb: workspace(service)
    F->>M: FIX task: report, evidence, editable files
    M-->>F: unified diff + rationale
    F->>F: apply patch in memory (one repair try)
    F->>Sb: run demo tests on patched files
    Sb-->>F: passed / failed, output, timed out, out of memory
    alt tests pass
        F-->>Sc: proposal, needs_approval
        Sc->>Sc: run to WAITING_APPROVAL, ApprovalRequested
        P->>API: approve (bearer token)
        API->>Cb: re-read code, re-apply patch
        API->>CR: branch + draft PR (or local branch)
        API->>API: record Approval, run ends
        API->>API: remember the incident as human-confirmed (ADR-0026)
    else tests fail or no patch
        F-->>Sc: attempt kept in output
        Sc->>Sc: run ends as usual
    end
```

## The sandbox

| Setting | Value |
| --- | --- |
| Network | none (`NetworkMode: none`, `NetworkDisabled`) |
| Root file system | read-only |
| Writable | `/work` (64 MB tmpfs, the files under test), `/tmp` (16 MB tmpfs, noexec) |
| User | `65534:65534` (nobody), all capabilities dropped, `no-new-privileges` |
| CPU / memory / processes | 1 CPU, 512 MB with no swap, 128 processes |
| Namespaces | own IPC (`IpcMode: none`) and cgroup namespace; an init process reaps children |
| Under memory pressure | killed first (`OomScoreAdj: 1000`) |
| Output | at most 1 MiB kept by Docker and read back (ADR-0046) |
| Timeout | 120 s wall clock, then `SIGKILL` |
| Checked before start | the created container is inspected; a dropped or changed isolation setting refuses the run (ADR-0046) |
| Lifetime | one container per run, always removed |

The image is built with `make sandbox-image` from `sandbox/Dockerfile`: Python 3.12, the
demo's locked dependencies and pytest, nothing else.
