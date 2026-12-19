# Interview kit

What to say about IncidentPilot, and the numbers behind it. Every number names where it was
measured. "Not measured yet" means the live run has not been done on the current code; say so
in an interview rather than guess.

## The two-minute pitch

When an alert fires, the first half hour of an incident is mechanical: open the dashboards, grep
the logs, read the recent commits. I built IncidentPilot to do that half hour. An alert comes in
through Alertmanager's webhook; a planner turns it into a small DAG of investigations; logs,
metrics and code agents run in parallel through MCP tool servers against Prometheus, Loki and
git; and a separate critic rejects every claim that does not cite evidence the agent was
actually shown. What comes back is a ranked root-cause report where every sentence points at a
log line, a metric or a commit, and for a code change a fix that was tested in a network-less
container and waits for a human to approve it.

The interesting part is the engineering around the model. I wrote my own async DAG scheduler
with retries, timeouts and token, cost and time budgets, checkpointing to Postgres so a crashed
worker resumes mid-run, and I compared it with the same agents on LangGraph: same accuracy on
the interim run, 3 to 4 times less orchestration overhead and no extra dependencies. I measure
everything on a benchmark of 79 injected incidents against single-agent and alert-only
baselines. Then I made v2 cheaper and faster behind feature flags: an early critic that stops
the run once the alerting service's cause is confirmed, Drain-style log template mining, and a
cache keyed so it can never mix two incidents. Offline that cut prompt tokens by 62% and time
under Groq's rate limits by 75%; the live comparison is one command.

## Numbers

| Claim | Number | Source |
| --- | --- | --- |
| Benchmark size | 79 labelled scenarios from 10 fault types, 25 cross-service, a held-out type | `benchmark/scenarios.yaml`, ADR-0029 |
| Top-1 / top-3 service accuracy (interim) | 70% / 100% on 10 nightly scenarios, 1 repeat, pre-review code | docs/langgraph-comparison.md |
| Top-1 / top-3 root-cause accuracy (interim) | 30% / 60% on the same run | docs/langgraph-comparison.md |
| Root-cause accuracy on the current code, 79 scenarios | not measured yet | `make bench` |
| Multi-agent vs single-agent | not measured yet | `make bench` |
| Median (p95) time per diagnosis (interim) | 84.9 s (388.8 s) | docs/langgraph-comparison.md |
| Tokens and cost per diagnosis (interim) | 24,251 tokens, $0.0065 | docs/langgraph-comparison.md |
| Orchestration overhead, custom vs LangGraph | 5.1 ms vs 18.3 ms per one-step run | docs/langgraph-comparison.md |
| Hybrid retrieval Recall@5 / NDCG@5 | 0.761 / 0.705 (vector only 0.633, BM25 0.717) | `make eval-retrieval` |
| v2 prompt tokens, offline five-step run | 14,733 to 5,644 (-62%) | docs/perf/README.md |
| v2 time under base-plan limits, early exit | 52.4 s to 13.2 s (-75%) | docs/perf/fanout-sweep.md |
| v2 cost when the early critic declines | +9% tokens, same time on the base plan | docs/perf/fanout-sweep.md |
| Cached repeat of a run | 0 model calls, 53.2 s to 1.7 s | docs/perf/README.md |
| v1 vs v2 live, top-3 accuracy kept within 1 point | not measured yet | `make bench-compare` |
| Checkpoint bytes at 16 steps | 1,627 KB to 906 KB (-44%) | docs/perf/checkpoints.md |
| Tests in `make check` | 1,700+ offline tests; domain coverage at least 90% | CI |
| Architecture decisions | 34 ADRs | docs/adr |

## Deep-dive questions

**Why your own scheduler instead of LangGraph?** I needed budgets that stop a run mid-flight,
idempotent step results so a resumed worker never repeats a paid call, leases, and events for a
live UI. I rebuilt the same flow on LangGraph to check (ADR-0025): accuracy tied on the interim
run, LangGraph needed fewer lines for the happy path but 3 to 4 times the orchestration time
and 18 more packages, and it leaves budgets and resume to me anyway.

**How do you stop the model from making things up?** Three layers. Agents may only cite ids of
evidence they were shown; anything else is dropped before it becomes a finding (ADR-0014). A
separate critic with a strict rubric judges each claim against its evidence and asks for one
follow-up when it is weak (ADR-0016). The report ranks by causal evidence, with the model's own
confidence last (ADR-0028).

**What about prompt injection from logs?** Tool output passes a guardrail chain (control
characters, secret and PII redaction, an instruction-pattern screen, optionally Llama Prompt
Guard) and is quoted between hashed markers the prompt says never to obey (ADR-0018). Agents
cannot change run state, and no agent can approve a fix; import-linter enforces both.

**How did you make v2 faster without losing accuracy?** Profiling showed CPU was not the issue:
Groq's 8,000 tokens a minute was. So v2 makes fewer and smaller calls. The early critic reviews
the alerting service's steps first and cancels the rest when it confirms a cause at 0.85 or
above (ADR-0032); the hard part was that running everything at once and cancelling saved
nothing, because the other steps reached the token bucket first. Log template mining shows each
log pattern once with a count (ADR-0033). The cache only reuses calls pinned to the same
incident window (ADR-0034). Each sits behind a named flag so `make bench-compare` can show which
one costs accuracy.

**What is the hardest bug you hit?** Pick one you can explain end to end: the run event stream
in Redis that never trimmed short runs, because approximate trimming only drops whole nodes
(fixed with exact trimming, ADR-0024); or the cancelled steps in v2, where cancelling a running
step's task had to leave the run's budget, checkpoints and dependents consistent (ADR-0032).

## Hardest problems, with numbers

- **Rate limits, not code, set the speed.** A run needs about 15,000 prompt tokens against
  8,000 a minute, so concurrency from 1 to 6 changed nothing (52 s each); only fewer tokens did.
- **Checkpoints that grow with the run.** One JSONB document per run wrote 4.2x the final size at
  16 steps; rows per step brought it to a flat 2.3x (ADR-0030).
- **A benchmark that does not flatter.** The alert-only rule already names the alerting service,
  so the benchmark added 25 scenarios where that service is never the cause, and a held-out
  fault type the prompts were never tuned on (ADR-0029).
