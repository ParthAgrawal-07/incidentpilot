# Orchestrator (IP-7)

`incidentpilot.orchestrator` runs a run's task graph. It sits between the agents, which provide
step handlers, and the domain, whose ports it uses for storage and events. See
[ADR-0009](../adr/0009-dag-scheduler.md) for the reasoning.

## Classes

```mermaid
classDiagram
    direction LR

    class DagScheduler {
        +dict handlers
        +int concurrency
        +RetryPolicy retry
        +execute(run) Run
    }

    class StepHandler {
        <<Protocol>>
        +__call__(ctx) StepResult
    }

    class StepContext {
        <<frozen dataclass>>
        +UUID run_id
        +UUID incident_id
        +Step step
        +int attempt
        +str idempotency_key
        +Mapping upstream
        +BudgetTracker budget
    }

    class BudgetTracker {
        +usage() Usage
        +charge(usage) None
        +exhausted() BudgetLimit
        +remaining_wall_s() float
        +remaining_tokens() int
    }

    class RetryPolicy {
        <<frozen dataclass>>
        +float base_delay_s
        +float multiplier
        +float max_delay_s
        +ceiling(attempt) float
        +delay(attempt, random) float
    }

    class StateStore {
        <<port>>
        +save_run(run)
        +load_run(id) Run
        +get_step_result(key) StepResult
        +put_step_result(key, result)
    }

    class EventSink {
        <<port>>
        +publish(event)
    }

    class Clock {
        <<port>>
        +now() datetime
    }

    class InMemoryStateStore
    class InMemoryEventSink
    class LoggingEventSink
    class FanOutEventSink

    DagScheduler --> StepHandler : calls by action
    DagScheduler --> StateStore
    DagScheduler --> EventSink
    DagScheduler --> Clock
    DagScheduler --> RetryPolicy
    DagScheduler ..> BudgetTracker : one per execution
    StepHandler ..> StepContext : receives
    StepContext --> BudgetTracker
    StateStore <|.. InMemoryStateStore
    EventSink <|.. InMemoryEventSink
    EventSink <|.. LoggingEventSink
    EventSink <|.. FanOutEventSink
    FanOutEventSink o-- EventSink
```

## One step, from ready to done

```mermaid
sequenceDiagram
    autonumber
    participant S as DagScheduler
    participant B as BudgetTracker
    participant St as StateStore
    participant H as StepHandler
    participant E as EventSink

    S->>S: wait for a free slot (semaphore)
    S->>St: get_step_result(run id : step id)
    alt result already stored
        St-->>S: result
        S->>St: save_run(step SUCCEEDED)
        S->>E: StepFinished(reused)
    else budget has no room left
        S->>St: save_run(step SKIPPED)
        S->>E: StepSkipped(reason)
    else run the step
        S->>B: charge(1 step)
        loop until success or attempts used up
            S->>St: save_run(step RUNNING, attempt n)
            S->>E: StepStarted(n)
            S->>H: handler(ctx), timeout = min(step timeout, wall time left)
            alt success
                H-->>S: StepResult
                S->>St: put_step_result(key, result)
                S->>St: save_run(step SUCCEEDED)
                S->>E: StepFinished
            else budget exceeded or non-retryable error
                S->>St: save_run(step FAILED)
                S->>E: StepFailed
            else timeout or other error, attempts left
                S->>E: StepRetrying(delay)
                S->>S: sleep(random x min(cap, base x 2^(n-1)))
            end
        end
    end
```

A successful result may carry `new_steps`. The scheduler checks they form a valid graph with
the steps already there (a clash fails the step, and the bad result is not stored), adds them
as pending and publishes `StepsAdded`. Replaying a stored result adds nothing new. A step marked
`join` starts once its dependencies have finished, succeeded or not; its context carries the
dependencies' steps, the findings of those that succeeded and their merged evidence store.
Steps that can never start are skipped as soon as that is known, so a join step behind them
can run.

When nothing more can start, the scheduler skips the steps left (their dependency did not
succeed, or the budget ran out), sets the run's final status from `Run.outcome()`, saves it and
publishes `RunFinished`.
