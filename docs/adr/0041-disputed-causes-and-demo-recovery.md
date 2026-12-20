# ADR-0041: Disputed causes and recovery between demo incidents

- **Status** Proposed
- **Date** 2026-12-20

## Context

[FR-4 and FR-8](../requirements.md) require an evidence-backed diagnosis and a benchmark
that scores what the product actually reported. The ranking penalty in [ADR-0028](0028-rank-root-causes-by-causal-evidence.md)
could leave a disputed claim first. That allowed early exit, a patch proposal or a benchmark
hit even when evidence contradicted the claim. A second review also collected observations
before validating follow-up findings. An altered excerpt could reach the model that way.

In the [public demo](0036-public-live-demo.md), a failed reset could leave a prior fault
active in the next investigation. The HTTP adapter logged failures without telling the caller.

## Decision

- Keep contradicted findings visible with the reasons for their ranking. A disputed finding
  cannot supply the named cause. Apply the same eligibility rule when scoring candidates.
  A reviewed report without a named cause counts as an abstention. Unreviewed baselines
  still use their own ranked lists.
- Validate each follow-up once and deduplicate observations by citation ID before reuse.
  Reserve at least one slot in the recheck prompt for new evidence.
- Clear the demo services concurrently. Retry an unconfirmed reset once. If recovery still
  cannot be confirmed, let the existing demo lock expire instead of releasing it early.
  Failure to remove a quota record or run key must not prevent fault cleanup.

## Alternatives considered

A larger penalty cannot prevent a lone disputed candidate from winning. Deleting disputed
findings would hide useful counterevidence. Always releasing the demo lock would allow a
faster restart at the risk of mixing two faults.

## Consequences

More investigations may end without a named cause. Compare accuracy and abstentions on
fresh benchmark runs before changing ranking weights. Existing recordings remain historical.
If reset fails, the shop can be unavailable for the remaining lock lifetime. The demo
reports this through the status endpoint. The injected fault also has its own expiry.
