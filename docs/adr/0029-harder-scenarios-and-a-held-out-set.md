# ADR-0029: Harder benchmark scenarios, a "no cause" ground truth and a held-out fault type

- **Status:** accepted
- **Date:** 2026-12-18
- **Story:** IP-31

## Context
The repository review showed that in the first 54 scenarios the alerting service is always
an acceptable root cause, and a fixed rule using only the alert's name reaches 98.1% top-3
accuracy. The review fixes added 15 cascades and an `alert-only` control. Still missing:
scenarios with more than one failure, misleading changes, missing telemetry, misleading
errors from healthy services, cases where the evidence cannot show the cause, and a set of
fault types kept away from tuning (FR-8, ADR-0021).

## Decision
- **Three demo faults** that change the evidence, not the behaviour: `quiet_logs` (no log
  lines), `quiet_metrics` (`/metrics` answers with no samples, so `up` stays 1 and no
  ServiceDown fires) and `log_noise` (misleading error lines, metrics untouched).
- **Five scenario kinds, two scenarios each**, all with the alert upstream of the fault:
  `two-faults`, `misleading-deploy`, `missing-telemetry`, `noisy-neighbour`, `no-cause`.
- **`expect_no_cause`** on the ground truth. In `no-cause` scenarios the faulty service is
  silent, so its callers show that it failed but not why. There, naming no cause is right
  and naming any cause is wrong; `service` and `category` still record what was injected.
- **A held-out fault type.** Every scenario whose root cause is a `latency` fault (15) is
  listed in `subsets/held-out.txt`, written by the generator; a test keeps them out of the
  nightly subset, which is what prompt and ranking changes are judged on. Latency was chosen
  because its category (application) is also covered by `error_rate`, so the nightly subset
  still covers every category.

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| Label `no-cause` with the injected cause | No scorer change | Rewards guessing a category the evidence cannot show | The point is to reward saying "not enough evidence" |
| Hold out a whole category (e.g. network) | Cleaner split | The nightly subset must cover every category | Holding out one of two application fault types keeps coverage |
| Hold out new kinds only | No change to nightly | New kinds reuse the same fault types, so they are not unseen faults | A fault type the prompts never saw is the stronger test |
| Commit code changes so the agents can see the deploy | `misleading-deploy` and the bad-commit scenarios become visible to the code agent | The bench would commit and revert in the developer's checkout | Needs its own decision (see Consequences) |

## Consequences
- `alert-only` scores 0% on the 25 cross-service scenarios, so accuracy there needs evidence.
- The nightly subset swaps two latency scenarios for one `two-faults` and one
  `noisy-neighbour` scenario; nightly results before and after are not comparable.
- The bench applies code changes to the working tree without committing them, and the code
  agent reads only committed history. So the deploy in `misleading-deploy`, like the bad
  commits in the hand-written scenarios, is not yet visible to it as a commit. Fixing that
  (for example, committing in a scratch worktree the repo server reads) is a separate story.
- Whether each new scenario fires its alert is checked on the live stack, as for the others.
