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
        +to_json() dict
        +to_markdown() str
    }
    class Critique {
        +ClaimVerdict[] verdicts
    }
    CriticAgent ..> Critique : asks the model for
    CriticAgent ..> Review : keeps between rounds
    CriticAgent ..> RootCauseReport : builds
    Review o-- PendingClaim
    Review o-- RejectedClaim
    RootCauseReport o-- RejectedClaim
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

The root cause is the most confident verified finding, preferring one with a category. The
timeline lists every verified observation, oldest first (at most 20). The report is in the
critic step's output under `report`; the API serves it as `verified` in
`GET /v1/runs/{id}/report` and as Markdown at `GET /v1/runs/{id}/report.md`.
