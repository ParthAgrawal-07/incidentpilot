# IncidentPilot requirements

**Product goal:** when a production alert fires, IncidentPilot returns an evidence-backed
root-cause report and a sandbox-tested fix proposal within 60 seconds median, measured on a
benchmark of 50+ injected incidents.

Each requirement has an ID so stories, tests and ADRs can point at it.

## Functional requirements

| ID | Requirement | Verified by |
| --- | --- | --- |
| FR-1 | **Alert in.** Accept an Alertmanager webhook (and a manual JSON alert) and open an incident for each firing alert. Duplicate alerts for an open incident are attached to it, not opened again. | API tests |
| FR-2 | **Parallel investigation.** A planner fans the incident out to specialist agents (metrics, logs, code changes, config) that run concurrently, each with its own time and token budget. | Orchestrator tests, trace |
| FR-3 | **Evidence collection.** Agents gather evidence only through tools (Prometheus, Loki, Git, config) exposed over MCP, and every piece of evidence keeps its source and timestamp. | Tool tests |
| FR-4 | **Cited root-cause report.** The report names a root-cause service and category, a confidence, and cites the evidence behind every claim. A claim with no citation is rejected by the critic. | Critic tests, eval suite |
| FR-5 | **Fix proposal.** For code or config causes, propose a patch and run the target service's tests on it in an isolated sandbox; report pass or fail with the output. | Sandbox tests |
| FR-6 | **Human approval.** Nothing is applied to a real system. A human approves, edits or rejects each fix proposal; the decision is recorded on the incident. | API tests |
| FR-7 | **Incident lifecycle.** An incident moves OPEN, INVESTIGATING, DIAGNOSED, RESOLVED (DIAGNOSED may return to INVESTIGATING); illegal moves are refused. | `tests/unit/test_models.py` |
| FR-8 | **Benchmark.** A catalog of injected faults with labelled root causes scores diagnosis accuracy, latency and cost per incident. | `benchmark/` |
| FR-9 | **History and retrieval.** Past incidents and their resolutions are searchable and offered to agents as context. | Retrieval tests |

FR-5 remains partially implemented. Code patches run in the sandbox. Runtime configuration lives outside the editable workspace, so the report currently provides operator recovery guidance for configuration incidents.

## Non-functional requirements

| ID | Category | Requirement | Target |
| --- | --- | --- | --- |
| NFR-1 | Latency | Alert received to root-cause report, median over the benchmark | under 60 s (p95 under 120 s) |
| NFR-2 | Accuracy | Correct root-cause service on the benchmark | at least 70% top-1, 85% top-3 |
| NFR-3 | Cost | LLM spend per incident, tracked per run | under US$0.05 median (initial budget; revisit after Sprint 5 evals) |
| NFR-4 | Safety | No model-generated code runs outside the sandbox; sandbox has no network and a CPU, memory and time limit | 0 exceptions |
| NFR-5 | Observability | Every LLM call and tool call is traced with OpenTelemetry (model, tokens, latency, cost) | 100% of calls |
| NFR-6 | Footprint | Full local stack (demo services, observability, IncidentPilot) runs on a 16 GB laptop | demo + observability within 6 GB RAM |
| NFR-7 | Security | Secrets only from environment variables, never logged; `.env` never committed | enforced by tests and pre-commit |
| NFR-8 | Quality | `make check` green on `main`; domain test coverage | at least 85% |
| NFR-9 | Reproducibility | A clean machine reaches a running demo with one command | `docker compose up` |
| NFR-10 | Resilience | A failing or slow agent or tool degrades the report (marked partial), never blocks it | covered by orchestrator tests |

## Out of scope (v1)
- Applying fixes to real systems automatically.
- Paging, on-call scheduling and chat-ops integrations.
- Multi-tenant deployment and authentication beyond a single API key.
