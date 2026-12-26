# HTTP API and alert webhook (IP-14)

The API is a driving adapter: routes turn HTTP into calls on `RunService`, which saves
a run and queues it. A worker plans it first ([ADR-0051](../adr/0051-plan-in-the-worker.md)), so
no request waits for a model.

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
    class StateStore { <<port>> }
    class RunQueue { <<port>> }
    class ProblemError {
        +int status
        +str slug
        +str title
    }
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
    participant St as StateStore
    participant Q as RunQueue
    participant W as Worker

    C->>API: POST /v1/runs (Idempotency-Key)
    API->>S: start(alert, key, budget)
    S->>I: remember(key, run id + body digest)
    alt key is new
        S->>St: save(run with the step "plan")
        S->>Q: enqueue(run id)
        API-->>C: 202 Accepted, Location
    else same body seen before
        API-->>C: 200 OK, Idempotent-Replayed: true
    else different body
        API-->>C: 422 problem+json
    end
    W->>Q: lease
    W->>St: load, run "plan", add the planned steps, run them, save
    C->>API: GET /v1/runs/{id}/report
    API-->>C: findings, root cause, evidence, verified report
```

A request that takes over 30 s is answered with 504 `request-timeout`, except the event stream,
approving or rejecting a fix and deleting an account (ADR-0052).

`GET /v1/account/runs` and `GET /v1/audit` are read in pages: follow the `Link` header's
`rel="next"` address until there is none (ADR-0054).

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

## Approving or rejecting a fix (IP-16)

`POST /v1/runs/{id}/approve` and `POST /v1/runs/{id}/reject` take
`{"approver": "...", "comment": "..."}` and an `Authorization: Bearer` token. The decision is
made by `RunService.decide`; see [fix-and-approval.md](fix-and-approval.md) for the full flow.

```mermaid
flowchart TD
    req[POST approve or reject] --> tok{approval token set?}
    tok -- no --> e503a[503 approvals-disabled]
    tok -- yes --> auth{bearer matches?}
    auth -- no --> e401[401 unauthorized]
    auth -- yes --> found{run exists?}
    found -- no --> e404[404 run-not-found]
    found -- yes --> wait{waiting for approval<br/>and first decision?}
    wait -- no --> e409[409 not-waiting]
    wait -- yes, reject --> ok[200 run, approval recorded]
    wait -- yes, approve --> on{fixes enabled?}
    on -- no --> e503f[503 fixes-disabled]
    on -- yes --> cr{patch still applies and<br/>change request opened?}
    cr -- no --> e502[502 change-request-failed, run still waits]
    cr -- yes --> ok
```

`GET /v1/runs/{id}` includes `fix`: the proposal, the sandbox result and the decision, once a
fix step has succeeded.

## Following a run live (IP-22)

`GET /v1/runs/{id}/events` streams the run's events as server-sent events: every event so far,
then new ones as workers write them, with a keep-alive comment every 15 seconds and an `end`
event once the run has ended. A run waiting for a decision on its fix stays open until the
decision. Send `Last-Event-ID` to resume. It answers 404 for an unknown run and 503 when the
server keeps no events. `/ui?run=<id>` is the page that reads it. Diagrams:
[live-events.md](live-events.md), design: [ADR-0024](../adr/0024-live-run-events-and-run-page.md).
