# ADR-0027: Log context and metric trends come from the tool server as screened excerpts

- **Status:** accepted
- **Date:** 2026-12-18
- **Story:** IP-33

## Context
Investigators showed the model one-line summaries: a log line without what came before it,
and a metric as last, min, max and mean over the whole window. Neither says what changed
when the incident started. PR #66 gave diff hunks and runbook sections to the model as
excerpts: the repo server puts the text in each item's `data["text"]`, and the guard adds it
to the summary, so the full guardrail chain (redaction, injection screening, size limit)
sees it (ADR-0018). Excerpts make items longer, and on Groq's free tier a request over 8,000
tokens is refused outright.

## Decision
Build log context and metric trends in the observability server, the same way:

- `search_logs(context=n)`: each of the newest matches (at most 5) gets the lines its service
  logged in the 60 s before it (at most 5), oldest first with their times, from one extra
  Loki query per match. A failed context query leaves that line without context.
- `query_metrics(around=t)`: each series gets its last value before `t`, its first at or
  after `t` and its peak after `t`, with times, computed from every point, not only the
  kept ones.

The logs agent asks for 3 lines of context; the metrics agent passes the alert's start. The
guard treats `search_logs` and `query_metrics` like `show_diff` and `search_runbooks`. The
evidence size limit per step, which counts the excerpts, becomes a setting
(`INCIDENTPILOT_MAX_EVIDENCE_CHARS`, default 24,000 characters as before).

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| Build excerpts in the agents from extra tool calls | Tool server unchanged | The excerpt is assembled after the guard, so it needs its own screening path; more agent code | One screening path for every excerpt is simpler to trust |
| Ask Loki for lines after the match too | More context | Loki's query API returns newest first only, so "after" needs a second query per line | What led to an error is the useful part; keep it to one query |
| Send the raw metric points to the model | Nothing lost | Up to 60 points per series, four series per step: most of a free-tier request | A three-point trend carries the change in a few tokens |

## Consequences
- The model sees what happened just before an error and how each golden signal moved at the
  incident's start; both are screened like any other tool text.
- `search_logs` with context makes up to 5 more Loki queries per call; the tool contract
  gains two optional arguments and an optional `text` field (pinned contract regenerated).
- Longer items use up the evidence size limit sooner. On the free tier, lower it (about
  16,000 characters with 20 items is an estimate) and check for HTTP 413s.
