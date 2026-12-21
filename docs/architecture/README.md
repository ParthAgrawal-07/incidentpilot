# Architecture and UML diagrams

All diagrams are Mermaid, so GitHub renders them and they are reviewed in PRs like code.
Update a diagram in the same PR that changes what it shows. Items marked *(planned)* belong
to later stories.

| Diagram | UML kind | Shows |
| --- | --- | --- |
| [System context](#1-system-context) | context | IncidentPilot and the systems around it |
| [Components](#2-components-hexagonal) | component | ports and adapters, dependency direction |
| [Domain model](domain-model.md) | class | domain types and ports |
| [Incident lifecycle](incident-lifecycle.md) | state machine | allowed status changes (checked by a test) |
| [Run lifecycle](run-lifecycle.md) | state machine | run and step statuses (IP-6, checked by a test) |
| [Orchestrator](orchestrator.md) | class, sequence | DAG scheduler, its ports, retries and budgets (IP-7) |
| [Checkpoints and workers](persistence.md) | ER, class, sequence | Postgres tables, Redis queue keys, crash and resume (IP-8) |
| [LLM calls](llm.md) | class, sequence, state | LLMClient port, Groq routing, retries, fallback, rate limits, budget (IP-9) |
| [Tools for agents](tools.md) | component, class, sequence | ToolPort, MCP tool servers, citation ids and caps (IP-10, IP-11) |
| [Planner](planner.md) | class, sequence, flow | plan checks, one retry, default plan, versioned prompts (IP-12) |
| [Agents](agents.md) | class, sequence | logs, metrics and code agents, tool allow-lists, grounded claims (IP-13) |
| [Critic](critic.md) | class, flow | claim review, one follow-up round, the root-cause report (IP-15) |
| [Fix and approval](fix-and-approval.md) | class, sequence | fix agent, Docker sandbox, approve and reject, change requests (IP-16) |
| [Guardrails](guardrails.md) | class, sequence | guardrail chain on tool output, Prompt Guard, quoting (IP-17) |
| [Retrieval](retrieval.md) | class, sequence | hybrid search, reciprocal rank fusion, incident memory (IP-18) |
| [Scaling](scaling.md) | deployment, sequence | several workers and API processes, drain, readiness (ADR-0049) |
| [Access and audit](access-and-audit.md) | class, sequence | named keys, roles, the audit log (ADR-0048) |
| [Notifications](notifications.md) | class, sequence | Slack and PagerDuty notices when a run stops (ADR-0047) |
| [HTTP API](api.md) | class, sequence, flow | routes, idempotent run creation, webhook auth (IP-14) |
| [Tracing](tracing.md) | component, flow | one OpenTelemetry trace per run, span tree, Jaeger (IP-21) |
| [Live run events](live-events.md) | class, sequence | shared event log, server-sent events, the run page (IP-22) |
| [Diagnose an alert](sequence-diagnose-alert.md) | sequence | alert in to report out |
| [Run a benchmark scenario](sequence-benchmark-run.md) | sequence, class | fault catalog, runner and its ports (IP-5) |
| [Demo deployment](deployment-demo.md) | deployment | demo services (IP-3) and observability stack (IP-4) |
| [One-VM deployment](deployment-vm.md) | deployment | the whole system on one VM with Docker Compose (ADR-0020) |

## 1. System context

```mermaid
flowchart LR
    oncall([On-call engineer])
    subgraph demo[Demo system]
        svc[4 demo services]
        obs[Prometheus, Loki,<br/>Alertmanager, Grafana]
    end
    git[(Git repository of<br/>demo services)]
    groq[[Groq LLM API]]
    ip[IncidentPilot]

    svc -- metrics and logs --> obs
    obs -- alert webhook --> ip
    ip -- queries via MCP tools --> obs
    ip -- reads commits and config --> git
    ip -- prompts --> groq
    ip -- cited report and tested fix --> oncall
    oncall -- approve or reject fix --> ip
```

## 2. Components (hexagonal)

Arrows point from the code that depends to the code it depends on. Nothing points out of the
domain; `make arch` fails CI if that changes.

```mermaid
flowchart TB
    subgraph driving[Driving adapters]
        api[api: FastAPI webhook and REST,<br/>RunService, problem details]
        cli[benchmark runner<br/><i>planned</i>]
    end

    subgraph core[Application core]
        agents[agents: planner, logs,<br/>metrics, code, critic]
        orch[orchestrator: DagScheduler, Worker,<br/>BudgetTracker, RetryPolicy,<br/>BudgetedLLMClient]
        subgraph domain[domain]
            models[models: Alert, Incident,<br/>IncidentStatus]
            runs[run, graph, budget, findings, llm:<br/>Run, TaskGraph, Budget, Finding,<br/>LLMRequest, LLMResponse]
            services[services: IncidentService]
            ports{{ports: Clock, IncidentRepository,<br/>StateStore, RunQueue, EventSink,<br/>LLMClient, ToolPort,<br/>IdempotencyStore, Cache}}
        end
    end

    subgraph driven[Driven adapters]
        mem[in-memory: InMemoryIncidentRepository,<br/>InMemoryStateStore, InMemoryRunQueue,<br/>InMemoryEventSink, FakeLLM,<br/>InMemoryIdempotencyStore,<br/>InMemoryCache,<br/>FixedClock, SystemClock]
        ev[events: LoggingEventSink,<br/>FanOutEventSink]
        pg[postgres: PostgresStateStore,<br/>Alembic migrations]
        rq[redis: RedisRunQueue,<br/>RedisIdempotencyStore, RedisCache]
        groqa[groq: GroqLLMClient, GroqCatalog,<br/>ModelRateLimiter, TokenBucket]
        mcp[MCP tool clients <i>planned</i>]
    end

    boot[bootstrap.py<br/>composition root]

    api --> services
    cli --> services
    agents --> ports
    agents --> models
    agents --> runs
    agents --> orch
    orch --> ports
    orch --> runs
    services --> ports
    services --> models
    mem -. implements .-> ports
    pg -. implements .-> ports
    rq -. implements .-> ports
    groqa -. implements .-> ports
    mcp -. implements .-> ports
    ev -. implements .-> ports
    boot --> mem
    boot --> pg
    boot --> rq
    boot --> groqa
    boot --> orch
    boot --> services
    boot --> api
```
