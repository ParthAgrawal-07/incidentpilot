# HTTP API and alert webhook (IP-14)

The API is a driving adapter: routes turn HTTP into calls on `RunService`, which plans a run,
saves it and queues it for a worker (ADR-0015).

## Classes

```mermaid
classDiagram
    direction LR
    class RunService {
        +start(alert, key, budget) Started
        +get(run_id) Run
        +from_alertmanager(payload) WebhookResult
    }
    class IdempotencyStore {
        <<port>>
        +remember(key, value, ttl_s) str?
        +forget(key, value)
    }
    class InMemoryIdempotencyStore
    class RedisIdempotencyStore
    class Planner
    class StateStore { <<port>> }
    class RunQueue { <<port>> }
    class ProblemError {
        +int status
        +str slug
        +str title
    }
    RunService --> Planner
    RunService --> StateStore
    RunService --> RunQueue
    RunService --> IdempotencyStore
    IdempotencyStore <|.. InMemoryIdempotencyStore
    IdempotencyStore <|.. RedisIdempotencyStore
```

## Starting a run

```mermaid
sequenceDiagram
    autonumber
    participant C as Client or Alertmanager
    participant API as api (FastAPI)
    participant S as RunService
    participant I as IdempotencyStore
    participant P as Planner
    participant St as StateStore
    participant Q as RunQueue
    participant W as Worker

    C->>API: POST /v1/runs (Idempotency-Key)
    API->>S: start(alert, key, budget)
    S->>I: remember(key, run id + body digest)
    alt key is new
        S->>P: plan(alert)
        S->>St: save(run)
        S->>Q: enqueue(run id)
        API-->>C: 202 Accepted, Location
    else same body seen before
        API-->>C: 200 OK, Idempotent-Replayed: true
    else different body
        API-->>C: 422 problem+json
    end
    W->>Q: lease
    W->>St: load, run steps, save
    C->>API: GET /v1/runs/{id}/report
    API-->>C: findings, root cause, evidence, verified report
```

Once the critic has run (IP-15), the report's `reviewed` is true, its findings and root cause
are the verified ones, and `verified` holds the full `RootCauseReport` with rejected claims and
a timeline. `GET /v1/runs/{id}/report.md` returns the same report as Markdown.

## Webhook decisions

```mermaid
flowchart TD
    req[POST /v1/webhooks/alertmanager] --> secret{secret set?}
    secret -- no --> e503[503 webhook-disabled]
    secret -- yes --> sig{signature header?}
    sig -- yes --> hmac{HMAC matches?}
    sig -- no --> bearer{bearer matches?}
    hmac -- no --> e401[401 unauthorized]
    bearer -- no --> e401
    hmac -- yes --> parse{valid payload?}
    bearer -- yes --> parse
    parse -- no --> e422[422 problem+json]
    parse -- yes --> each[for each alert]
    each --> firing{firing with alertname and service?}
    firing -- no --> ignored[ignored, with reason]
    firing -- yes --> start[start run, key = fingerprint + startsAt]
    start --> e202[202 with run ids, duplicates marked]
```
