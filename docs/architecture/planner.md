# Planner (IP-12)

The planner turns an alert into a validated task graph. The model proposes; the domain decides
(ADR-0013). Prompts are versioned files loaded by the prompt registry.

## Classes

```mermaid
classDiagram
    direction LR
    class Planner {
        +plan(alert, catalog) Plan
        +plan_within(alert, catalog, tracker, max_wall_s) Plan
        -max_steps int
        -prompt_version int?
    }
    class PlanAgent {
        +action = "planner"
        +call(StepContext) StepResult
    }
    class Plan {
        +TaskGraph graph
        +PlanSource source
        +str prompt
        +str rationale
        +tuple problems
        +Usage usage
        +start_run(created_at, budget, incident_id) Run
    }
    class PlanSource {
        <<enumeration>>
        model
        retry
        fallback
    }
    class PromptRegistry {
        +get(name, version) Prompt
        +versions(name) tuple
    }
    class Prompt {
        +str name
        +int version
        +str text
        +ref str
        +render(values) str
    }
    class PlanSpec {
        +str rationale
        +list~PlannedStep~ steps
    }
    class PlannedStep {
        +str id
        +str kind
        +str service
        +str question
        +list depends_on
    }
    class ServiceCatalog {
        +get(name) ServiceInfo
        +dependencies(name) tuple
        +names tuple
    }
    class ServiceInfo {
        +str name
        +str description
        +tuple depends_on
        +tuple code_paths
    }
    class LLMClient {
        <<port>>
        +complete(request) LLMResponse
    }

    PlanAgent --> Planner : runs the plan step
    Planner --> LLMClient : PLAN task
    Planner --> PromptRegistry
    Planner ..> PlanSpec : asks for
    Planner ..> Plan : returns
    Plan --> PlanSource
    PlanSpec *-- PlannedStep
    ServiceCatalog *-- ServiceInfo
    PromptRegistry ..> Prompt
```

`build_graph(spec, alert, catalog, max_steps)` and `default_plan(alert, catalog, max_steps)`
are pure functions in `domain/plan.py`. `load_service_catalog(path)` in `adapters/catalog.py`
reads `config/services.yaml`.

## Planning an alert

A run starts with one step, `plan` (ADR-0051). A worker runs it with `PlanAgent`, which adds the
planned steps to the run. The caller below is `PlanAgent`, or the benchmark.

```mermaid
sequenceDiagram
    participant C as Caller (PlanAgent)
    participant P as Planner
    participant R as PromptRegistry
    participant L as LLMClient
    participant D as domain.plan

    C->>P: plan_within(alert, catalog, run budget, 180 s)
    P->>R: get("planner")
    R-->>P: planner/v1
    P->>L: complete(PLAN, system prompt + alert and catalog as JSON)
    L-->>P: PlanSpec
    P->>D: build_graph(spec, alert, catalog, max_steps)
    alt valid
        D-->>P: TaskGraph
        P-->>C: Plan(source=model)
    else PlanError
        D-->>P: why it is invalid
        P->>L: complete(... + rejected plan + "That plan is invalid: ...")
        L-->>P: PlanSpec
        P->>D: build_graph(...)
        alt valid
            P-->>C: Plan(source=retry)
        else invalid again, or the model call failed
            P->>D: default_plan(alert, catalog, max_steps)
            P-->>C: Plan(source=fallback)
        end
    end
    C->>C: StepResult(new_steps = the graph, output = prompt, source, rationale)
```

## What makes a plan valid

| Check | Error the model sees on retry |
| --- | --- |
| At least one step | `the plan has no steps` |
| At most `max_steps` steps (default 8) | `the plan has 9 steps; at most 8 are allowed` |
| Step ids are lower-case slugs | `'Metrics' is not a valid step id; ...` |
| Kind is `logs`, `metrics` or `code` | `step 't' has unknown kind 'traces'; known kinds: ...` |
| Service is catalogued or is the alerting service | `step 'b' investigates unknown service 'billing'; ...` |
| Step id is not `plan` | `the step id 'plan' is taken; choose another` |
| Unique ids, known dependencies, no cycles | `dependency cycle: a -> b -> a` |

## Default plan

For an alert on `orders` (which calls `inventory` and `payments`), trimmed to `max_steps`:

```mermaid
flowchart LR
    m[metrics-orders] --> c[code-orders]
    l[logs-orders] --> c
    mi[metrics-inventory]
    li[logs-inventory]
    mp[metrics-payments]
    lp[logs-payments]
```
