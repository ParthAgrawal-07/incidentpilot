# Critic and root-cause report (IP-15)

The critic reviews every finding before it reaches the report (ADR-0016). It runs as a join
step at the end of every plan, and may add one round of follow-up steps to the running graph.

## Classes

```mermaid
classDiagram
    direction LR
    class CriticAgent {
        +action = "critic"
        +__call__(ctx) StepResult
    }
    class Review {
        +Finding[] verified
        +PendingClaim[] pending
        +RejectedClaim[] rejected
    }
    class PendingClaim {
        +Finding finding
        +str reason
        +str follow_up
    }
    class RejectedClaim {
        +str step_id
        +str claim
        +str reason
    }
    class RootCauseReport {
        +str root_cause
        +str service
        +RootCauseCategory category
        +float confidence
        +Evidence[] evidence
        +Finding[] findings
        +RejectedClaim[] rejected_claims
        +TimelineEntry[] timeline
        +RankedCandidate[] ranking
        +Certainty certainty
        +float model_confidence
        +str[] insufficient_reasons
        +Assessment telemetry
        +str[] adjustments
        +Recurrence recurrence
        +PlainSummary plain
        +may_propose_fix() bool
        +to_json() dict
        +to_markdown() str
    }
    class Telemetry {
        +Signal[] signals
        +Coverage coverage
    }
    class Assessment {
        +Hypothesis[] hypotheses
        +str[] symptoms
        +str[] silent
        +agrees(service, category) float
        +is_symptom(service) bool
    }
    class Hypothesis {
        +str service
        +RootCauseCategory category
        +float support
        +str reason
    }
    class Calibration {
        +float confidence
        +Certainty certainty
        +str[] reasons
    }
    class Critique {
        +ClaimVerdict[] verdicts
    }
    class RankingContext {
        +str alert_service
        +str alert_name
        +datetime alert_start
        +set~str~ upstreams
        +dict dependencies
    }
    class RankedCandidate {
        +str claim
        +float score
        +str[] signals
    }
    CriticAgent ..> Critique : asks the model for
    CriticAgent ..> Review : keeps between rounds
    CriticAgent ..> RootCauseReport : builds
    Review o-- PendingClaim
    Review o-- RejectedClaim
    RootCauseReport o-- RejectedClaim
    RootCauseReport o-- RankedCandidate
    CriticAgent ..> RankingContext : reads from its step inputs
    RootCauseReport ..> Telemetry : read from the evidence store
    Telemetry ..> Assessment : causes vs symptoms (ADR-0043)
    Assessment o-- Hypothesis
    RootCauseReport ..> Calibration : confidence and certainty
    class Recurrence {
        +Precedent[] same
        +Precedent[] related
        +recurring() bool
    }
    class PlainSummary {
        +str what_happened
        +str what_to_do
        +str how_sure
        +str seen_before
    }
    RootCauseReport o-- Recurrence : vs past incidents (ADR-0045)
    RootCauseReport o-- PlainSummary
```

## The review loop

```mermaid
flowchart TD
    inv[investigation steps finish<br/>succeeded or not] --> c1[critic, round 1]
    c1 --> det{cited ids in the<br/>evidence store and unchanged?}
    det -- no --> rej[rejected_claims]
    det -- yes --> judge[one CRITIQUE call<br/>supported / partial / unsupported]
    judge -- supported --> ver[verified]
    judge -- partial --> half[verified, confidence halved]
    judge -- unsupported --> fu[one follow-up per original step<br/>at most 3, plus critic-recheck]
    fu --> c2[critic-recheck, round 2]
    c2 --> more{follow-up found<br/>new evidence?}
    more -- no --> rej
    more -- yes --> judge2[CRITIQUE again with the new evidence]
    judge2 -- supported or partial --> ver
    judge2 -- unsupported --> rej
    ver --> report[RootCauseReport]
    half --> report
    rej --> report
```

Round 2 also judges new claims the follow-ups made, and never adds more steps.

## The report

Verified findings are ranked by causal evidence (ADR-0028): the critic's role for the claim,
whether it names a fault category, how many independent sources back it, whether its evidence
starts before the alert, whether the alerting service depends on its service, a code change
before the alert, and evidence the critic says contradicts it; the model's confidence only
breaks ties. The planner puts the alert's service, start and upstream services on the critic
step (`inputs.ranking`), and the recheck step copies them. The top finding is the root cause
unless the critic called it a symptom, contributor or uncertain. The report's `ranking` lists
each finding's score and signals, and the Markdown report explains them under "Why this
ranking". The timeline lists every verified observation, oldest first (at most 20). The report is in the
critic step's output under `report`; the API serves it as `verified` in
`GET /v1/runs/{id}/report` and as Markdown at `GET /v1/runs/{id}/report.md`.
