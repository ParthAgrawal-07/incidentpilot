# Access and audit

Named keys with roles decide who may start runs, decide fixes and read the audit log, and
every such request, allowed or not, is recorded (ADR-0048).

## Classes

```mermaid
classDiagram
    class Role {
        <<enumeration>>
        VIEWER
        RESPONDER
        APPROVER
        ADMIN
    }
    class Action {
        <<enumeration>>
        READ_RUNS
        START_RUNS
        DECIDE_FIXES
        READ_AUDIT
    }
    class Member {
        name
        team
        role: Role
        key_sha256
        can(action) bool
    }
    class AccessList {
        members
        member(key) Member
    }
    class AuditEvent {
        at
        actor
        role
        team
        action
        target
        outcome
        detail
    }
    class AuditLog {
        <<port>>
        record(event)
        recent(limit, actor, action)
    }
    class PostgresAuditLog {
        check() AuditCheck
    }
    class Seal {
        number
        value
    }
    class InMemoryAuditLog
    AccessList o-- Member
    Member --> Role
    AuditLog <|.. PostgresAuditLog
    PostgresAuditLog --> Seal : one per event, over the one before
    AuditLog <|.. InMemoryAuditLog
    RunService --> AuditLog : audit
    API --> AccessList : require(action)
    API --> AuditLog : record
```

## Approving a fix with a key

```mermaid
sequenceDiagram
    participant P as Person
    participant A as API
    participant L as AccessList
    participant S as RunService
    participant G as AuditLog
    P->>A: POST /v1/runs/{id}/approve, Bearer key
    A->>L: member(key), compared by hash
    alt unknown key or role below approver
        A->>G: record denied
        A-->>P: 401 or 403
    else approver or admin
        A->>S: decide(run, approved, member.name)
        S-->>A: decided run
        A->>G: record allowed, actor = member.name
        A-->>P: 200 with the approval
    end
```

| Role | Read runs | Start runs | Decide fixes | Read the audit log |
| --- | --- | --- | --- | --- |
| viewer | yes | | | |
| responder | yes | yes | | |
| approver | yes | yes | yes | |
| admin | yes | yes | yes | yes |

Without an access list everyone may start runs on a laptop and nobody may in production
(ADR-0050).

## A person's rows in Postgres

Row level security (ADR-0059). The role has no login and can reach four tables only.

```mermaid
sequenceDiagram
    participant A as AccountService
    participant S as PostgresAccountStore
    participant D as Postgres
    A->>S: runs(account)
    S->>D: begin, then set the role incidentpilot_person and incidentpilot.account
    S->>D: select from account_runs
    D->>D: policy own_rows: account_id = incidentpilot.account
    D-->>S: that person's rows only
    S->>D: commit, which also forgets the role and the person
```

| Table | The role may see and change |
| --- | --- |
| `accounts` | the row of the account, session or email address named |
| `sessions` | the sessions of that account, or the one session named |
| `account_runs` | that account's history |
| `runs` | the ids of the runs in that history, only to delete them |

## Reading a run

A private run (ADR-0071) is only there for the person who started it.

```mermaid
sequenceDiagram
    participant C as Visitor
    participant A as API
    participant S as RunService
    participant P as AccountService
    C->>A: GET /v1/runs/{id}/report
    A->>S: get(id)
    alt no such run
        A-->>C: 404 run-not-found
    else an ordinary run
        A-->>C: 200, for anyone with the id
    else a private run
        A->>P: owns(session, id)
        alt the session of the person who started it
            A-->>C: 200, Cache-Control private, no-store
        else anyone else
            A-->>C: 404 run-not-found
        end
    end
```

## A request over the limit

```mermaid
sequenceDiagram
    participant C as Caller
    participant P as Caddy
    participant M as RateLimitMiddleware
    participant R as RequestCounter (Redis)
    participant A as Route
    C->>P: GET /v1/runs/{id}
    P->>M: X-Demo-Visitor, X-Peer-Address
    M->>R: hit(read, hash of visitor), then hit(read, hash of peer)
    alt both within the limit, or Redis does not answer
        M->>A: the request
        A-->>C: 200
    else over a limit
        M-->>C: 429, Retry-After
    end
```
