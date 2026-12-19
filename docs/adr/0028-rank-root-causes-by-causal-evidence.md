# ADR-0028: Rank root-cause candidates by causal evidence, with the model's confidence last

- **Status:** accepted, amended by [ADR-0039](0039-reviews-that-fit-and-causes-first.md)
- **Date:** 2026-12-18
- **Story:** IP-32

## Context
`build_report` picked the root cause from the critic's verified findings by role, then whether
a category was named, the number of evidence sources and the model's own confidence. The
repository review pointed out that confidence says little about causation, and that the
cross-service cascades the benchmark now has (an alert on one service, the fault in a service
it depends on) need the dependency direction and the timing. The critic also had no way to
say that some evidence argues against a claim it otherwise supports.

## Decision
A pure scoring function in `domain/ranking.py` ranks the verified findings. Points:

| Signal | Points |
| --- | --- |
| Critic's role: cause / not given / contributor / uncertain / symptom | +4 / +2 / +1 / 0 / -2 |
| The claim names a fault category | +0.5 |
| Each independent evidence source, at most three | +1 each |
| The earliest evidence is at or before the alert's start | +1 |
| The alerting service depends on the claim's service, directly or not | +1 |
| Evidence from `git` (a commit or diff) at or before the alert's start | +1 |
| The critic lists evidence that contradicts the claim | -3 |
| The model's confidence (0 to 1) | added, so it only breaks near-ties |

The weights are a judgement, set so the critic's role dominates (a cause with no other
support still outranks a symptom with every signal) and each other signal can move a
candidate past one that lacks it. Equal scores keep their order.

The planner computes a `RankingContext` (alerting service, alert start, its upstream
services from the catalog) and stores it in the critic step's inputs; the recheck step
copies it. The critic's prompt (v4) adds `contradicted_by`, limited to ids shown for that
claim. The report carries each finding's score and the signals behind it.

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| Ask the model to rank | No weights to choose | The judgement we want to check is the model's own; not reproducible | The point is a ranking that can be explained and tested |
| Learn the weights from benchmark labels | Fitted to data | 69 scenarios, most from the same few fault families; easy to overfit | Revisit once IP-31's held-out set exists |
| Give the critic the catalog and alert directly | No extra step input | The critic would need the catalog port; the planner already has both | One small, serialisable input keeps the critic pure |

## Consequences
- An upstream cause seen before the alert outranks a more confident symptom at the alerting
  service, which is what the cascade scenarios test.
- Reports explain their ranking. Hypothesis tests pin the invariants: more evidence never
  lowers a score, a contradiction never raises it, naming the cause never ranks lower.
- Runs planned before this change have no ranking input; they rank without the timing and
  dependency signals.
- The weights should be checked against the benchmark (IP-31, IP-37) before they are tuned.
