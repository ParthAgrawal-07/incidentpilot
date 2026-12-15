# Domain model (UML class diagram)

Solid classes exist in `src/incidentpilot/domain`. Classes marked `planned` arrive with later
stories (IP-6 onward) and may change.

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

    class Evidence {
        <<planned>>
        +str source
        +str content
        +datetime observed_at
    }

    class RootCauseReport {
        <<planned>>
        +str service
        +str category
        +float confidence
        +list~Evidence~ citations
    }

    Alert --> Severity
    Incident *-- Alert
    Incident --> IncidentStatus
    Incident ..> InvalidTransitionError : raises
    IncidentService --> IncidentRepository
    IncidentService --> Clock
    IncidentService ..> Incident : creates
    RootCauseReport o-- Evidence
    Incident ..> RootCauseReport : planned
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
