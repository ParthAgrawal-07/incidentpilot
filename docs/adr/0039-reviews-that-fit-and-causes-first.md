# ADR-0039: Reviews that fit the model's limits, and clear causes first

- **Status:** proposed
- **Date:** 2026-12-19
- **Story:** none (found on the public demo)

## Context
On the live demo (ADR-0036), the review failed in 4 of the 11 stored runs, and runs that finished could name the wrong
cause. Replaying them showed why:

1. The critic's reply, reasoning included, was limited to 2,048 tokens. With eight claims it was
   cut off, and the retry at temperature 0 was cut off at the same place.
2. Evidence was repeated under every claim that cited it. Twelve claims came to more than the 8,000
   tokens Groq's base plan accepts, so the request was refused.
3. `role` was optional in the schema the model was sent, and it was often left out. The ranking gave
   such a claim +2, meant for reviews from before roles. "No commits were made" collected every
   other bonus and tied with the real cause at 6.4.
4. Long log lines kept their start only, but a traceback names the error on its last line.

## Decision
- **Reviews fit.** The critic (prompt v5) sends each piece of evidence once and claims refer to it by
  id. It asks about at most 6 claims or 7,500 characters a call, with room for 3,500 tokens of reply.
  Claims in other calls are listed by text, so explanations can still be compared. A batch the model
  cannot finish or the provider refuses is halved. One claim that still fails gets no verdict and
  goes to a follow-up; the step fails only when no claim got one. Rate limits and outages are not
  split, only retried as before.
- **Every verdict has a role.** The schema requires it. If it is still missing the claim is
  `uncertain`, so it cannot be the cause.
- **Clear causes first.** A claim the critic called a cause, with nothing contradicting it, ranks
  before all others; the score of ADR-0028 orders each group. The prompt says that the cause is the
  deepest failure shown, and that "errors were logged" is a symptom and "nothing changed" is neither.
- **Both ends survive trimming**, in the log tool, the guardrail and the critic.

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| Only raise the reply limit | one line | a request and its reply share the 8,000 tokens, so long reviews are refused instead | trades one failure for the other |
| Detect "nothing found" claims with patterns | no model needed | every phrasing is a new pattern | the critic can tell, if it is asked |
| Drop the weakest claims | always one call | may drop the cause | a second call is cheaper |

## Consequences
- A long review takes several calls, spaced out by the per-minute limit, so its timeout is now 240 s.
- Runs stored before this keep the cause they named; only new reviews change.
- More runs may name no cause, where they used to name an unlabelled claim.
- The benchmark has to be run again: the numbers in the README are from before this change.
