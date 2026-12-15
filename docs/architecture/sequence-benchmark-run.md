# Sequence: running one benchmark scenario (IP-5)

`python -m benchmark.run_scenario <id>` against the stack started by `make up`.
The runner only knows the `Stack` and `LoadGenerator` ports; `ComposeStack` and
`LoadgenProcess` are the adapters shown here.

```mermaid
sequenceDiagram
    autonumber
    actor Dev as Developer or CI
    participant CLI as run_scenario
    participant R as ScenarioRunner
    participant L as LoadgenProcess
    participant S as ComposeStack
    participant P as Prometheus
    participant Svc as Demo service
    participant AM as Alertmanager
    participant Sink as Alert sink

    Dev->>CLI: run_scenario payments-error-rate
    CLI->>R: run(scenario)
    loop until no demo alert is pending or firing
        R->>S: demo_alerts_active()
        S->>P: GET /api/v1/alerts
    end
    R->>L: start() (5 requests per second through the gateway)
    R->>R: warm up
    R->>S: clear_alerts()
    S->>Sink: DELETE /alerts
    alt fault
        R->>S: inject_fault(step)
        S->>Svc: POST /inject-fault
    else code_change (bad commit)
        R->>S: apply_patch() then rebuild(service)
    else stop_service
        R->>S: stop_service(service)
    end
    P->>P: rule holds for 30 s
    P->>AM: firing alert
    AM->>Sink: POST /alerts (webhook payload)
    loop every 3 s until the expected alert or timeout
        R->>S: received_alerts()
        S->>Sink: GET /alerts
    end
    R->>L: stop()
    R->>S: clear_faults(), revert_patch() and rebuild, start_service()
    R-->>CLI: ScenarioResult (alert, payload, seconds to alert, ground truth)
    CLI->>CLI: save benchmark/results/<time>-<id>.json
```

```mermaid
classDiagram
    direction LR
    class Catalog {
        +version: 1
        +scenarios: list~Scenario~
        +get(id) Scenario
    }
    class Scenario {
        +id: str
        +title: str
        +injection: list~Step~
        +expected_alert: ExpectedAlert
        +root_cause: RootCause
    }
    class Step {
        <<union by kind>>
    }
    class FaultStep {
        +service
        +type: FaultType
        +params
    }
    class CodeChangeStep {
        +service
        +patch: str
        +commit_message: str
    }
    class StopServiceStep {
        +service
    }
    class ExpectedAlert {
        +alertname
        +service
    }
    class RootCause {
        +service
        +acceptable_services
        +category: Category
        +explanation: str
        +accepts(service) bool
    }
    class Stack {
        <<protocol>>
    }
    class LoadGenerator {
        <<protocol>>
    }
    class ScenarioRunner {
        +run(scenario) ScenarioResult
    }
    class ScenarioResult {
        +status: alerted | timeout | error
        +seconds_to_alert
        +alert
        +webhook_payload
        +ground_truth: RootCause
    }
    Catalog "1" *-- "10" Scenario
    Scenario *-- Step
    Step <|-- FaultStep
    Step <|-- CodeChangeStep
    Step <|-- StopServiceStep
    Scenario *-- ExpectedAlert
    Scenario *-- RootCause
    ScenarioRunner --> Stack
    ScenarioRunner --> LoadGenerator
    ScenarioRunner ..> ScenarioResult : creates
    Stack <|.. ComposeStack
    LoadGenerator <|.. LoadgenProcess
```
