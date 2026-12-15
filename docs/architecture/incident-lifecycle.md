# Incident lifecycle (UML state machine)

This diagram is executable documentation: `tests/unit/test_architecture_docs.py` reads the
transitions below and fails if they differ from `Incident.can_move_to`.

```mermaid
stateDiagram-v2
    [*] --> OPEN : alert received
    OPEN --> INVESTIGATING : planner starts agents
    OPEN --> RESOLVED : alert cleared
    INVESTIGATING --> DIAGNOSED : critic accepts report
    INVESTIGATING --> RESOLVED : alert cleared
    DIAGNOSED --> INVESTIGATING : human asks for more evidence
    DIAGNOSED --> RESOLVED : human approves or rejects fix
    RESOLVED --> [*]
```
