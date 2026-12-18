# Live run events and the run page (UML class and sequence diagrams)

Workers write each run's events to a shared log; the API streams them to the browser as
server-sent events, and the run page at `/ui?run=<id>` draws them
([ADR-0024](../adr/0024-live-run-events-and-run-page.md), IP-22).

## Classes

```mermaid
classDiagram
    direction LR
    class EventSink {
        <<port>>
        +publish(event)
    }
    class RunEventLog {
        <<port>>
        +publish(event)
        +read(run_id, after, wait_s) LoggedEvent[]
    }
    class LoggedEvent {
        +str id
        +RunEvent event
    }
    class RedisRunEventLog {
        XADD MAXLEN ~, PEXPIRE
        XREAD BLOCK
    }
    class InMemoryRunEventLog
    class FanOutEventSink
    class LoggingEventSink
    class DagScheduler
    class RunService {
        +decide(run_id, decision) Run
    }
    class run_events {
        <<function>>
        replay, follow, keep-alive, end
    }
    EventSink <|-- RunEventLog
    RunEventLog <|.. RedisRunEventLog
    RunEventLog <|.. InMemoryRunEventLog
    RunEventLog --> LoggedEvent
    DagScheduler --> EventSink
    FanOutEventSink ..|> EventSink
    FanOutEventSink --> LoggingEventSink
    FanOutEventSink --> RunEventLog
    RunService --> RunEventLog : publishes fix_decided
    run_events --> RunEventLog
```

## Following a run

```mermaid
sequenceDiagram
    autonumber
    actor eng as On-call engineer
    participant page as Run page (/ui)
    participant api as API
    participant log as Redis stream<br/>incidentpilot:events:<run id>
    participant worker as Worker

    eng->>page: open /ui?run=<id>
    page->>api: GET /v1/runs/<id> and /report
    page->>api: GET /v1/runs/<id>/events (EventSource)
    api->>log: XREAD from 0
    log-->>api: events so far
    api-->>page: id, event: <kind>, data: JSON (each)
    loop while the run has not ended
        worker->>log: XADD step_started, tool_called, step_finished ...
        api->>log: XREAD BLOCK 15 s after the last id
        alt new events
            log-->>api: events
            api-->>page: events
            page->>api: GET run and report again
        else nothing new
            api-->>page: ": keep-alive"
        end
    end
    worker->>log: XADD approval_requested, run_finished (waiting_approval)
    eng->>page: Approve, with name and token
    page->>api: POST /v1/runs/<id>/approve
    api->>log: XADD fix_decided
    api-->>page: fix_decided, then event: end
    Note over page,api: After a dropped connection the browser reconnects<br/>with Last-Event-ID and gets only what it missed.
