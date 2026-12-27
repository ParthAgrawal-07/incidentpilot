# Several workers and API processes

Runs are checkpointed in Postgres and leased from Redis, so any worker can run or resume any
run. Workers drain when stopped, say they are alive, and the API reports readiness (ADR-0049). An API
process keeps nothing between requests that another one needs (ADR-0056).

## Deployment

```mermaid
flowchart LR
    lb[Load balancer: Caddy on the VM with APIS=2] --> api1[API]
    lb --> api2[API]
    api1 & api2 --> pg[(Postgres: runs, checkpoints, audit)]
    api1 & api2 --> rd[(Redis: queue, leases, heartbeats, limits, demo board)]
    w1[Worker 1] & w2[Worker 2] & w3[Worker 3] --> rd
    w1 & w2 & w3 --> pg
```

## A worker stopped during a run

```mermaid
sequenceDiagram
    participant D as Docker
    participant W1 as Worker 1
    participant Q as Redis queue
    participant S as Postgres
    participant W2 as Worker 2
    D->>W1: SIGTERM
    W1->>W1: let the run finish, up to the drain time
    alt finished in time
        W1->>S: save the finished run
        W1->>Q: complete
    else still running
        W1->>W1: cancel the run
        W1->>Q: release the claim
        W2->>Q: claim the run
        W2->>S: load the checkpoint, skip finished steps
    end
    W1->>Q: remove its heartbeat
    D->>W1: exits before the stop grace period ends
```

| Check | Answers | Used by |
| --- | --- | --- |
| `GET /healthz` | the process is up | Docker healthcheck |
| `GET /readyz` | Postgres and Redis answer; live workers | a load balancer, people |
