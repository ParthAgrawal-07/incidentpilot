# ADR-0034: Cache window-pinned tool results and model replies by exact key

- **Status:** accepted
- **Date:** 2026-12-19
- **Story:** IP-27

## Context
The same work is repeated more often than it looks: a retried step calls its tools again, a
run re-investigated after the fact queries the same closed window, a benchmark repeat asks the
planner the same question about the same alert, and the critic's follow-up re-reads a diff the
code agent already read. Every repeated model call costs tokens against a per-minute limit
(docs/perf/fanout-sweep.md). A cached answer must never cross incidents: evidence from one
incident's window shown as another's would make a report wrong in a way nobody can see.

## Decision
With the `cache` optimization (ADR-0031), two decorators (Decorator pattern) wrap the tool port
and the model client, inside the tracing decorators so the cache result lands on the same span:

- `CachingTools` keys a call by the SHA-256 of canonical JSON (sorted keys) of the tool name and
  all arguments, and only caches calls pinned to a window (`start`/`end` or `since` in the
  arguments: logs, metrics, commits) or timeless (`show_diff`, `search_runbooks`). Any other
  call goes straight through. The window is part of the key, so another incident's window is
  always a miss. TTL `INCIDENTPILOT_TOOL_CACHE_TTL_S` (300 s).
- `CachingLLMClient` keys a call by the models the routes may use, the task, the prompt version,
  every message, the reply schema, the temperature and the token limit. A hit returns the
  stored reply with zero usage and cost, so the run's budget is not charged. TTL
  `INCIDENTPILOT_LLM_CACHE_TTL_S` (3600 s).

Failures are never cached; an unreadable entry or a failing cache is logged and called
through. The store is a `Cache` port: Redis (`RedisCache`) when the API and workers run on
Redis, so they share entries and counters; one in-process `InMemoryCache` in local mode, with
a size cap. Hits and misses are counted per layer and served by the API at `GET /metrics` as
`incidentpilot_cache_requests_total{layer, result}`, and set on the current span as
`incidentpilot.cache.tool` or `incidentpilot.cache.llm`.

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| Semantic (embedding) cache for the model | Hits on paraphrases | A near match can return another incident's answer; needs an embedding model | Wrong answers are worse than misses |
| Groq's own prompt caching | No code | Discounts input tokens only, does not skip the call or its rate limit | Complements, does not replace, this |
| Cache every tool call | More hits | A call without a window could return another incident's data | Breaks the one rule that matters |
| Cache inside each adapter | Fewer layers | Every adapter re-implements keys, TTLs and counters | The decorator does it once for all |

## Consequences
- Offline, a repeated run makes no model calls (7 to 0) and, with simulated Groq limits, takes
  1.7 s instead of 53 s. A first pass gains nothing.
- While an alert is fresh the window ends "now", so live tool calls rarely repeat; most live
  hits are expected from the planner (same alert, same catalog), retries, follow-ups and
  re-investigation of past incidents. `make bench-compare` and `/metrics` show the real rate.
- At temperature above 0 a cache hit returns the earlier answer instead of a new sample; with
  the benchmark at 0 this changes nothing.
