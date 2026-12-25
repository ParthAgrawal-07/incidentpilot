# Tracing (UML component and sequence diagrams)

One OpenTelemetry trace per run, with the run's UUID as the trace id
([ADR-0023](../adr/0023-one-trace-per-run.md), IP-21).

## Where spans come from

```mermaid
flowchart LR
    subgraph api[API process]
        svc[RunService<br/>run_span decision]
    end
    subgraph worker[Worker process]
        sched[DagScheduler<br/>run_span step id]
        agents[Agents<br/>agent kind]
        tllm[TracedLLMClient<br/>llm task]
        ttools[TracedTools<br/>tool name]
    end
    gen[RunIdGenerator<br/>trace id = run id]
    exp[BatchSpanProcessor<br/>OTLP over HTTP]
    jaeger[(Jaeger :4318, UI :16686)]

    svc --> gen
    sched --> gen
    sched --> agents
    agents --> tllm
    agents --> ttools
    svc --> exp
    tllm --> exp
    ttools --> exp
    exp --> jaeger
```

## The span tree of one run

```mermaid
flowchart TB
    trace[trace = run id]
    plan[step plan] --> lplan[llm plan<br/>model, prompt planner/v3, tokens, cost]
    step1[step logs-payments] --> agent1[agent logs]
    agent1 --> tool1[tool search_logs<br/>source, items, truncated]
    agent1 --> l1[llm summarize<br/>model, prompt logs/v2, tokens, cost]
    step2[step critic] --> agent2[agent critic]
    agent2 --> l2[llm critique]
    decision[decision<br/>approve or reject]
    trace --> plan
    trace --> step1
    trace --> step2
    trace --> decision
```

Each request to the API, health checks aside, is a server span in a trace of its own, and its log
line has the same `trace_id` ([ADR-0053](../adr/0053-json-logs-and-request-latency.md)).

Each `step` attempt, planning included, and `decision` are root spans of the same trace: they run in
different processes, possibly hours apart, and need nothing passed between them because the
trace id comes from the run id.
