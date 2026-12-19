# ADR-0033: Show the logs agent one entry per log pattern, mined with a Drain-style parser

- **Status:** accepted
- **Date:** 2026-12-19
- **Story:** IP-26

## Context
The logs agent asks Loki for up to 80 lines per step and shows the model every line that fits
`INCIDENTPILOT_MAX_EVIDENCE` and `INCIDENTPILOT_MAX_EVIDENCE_CHARS` (ADR-0014). During an
incident most of those lines come from a handful of print statements: the same error, logged
once per request. On Groq's base plan tokens per minute set the pace of a run
(docs/perf/fanout-sweep.md), and a free-tier run had to cut evidence to 20 items to fit at all.
Every claim must still cite a real log line the agent was shown (ADR-0014, ADR-0016).

## Decision
With the `log_templates` optimization (ADR-0031), the logs agent mines its evidence into
templates (`domain/logmining.py`) and shows one entry per template instead of one per line.
The entry is the template's first real line, prefixed with how many lines match, when the first
and last were logged, the pattern with its variables as `<*>`, and the id of the last line. The
model may cite either example; both are real lines and both are kept as the step's evidence,
so grounding, the critic and citation validity work unchanged. A pattern seen once is shown
as the line itself. Every line is still kept in the step's evidence for the audit trail.

The parser is our own Drain (He et al., ICWS 2017): mask obvious variables (numbers, hex ids,
UUIDs, IPs, `key=value` values), route each line by its length and first two tokens, then join
the most similar group at a similarity of 0.5 or more, turning differing positions into
wildcards. About 150 lines, pure, with unit and Hypothesis tests.

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| Truncate to the first N lines | Trivial | Drops rare lines, which are often the clue; counts are lost | Loses information the model needs |
| Embedding-based clustering | Groups paraphrases | Needs an embedding model per call, a threshold that is hard to explain, no readable template | Heavy, slow and opaque for log lines from print statements |
| drain3 library | Mature | A dependency with its own persistence and config for 150 lines of logic; harder to explain in a review | Implementing it keeps every rule visible and tested |
| Template only, no real line | Shortest | The model never sees a real value (e.g. the bad fee) and cannot cite the template | Citations must point to real lines |

## Consequences
- Offline, a run's estimated prompt tokens drop 41% (14,733 to 8,625) with the same findings;
  with early exit as well, 62% (to 5,644). Live tokens and accuracy come from
  `make bench-compare`.
- The model sees counts and time spans it did not see before, which may help it tell a flood
  from a one-off; it sees fewer distinct values per pattern, which may hurt where the variable
  part is the clue. The bench measures which wins.
- Lines whose first two tokens vary (for example a timestamp before the level) only group when
  those tokens are masked; JSON logs from the demo services start with constant keys.
