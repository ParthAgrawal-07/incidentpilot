# Investigator agents (IP-13)

Each `logs`, `metrics` or `code` step is run by one agent. The agents share a template; only
their tools and how they gather differ (ADR-0014). Only claims that cite evidence returned in
the same step become findings.

## Classes

```mermaid
classDiagram
    direction LR
    class InvestigatorAgent {
        <<abstract>>
        +StepKind kind
        +frozenset tools
        +action str
        +__call__(ctx) StepResult
        #gather(task, calls)*
    }
    class LogsAgent {
        +gather(task, calls)
        +present(evidence, chars) templates when on
    }
    class MetricsAgent { +gather(task, calls) }
    class CodeAgent { +gather(task, calls) }
    class ToolCalls {
        +results list
        +errors list
        +call(tool, args) ToolResult?
    }
    class AgentDeps {
        +ToolPort tools
        +LLMClient llm
        +PromptRegistry prompts
        +EventSink events
        +Clock clock
        +int max_evidence
        +bool log_templates
    }
    class AgentTask {
        +str service
        +str question
        +Alert alert
        +datetime start
        +datetime end
        +from_context(ctx, now, before, after)$
    }
    class AgentRegistry {
        +register(action, handler)
        +register_agent(agent)
        +handlers() Mapping
    }
    InvestigatorAgent <|-- LogsAgent
    InvestigatorAgent <|-- MetricsAgent
    InvestigatorAgent <|-- CodeAgent
    InvestigatorAgent --> AgentDeps
    InvestigatorAgent ..> ToolCalls : gather uses
    InvestigatorAgent ..> AgentTask
    AgentRegistry o-- InvestigatorAgent
```

## One step

```mermaid
sequenceDiagram
    participant S as Scheduler
    participant A as Agent
    participant T as ToolPort
    participant E as EventSink
    participant L as BudgetedLLMClient
    participant G as ground_claims
    S->>A: __call__(ctx)
    A->>A: AgentTask.from_context
    loop each fixed query
        A->>T: call(tool, args)
        T-->>A: ToolResult or ToolCallError
        A->>E: ToolCalled(items, truncated, error)
    end
    alt every call failed
        A-->>S: raise the first ToolCallError (retried)
    else no evidence
        A-->>S: StepResult("No ... evidence found")
    else evidence
        A->>L: complete(SUMMARIZE, AgentReport)
        L-->>A: summary and claims
        A->>G: claims and evidence by id
        G-->>A: findings and dropped claims
        A->>E: ClaimDropped (each)
        A-->>S: StepResult(summary, findings)
    end
```

## Which claims are kept

| The claim | Kept? | Reason recorded |
| --- | --- | --- |
| cites only ids the tools returned | yes | |
| has empty text | no | the claim is empty |
| cites nothing | no | cites no evidence |
| cites any id no tool returned | no | cites evidence no tool returned: ids |

## What each agent asks

| Agent | Tools | Queries |
| --- | --- | --- |
| metrics | `query_metrics` | 5xx ratio, p95 latency, resident memory, `up`, each with its trend around the alert's start |
| logs | `search_logs` | lines at error, warning or critical level (50); lines with error, exception, timeout or refused (30); the newest matches with the 3 lines logged just before them |
| code | `recent_commits`, `show_diff`, `search_runbooks` | commits in the 7 days before the alert; diffs of the 3 newest before it; runbooks for the alert, service and question |

The window is 15 minutes before the alert to 10 minutes after it, or to now if that is sooner.
