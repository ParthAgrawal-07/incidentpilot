# ADR-0049: Several workers and API processes, with drain, heartbeats and readiness

- **Status:** accepted
- **Date:** 2026-12-20
- **Story:** review follow-up (high availability and horizontal scaling, P2)

## Context

Runs already survive a crashed worker: they are checkpointed in Postgres and leased from a
Redis queue (ADR-0010), and an expired lease is recovered by any worker. Three things still
stood in the way of running more than one copy:

1. A worker stopped by a deploy (SIGTERM) finished its loop only after the current run, which
   can take minutes, so Docker killed it after 10 s and the run waited a whole lease before
   another worker picked it up.
2. Nothing told an operator or a load balancer how many workers were alive, or whether an API
   process could reach Postgres and Redis; `/healthz` only says the process is up.
3. The sign-in and demo rate limits hashed visitors with a salt made in each API process, so
   two API replicas counted separately and let a visitor through twice as often.

## Decision

- **Drain on stop.** When asked to stop during a run, a worker gives it
  `INCIDENTPILOT_WORKER_DRAIN_S` (25 s) to finish, then cancels it and releases its claim, so
  another worker resumes it at once from its last checkpoint. The deploy gives the worker a
  40 s stop grace period, which a test keeps longer than the drain.
- **Heartbeats.** Each worker writes a Redis key with an expiry three leases long, named by
  host and process, every renewal period, and deletes it when it stops. A crashed worker's key
  expires.
- **Readiness.** `GET /readyz` pings Postgres and Redis (2 s each) and lists live workers. It
  answers 503 when a store does not answer; no live worker is still ready, since the API
  queues runs for later. `/healthz` stays the liveness check.
- **Shared, daily salt.** Rate-limit hashes use a salt kept in Redis (via the idempotency
  store, set-if-absent), made by the first process each UTC day. Every replica counts alike
  and an old hash still cannot be traced to anyone.
- Scaling workers on the VM is `make deploy-up WORKERS=N` (Compose's `--scale`). Each takes up to
  768 MB, so a second worker needs a larger VM than the t4g.medium.

## Alternatives considered

| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| Wait for the whole run on SIGTERM | Simple | Deploys hang for minutes, or Docker kills the worker anyway | A bounded drain plus a release resumes the run elsewhere |
| Worker liveness over HTTP | Docker can restart a stuck worker | A web server in each worker | The Redis heartbeat gives the same answer to the API and to people |
| Kubernetes with autoscaling | Rolling updates, scaling on queue depth | Not what this deploy is; costs more | The pieces here (drain, readiness, shared state) are what Kubernetes would need anyway |
| Salt from a configured secret | No Redis read | One more secret; never rotates | The daily shared salt rotates by itself |

## Consequences

- Workers and API processes can be added and removed while runs are in flight; at most one
  step is repeated when a run moves between workers (steps are checkpointed after each).
- Postgres and Redis are still one instance each on the VM. True high availability needs
  managed, replicated stores (for example RDS Multi-AZ and ElastiCache with a replica) and two
  VMs behind a load balancer using `/readyz`. Those cost money and are an operator decision.
- The public demo keeps its in-progress state in the API process, so the demo should run with
  one API process; the rest of the API holds no state between requests. (Changed by
  [ADR-0056](0056-several-api-processes-behind-a-load-balancer.md).)
