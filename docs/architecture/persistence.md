# Checkpoints and workers (IP-8)

Runs are saved to Postgres after every change and handed to workers through a Redis queue.
A worker holds a lease on the run it is working on and renews it; if the worker dies, the
lease runs out, the run goes back on the queue, and the next worker resumes it. See
[ADR-0010](../adr/0010-checkpoints-and-run-queue.md) for the reasoning.

## Postgres tables

```mermaid
erDiagram
    runs {
        uuid id PK
        uuid incident_id "nullable, indexed"
        varchar status "indexed: pending, running, ..."
        jsonb document "the run's header: budget, usage, status, prompts, approval"
        varchar owner "the claim token allowed to write (fencing)"
        boolean dispatch_pending "saved but not yet queued"
        timestamptz created_at
        timestamptz updated_at
    }
    run_steps {
        uuid run_id PK
        varchar step_id PK
        int position "order in the graph"
        jsonb definition "the Step"
        jsonb state "its StepState, without findings and evidence"
    }
    run_findings {
        uuid run_id PK
        varchar step_id PK
        int position PK
        jsonb item "one Finding"
    }
    run_evidence {
        uuid run_id PK
        varchar step_id PK
        int position PK
        jsonb item "one Evidence"
    }
    step_results {
        varchar key PK "run id : step id"
        jsonb result "StepResult: output and findings"
        timestamptz created_at
    }
    runs ||--o{ run_steps : "one per graph step"
    run_steps ||--o{ run_findings : ""
    run_steps ||--o{ run_evidence : ""
    runs ||--o{ step_results : "key starts with the run id"
```

A run is stored as rows (IP-36, [ADR-0030](../adr/0030-incremental-checkpoints-in-rows.md)):
its header in `runs.document`, one `run_steps` row per step, and each step's findings and
evidence in rows of their own. `run_rows.to_rows` and `from_rows` convert between the two and
a property test checks they round-trip. Every row is stored as model JSON, so the schema does
not change when a model gains a field. A save writes the header only if it changed and
rewrites only the steps whose content changed since this store last wrote or read the run
(it keeps a digest per row), so a long run does not rewrite every earlier step's evidence.
`status` and `incident_id` are copied out for queries.

A step result is written once (`ON CONFLICT DO NOTHING`); the first writer wins, which is what
makes a step idempotent across workers. It duplicates the step's output and evidence on
purpose: it is what a resumed worker reuses if it crashed after the step finished but before
the run was saved. Migrations live in `src/incidentpilot/adapters/postgres/migrations` and a
test checks they match `tables.py`.

## Redis keys

| Key | Type | Holds |
| --- | --- | --- |
| `incidentpilot:runs:pending` | list | run ids waiting for a worker, oldest first |
| `incidentpilot:runs:processing` | list | run ids a worker has claimed |
| `incidentpilot:runs:lease:{run id}` | string with expiry | the holder's random token |

Every operation is one Lua script, so the lists and the lease always change together:

| Operation | Script does |
| --- | --- |
| claim | move the first pending id to processing and `SET lease NX PX ttl`; if the run is already leased (queued twice), drop this copy |
| renew | `PEXPIRE` the lease if it still holds this worker's token |
| complete | if the token matches: delete the lease, remove the id from processing |
| release | as complete, then push the id back to the front of pending |
| recover | move every processing id without a lease back to pending |

## Classes

```mermaid
classDiagram
    direction LR

    class Worker {
        +float lease_ttl_s
        +float renew_every_s
        +submit(run)
        +run_once() Run
        +run_forever(stop) int
    }
    class RunQueue {
        <<port>>
        +enqueue(run_id)
        +claim(ttl_s, wait_s) Claim
        +renew(claim, ttl_s) bool
        +complete(claim) bool
        +release(claim) bool
        +recover() list~UUID~
    }
    class Claim {
        <<frozen dataclass>>
        +UUID run_id
        +str token
    }
    class StateStore {
        <<port>>
        +save_run(run)
        +load_run(id) Run
        +load_runs(ids) Run[]
        +get_step_result(key) StepResult
        +put_step_result(key, result)
    }
    class DagScheduler {
        +execute(run) Run
    }
    class RedisRunQueue
    class InMemoryRunQueue
    class PostgresStateStore
    class InMemoryStateStore

    Worker --> RunQueue
    Worker --> StateStore
    Worker --> DagScheduler
    DagScheduler --> StateStore : checkpoints
    RunQueue ..> Claim
    RunQueue <|.. RedisRunQueue
    RunQueue <|.. InMemoryRunQueue
    StateStore <|.. PostgresStateStore
    StateStore <|.. InMemoryStateStore
```

`bootstrap.worker_runtime()` wires a `Worker` to Postgres and Redis and applies migrations.
Both adapters pass the same contract tests as their in-memory twins (`tests/support/contracts.py`).

## A worker dies mid-run

```mermaid
sequenceDiagram
    autonumber
    participant Q as Redis queue
    participant A as Worker A
    participant DB as Postgres
    participant B as Worker B

    A->>Q: claim (lease for ttl)
    A->>DB: load run
    loop while running
        A->>Q: renew lease (every ttl / 3)
        A->>DB: save run after each change, put step result
    end
    Note over A: process killed mid-step
    Note over Q: lease expires after ttl
    B->>Q: recover: run back to pending
    B->>Q: claim (new lease)
    B->>DB: load run (status RUNNING)
    B->>DB: get step result for each finished step: reuse it
    Note over B: the interrupted step starts again
    B->>DB: save run SUCCEEDED
    B->>Q: complete (remove from queue)
```

If a worker cannot renew its lease (it was too slow, or Redis said the lease belongs to
someone else), it cancels its own execution and leaves the run to be recovered. The
integration test `tests/integration/test_worker_recovery.py` kills a worker process with
SIGKILL in the middle of a step and checks that a new worker finishes the run without
running the finished steps again.
