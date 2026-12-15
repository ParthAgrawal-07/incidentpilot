# ADR-0010: Checkpoints in Postgres, a leased run queue in Redis

- **Status:** accepted
- **Date:** 2026-12-15
- **Story:** IP-8

## Context
Investigations take minutes and call slow, flaky services. A crashed or redeployed worker
must not lose a run or repeat work it already paid for in tokens (FR-2, NFR-10). Several
workers may run at once, and two of them must never work on the same run. The scheduler from
IP-7 already saves every change through the `StateStore` port and reuses step results stored
under an idempotency key; this story makes that storage durable and adds the queue.

## Decision
- **Checkpoints: Postgres, run stored whole as JSONB.** `PostgresStateStore` (SQLAlchemy 2
  Core on asyncpg) upserts one `runs` row per save, with `status` and `incident_id` copied out
  for queries, and inserts each step result once into `step_results`
  (`ON CONFLICT DO NOTHING`, first writer wins). Schema changes go through Alembic; the
  migrations ship inside the package and `worker_runtime()` applies them at start.
- **Queue: Redis lists plus one lease key per run.** `RedisRunQueue` keeps `pending` and
  `processing` lists. A claim moves an id to `processing` and sets
  `lease:{run}` to a random token with `SET NX PX`, both in one Lua script. Renew, complete,
  release and recover check the token inside Lua scripts too. A lease that is not renewed
  expires, and `recover` (run by every worker at start and once per lease period) puts the
  run back.
- **New port `RunQueue`** (with `Claim`) in the domain, and an `InMemoryRunQueue` with the same
  rules for unit tests. Both adapters pass shared contract tests.
- **`Worker` in the orchestrator:** claims a run, renews the lease every `ttl / 3` in a
  background task, executes it with the scheduler, then completes the claim. If a renewal says
  the lease is gone, it cancels the execution. On shutdown it releases the run to the front of
  the queue. An unexpected error (a bug, not a step failure) takes the run off the queue so it
  cannot loop forever.
- **Delivery is at least once.** A step interrupted by a crash runs again; finished steps do
  not. Handlers with outside effects must use the idempotency key (ADR-0009).

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| Normalised tables (runs, steps, findings, evidence) | SQL over every field | A migration for every model change; many writes per checkpoint | JSONB keeps one write per checkpoint; the queried fields are columns |
| Queue in Postgres (`SELECT ... FOR UPDATE SKIP LOCKED`) | One less service | Lease expiry and wake-ups need polling and extra code; the story asks for Redis | Redis gives expiring leases for free |
| Redis Streams with consumer groups | Built-in pending list and claiming of stale messages | Ids, acks and `XAUTOCLAIM` are harder to read and test; a run, not a message, is the unit of work | Lists and a lease key are simpler and enough |
| `BLMOVE` to claim, then set the lease | Blocks instead of polling | Recovery can see a claimed run before its lease exists and hand it out again (found by the two-worker integration test) | Claim in one Lua script and poll every 100 ms while waiting |
| Celery or RQ | Mature workers | A framework around a small loop; hides the leasing this project should show | Own worker, about 150 lines, fully tested |

## Consequences
- A worker that is paused longer than its lease (for example a long GC pause) can still write
  one stale checkpoint after another worker took over. The lease is checked every `ttl / 3`
  and execution stops as soon as it is lost; fencing tokens on writes would close the gap and
  are left for later.
- Redis must be a single node (scripts build keys from one prefix).
- Coverage of the Postgres and Redis adapters is measured by the integration tests (gate 90%),
  not by the unit test gate.
- The crash test runs a real worker process and kills it with SIGKILL, so CI checks resume,
  not only the in-memory model of it.
