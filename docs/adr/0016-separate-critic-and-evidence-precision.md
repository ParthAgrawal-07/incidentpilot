# ADR-0016: A separate critic checks every claim before it reaches the report

- **Status:** accepted
- **Date:** 2026-12-16
- **Story:** IP-15 (Critic agent and root-cause report)

## Context
Investigator agents already drop claims that cite ids no tool returned in their own step
(ADR-0014). That stops invented ids, but not two other failures: a claim that cites real
evidence which does not say what the claim says, and a claim whose cited excerpt was changed
on the way. FR-4 asks for a report where every claim is backed by evidence, and the eval
suite will score how many cited items really support their claim (evidence precision). The
agent that wrote a claim is a poor judge of it: it saw the same context and tends to agree
with itself.

## Decision
- **The critic is its own agent and its own step.** The planner ends every plan with a
  `critic` step that depends on all investigation steps. It is a *join* step: it starts when
  its dependencies have finished, whether they succeeded or not, so one failed agent does not
  stop the review.
- **Two checks, cheapest first.** (a) Deterministic: every cited id must be in the run's
  evidence store (all observations the run's tools returned) and the cited item must equal the
  stored one. Claims that fail are rejected with no model call. (b) Judged: one
  `LLMTask.CRITIQUE` call, temperature 0, with the rubric in `prompts/critic/v1.md`, returns
  `supported`, `partial` or `unsupported` and a reason per claim. `partial` keeps the claim
  with half its confidence.
- **One follow-up, then a decision.** For unsupported claims the critic adds one targeted
  follow-up step per original investigation step (same agent and service, a question naming
  the claims), at most three, plus a second critic round (`critic-recheck`) that joins them.
  This uses a new scheduler feature: a handler may return `new_steps`, which are validated and
  added to the running graph (a resumed run replaying the stored result adds nothing twice).
  Round two judges each pending claim with the new evidence. A claim still unsupported, or
  whose follow-up found nothing new, goes to `rejected_claims`. Round two never adds steps, so
  the loop always ends.
- **The report is a domain type.** `RootCauseReport` (root cause, service, category,
  confidence, evidence, verified findings, rejected claims, timeline) renders to JSON and
  Markdown and is served at `GET /v1/runs/{id}/report` (`verified`) and `/report.md`.

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| Let each investigator judge its own claims | No extra step | Same model, same context, agrees with itself | No independent check |
| Model-only critic | Simple | Pays to catch fake ids a dictionary lookup catches | Deterministic check first is free and exact |
| Loop until every claim is supported | Might rescue more claims | Unbounded cost and time | One follow-up round, then reject |
| Critic outside the graph, after the run | No scheduler change | Follow-ups would need a second run; no checkpoints or budget | Keeping it in the graph reuses retries, budgets and resume |
| Drop unsupported claims silently | Shorter report | Readers cannot see what was considered | `rejected_claims` with reasons keeps it auditable |

## Consequences
- Every run pays for one or two extra model calls; the budget's step limit grows by six to
  leave room for the critic, follow-ups and the recheck.
- The report's root cause is only ever a claim that survived both checks, so evidence
  precision can be measured on the critic's output.
- Steps can now be added while a run is going. `TaskGraph.extended` and `Run.extend` keep the
  graph a valid DAG, and a handler that adds a clashing step fails instead of corrupting it.
