# Performance notes

Everything here is measured, with the command that measured it. `make bench-compare` is the
yardstick for v2: every optimization is a named member of `Optimization` behind
`INCIDENTPILOT_OPTIMIZATIONS`, and the table compares v1 (`core`, none) with v2 (`core-v2`,
all) on the same 15 nightly scenarios ([ADR-0031](../adr/0031-v2-optimizations-behind-one-flag.md)).

- [checkpoints.md](checkpoints.md): bytes written per run checkpoint (IP-36).
- [v1.svg](v1.svg): py-spy flame graph of v1 (IP-24), described below.
- [fanout-sweep.md](fanout-sweep.md): steps at once and early exit under Groq's limits (IP-25).

## v1 baseline

The baseline is `main` at the end of Sprint 5 and the review follow-ups (commit `bdb720c`),
tagged `v1-baseline`. With `INCIDENTPILOT_OPTIMIZATIONS` unset the system behaves as that
commit does, whatever later stories add.

```bash
git tag v1-baseline bdb720c && git push origin v1-baseline   # once
make bench-compare            # v1 vs v2, 15 nightly scenarios (make up, GROQ_API_KEY set)
make profile ARGS="--runs 400"   # the flame graph below
```

## Where v1 spends its own time (IP-24)

`make profile` records [v1.svg](v1.svg) with py-spy at 250 Hz while `tools/profile_run.py`
runs the full pipeline 400 times offline: the real planner, five investigators (logs, metrics
and code for payments, logs and metrics for orders), the critic, the guardrails and the
`DagScheduler`, with a scripted model and scripted tools that return evidence shaped like the
demo stack's (80 log lines per logs step). Measured on 2026-12-19:

| Offline run (no model or network time) | v1 |
| --- | ---: |
| Wall time per run, median | 22 ms |
| Model calls per run | 7 |
| Prompt tokens per run, estimated (characters / 4) | about 14,700 |

A live run takes tens of seconds and almost all of it is waiting for Groq, so the profile
deliberately leaves the model out: it shows the CPU time the pipeline spends around the calls.
Shares are of all samples, including start-up.

1. **Screening tool output: about 44%.** Every tool item passes the guardrails before an agent
   sees it (`ToolResultGuard._item` -> `Guardrail.handle`). The prompt-injection screen
   (`instruction_signals`, about 22%) runs every instruction pattern twice per item, once on
   whitespace-flattened text and once on the original; secret redaction (`SecretRedactor`, about
   10%) and PII redaction (about 6%) each run their own regex pass.
2. **The step lifecycle around each agent: about 20% inclusive** (`_Execution.run_step` and
   `attempt`), most of it the agent work it wraps. Of its own: budget charging and the LLM
   decorators (`BudgetedLLMClient`, `TracedLLMClient`, about 7% together) and tracing spans.
3. **Start-up imports: about 12%**, once per process (`bootstrap` pulls in the Postgres,
   Redis and MCP adapters even for an in-memory run). Paid once by the API and the worker, so it
   does not touch time per incident.

What this means for v2: CPU is not where a run's time goes. Time per incident is bounded by
the number and size of model calls and by Groq's rate limits, so v2 targets those: fewer and
smaller prompts (IP-26 log templates), not repeating work (IP-27 caching), and running steps in
parallel with an early stop (IP-25). The guardrail passes are the first place to look if CPU
ever matters, for example by combining the regexes into one pass; that is not in this sprint.

## Prompt tokens per run, offline (IP-26)

`uv run python -m tools.profile_run --runs 3 --optimizations <names>`, estimated prompt tokens
(characters / 4) for the same five-step run, measured on 2026-12-19:

| Optimizations | Model calls | Prompt tokens | Findings |
| --- | ---: | ---: | ---: |
| none (v1) | 7 | 14,733 | 5 |
| `log_templates` | 7 | 8,625 (-41%) | 5 |
| `parallel_early_exit,log_templates` | 5 | 5,644 (-62%) | 3 |

The scripted tools print 80 log lines per logs step from six patterns, so this is close to the
best case; real incidents mix more patterns. With early exit only the alerting service's
findings are reported, which is why there are 3.

## A repeated run with the cache (IP-27)

`uv run python -m tools.profile_run --runs 2 --json --simulate-groq --concurrency 4
--optimizations cache`: both runs share one in-memory cache and investigate the same closed
window, measured on 2026-12-19.

| Pass | Model calls | Prompt tokens (est.) | Seconds (simulated Groq) |
| --- | ---: | ---: | ---: |
| First | 7 | 14,733 | 53.2 |
| Repeat | 0 | 0 | 1.7 |

This is the cache's best case. Live, a fresh alert's window ends "now", so tool calls rarely
repeat; `GET /metrics` shows the real hit rate.

## Follow-ups skipped once the cause is confirmed (ADR-0044)

`uv run python -m tools.profile_run --runs 1 --simulate-groq --concurrency 4 --optimizations ""
--doubt`: the scripted critic finds the two orders claims unsupported, as it often does for a
symptom, while the metrics back the payments cause. Measured on 2026-12-20:

| v1, one run | Before | After |
| --- | ---: | ---: |
| Model calls | 10 | 7 |
| Steps | 9 | 6 |
| Prompt tokens (estimated) | 21,184 | 14,383 |
| Time under base-plan limits | 91.3 s | 48.0 s |

With every v2 optimization on, the same run still exits early in 13.4 s.
