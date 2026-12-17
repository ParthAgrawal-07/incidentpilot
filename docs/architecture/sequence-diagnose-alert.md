# Diagnose an alert (UML sequence diagram)

Target flow for Sprints 2 to 4. Since IP-14 the API starts runs and the agents investigate, and
since IP-15 the critic reviews every claim ([critic.md](critic.md)); the incident link comes
later. See [api.md](api.md) for the routes as built.

```mermaid
sequenceDiagram
    autonumber
    participant AM as Alertmanager
    participant API as api (FastAPI)
    participant IS as IncidentService
    participant Repo as IncidentRepository
    participant Plan as Planner agent
    participant Spec as Specialist agents
    participant Tools as MCP tools
    participant LLM as LLMPort (Groq)
    participant Critic as Critic agent
    actor Eng as On-call engineer

    AM->>API: POST /alerts (webhook)
    API->>IS: open_incident(alert)
    IS->>Repo: save(incident OPEN)
    API-->>AM: 202 Accepted
    IS->>Plan: investigate(incident)
    Plan->>LLM: plan hypotheses
    par metrics, logs, code, config
        Plan->>Spec: run(hypothesis, budget)
        Spec->>Tools: query Prometheus, Loki, Git
        Tools-->>Spec: evidence
        Spec->>LLM: interpret evidence
        Spec-->>Plan: finding with citations
    end
    Plan->>Critic: draft report
    alt every claim is cited
        Critic-->>Plan: accept
        Plan->>Repo: save(incident DIAGNOSED, report)
        Plan-->>Eng: root-cause report and fix proposal
    else missing evidence
        Critic-->>Plan: reject with gaps
        Plan->>Spec: follow-up queries
    end
    Eng->>API: approve or reject fix
    API->>Repo: save(incident RESOLVED)
```
