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

## Scoring the systems on a scenario (IP-19)

`python -m benchmark.bench` (`make bench`) uses the same runner and passes it a `during`
callback. While the fault is still active, each system diagnoses the alert `--repeats` times;
every diagnosis is appended to the journal so a stopped run resumes. ADR-0021 explains why.

```mermaid
sequenceDiagram
    autonumber
    participant B as Bench
    participant R as ScenarioRunner
    participant J as Journal (results/<name>.jsonl)
    participant M as ApiDiagnoser (multi-agent)
    participant API as IncidentPilot API
    participant SA as BaselineDiagnoser (single-agent)
    participant C as CoreDiagnoser (core-* ladder, IP-37)
    participant LLM as Groq (temperature 0)

    B->>J: which diagnoses are missing for this scenario?
    B->>R: run(scenario, during)
    R->>R: inject, wait for the alert (as above)
    R->>B: during(alerted result)
    loop each system, each repeat still missing
        alt multi-agent
            B->>M: diagnose(result, repeat)
            M->>API: POST /v1/runs (alert, new Idempotency-Key)
            loop until complete or waiting for approval
                M->>API: GET /v1/runs/{id}/report
            end
            API-->>M: findings, evidence_quality, usage
        else single-agent
            B->>SA: diagnose(result, repeat)
            SA->>LLM: one prompt, every tool, up to 6 turns
            SA-->>B: grounded hypotheses, cited ids, tokens, cost
        else core-* rung
            B->>C: diagnose(result, repeat)
            C->>C: planner, investigators, critic on DagScheduler in-process, one part changed
            C->>LLM: the product's prompts
            C-->>B: report: findings, citation validity, usage
        end
        B->>J: append Diagnosis
    end
    R->>R: clean up
    B->>B: score every diagnosis, write results/<name>.json and .md
```
