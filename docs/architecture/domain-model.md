# Domain model (UML class diagram)

Solid classes exist in `src/incidentpilot/domain`. Classes marked `planned` arrive with later
stories and may change.

```mermaid
classDiagram
    direction LR

    class Severity {
        <<enumeration>>
        INFO
        WARNING
        CRITICAL
    }

    class IncidentStatus {
        <<enumeration>>
        OPEN
        INVESTIGATING
        DIAGNOSED
        RESOLVED
    }

    class Alert {
        <<frozen pydantic>>
        +str name
        +str service
        +Severity severity
        +str summary
        +dict labels
        +datetime starts_at
    }

    class Incident {
        <<frozen pydantic>>
        +UUID id
        +Alert alert
        +IncidentStatus status
        +datetime opened_at
        +can_move_to(target) bool
        +move_to(target) Incident
    }

    class InvalidTransitionError {
        <<exception>>
    }

    class Clock {
        <<port / Protocol>>
        +now() datetime
    }

    class IncidentRepository {
        <<port / Protocol>>
        +save(incident) None
        +get(incident_id) Incident or None
    }

    class IncidentService {
        +open_incident(alert) Incident
    }

    class RootCauseReport {
        +str root_cause
        +str service
        +RootCauseCategory category
        +float confidence
        +list~Finding~ findings
        +list~RejectedClaim~ rejected_claims
        +to_markdown() str
    }

    Alert --> Severity
    Incident *-- Alert
    Incident --> IncidentStatus
    Incident ..> InvalidTransitionError : raises
    IncidentService --> IncidentRepository
    IncidentService --> Clock
    IncidentService ..> Incident : creates
    RootCauseReport o-- Finding
    Incident ..> RootCauseReport : planned
```

`RootCauseReport` is built by the critic (IP-15, [critic.md](critic.md)); linking it to an
`Incident` comes later.

Runs, task graphs and budgets (IP-6). A run executes a DAG of steps for one incident; every
change returns a new `Run`, so any version can be checkpointed. See
[run lifecycle](run-lifecycle.md) for the status machine.

```mermaid
classDiagram
    direction LR

    class Step {
        <<frozen pydantic>>
        +str id
        +str action
        +frozenset depends_on
        +dict inputs
        +float timeout_s
        +int max_attempts
    }

    class TaskGraph {
        <<frozen pydantic>>
        +tuple~Step~ steps
        +of(steps) TaskGraph
        +topological_order() tuple
        +ready(completed, started) tuple
        +dependents(id) frozenset
        +descendants(id) frozenset
    }

    class GraphError {
        <<exception>>
    }
    class CycleError {
        <<exception>>
        +tuple cycle
    }
    class UnknownDependencyError {
        <<exception>>
    }
    class DuplicateStepError {
        <<exception>>
    }

    class RunStatus {
        <<enumeration>>
        PENDING
        RUNNING
        WAITING_APPROVAL
        SUCCEEDED
        FAILED
        PARTIAL
    }

    class StepStatus {
        <<enumeration>>
        PENDING
        RUNNING
        SUCCEEDED
        FAILED
        SKIPPED
        CANCELLED
    }

    class StepState {
        <<frozen pydantic>>
        +StepStatus status
        +int attempts
        +str error
        +dict output
        +tuple~Finding~ findings
    }

    class Run {
        <<frozen pydantic>>
        +UUID id
        +UUID incident_id
        +TaskGraph graph
        +Budget budget
        +RunStatus status
        +str reason
        +Usage usage
        +dict~str, StepState~ steps
        +tuple~str~ prompts
        +create(graph, created_at, prompts) Run
        +move_to(target, reason) Run
        +with_step(id, state) Run
        +charge(usage) Run
        +ready_steps() tuple
        +idempotency_key(id) str
        +outcome() RunStatus
    }

    class Budget {
        <<frozen pydantic>>
        +int max_tokens
        +Decimal max_cost_usd
        +int max_steps
        +float max_wall_s
        +exhausted_by(usage) BudgetLimit
        +exceeded_by(usage) BudgetLimit
    }

    class Usage {
        <<frozen pydantic>>
        +int tokens
        +Decimal cost_usd
        +int steps
        +float wall_s
        +add(other) Usage
    }

    class BudgetLimit {
        <<enumeration>>
        TOKENS
        COST
        STEPS
        WALL_TIME
    }

    class Finding {
        <<frozen pydantic>>
        +str step_id
        +str claim
        +str service
        +RootCauseCategory category
        +float confidence
        +tuple~Evidence~ evidence
    }

    class Evidence {
        <<frozen pydantic>>
        +str id
        +str source
        +str query
        +str summary
        +datetime observed_at
    }

    TaskGraph *-- "1..*" Step
    TaskGraph ..> GraphError : raises
    GraphError <|-- CycleError
    GraphError <|-- UnknownDependencyError
    GraphError <|-- DuplicateStepError
    Run *-- TaskGraph
    Run *-- Budget
    Run *-- Usage
    Run --> RunStatus
    Run *-- "1..*" StepState
    StepState --> StepStatus
    StepState o-- Finding
    Finding *-- "1..*" Evidence
    Budget ..> Usage : checks
    Budget ..> BudgetLimit : reports
```

Adapters that implement the ports today:

```mermaid
classDiagram
    class Clock
    <<port>> Clock
    class IncidentRepository
    <<port>> IncidentRepository
    class SystemClock
    class FixedClock
    class InMemoryIncidentRepository
    Clock <|.. SystemClock
    Clock <|.. FixedClock
    IncidentRepository <|.. InMemoryIncidentRepository
```
