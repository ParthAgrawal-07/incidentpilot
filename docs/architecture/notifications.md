# Notifications

A finished run is announced outside IncidentPilot (ADR-0047). The domain builds a `RunNotice`
from the run; adapters for Slack and PagerDuty send it. Nothing is sent unless a secret is set.

## Classes

```mermaid
classDiagram
    class RunNotice {
        run_id
        kind: NoticeKind
        alert_name
        alert_service
        severity
        dedup_key
        root_cause
        certainty
        what_happened
        what_to_do
        seen_before
        url
        headline()
    }
    class NoticeKind {
        <<enumeration>>
        DIAGNOSED
        INCONCLUSIVE
        NEEDS_APPROVAL
        FAILED
    }
    class Notifier {
        <<port>>
        notify(notice)
    }
    class SlackNotifier {
        webhook URL (secret)
        escapes report text
    }
    class PagerDutyNotifier {
        routing key (secret)
        min_severity
        Events API v2 trigger
    }
    class Notifications {
        notifiers
        timeout_s
        logs failures, never raises
    }
    RunNotice --> NoticeKind
    Notifier <|.. SlackNotifier
    Notifier <|.. PagerDutyNotifier
    Notifier <|.. Notifications
    Notifications o-- Notifier
    Worker --> Notifier : notify(notice_of(run))
```

## When a run stops

```mermaid
sequenceDiagram
    participant W as Worker
    participant S as StateStore
    participant M as IncidentMemory
    participant N as Notifications
    participant SL as Slack webhook
    participant PD as PagerDuty Events API
    W->>S: save the finished run
    W->>M: remember (best effort)
    W->>W: notice_of(run): kind, cause, plain summary, link
    W->>N: notify(notice)
    par each with its own timeout
        N->>SL: POST message (text escaped)
    and only at or above the minimum severity
        N->>PD: trigger with dedup_key = alert name, service, start
    end
    Note over N: a failure is logged by type only, the run is already saved
```

| Setting | Meaning |
| --- | --- |
| `INCIDENTPILOT_SLACK_WEBHOOK_URL` | Slack incoming webhook; must be on hooks.slack.com |
| `INCIDENTPILOT_PAGERDUTY_ROUTING_KEY` | Events API v2 integration key, 32 characters |
| `INCIDENTPILOT_PAGERDUTY_MIN_SEVERITY` | lowest alert severity that pages (default `critical`) |
| `INCIDENTPILOT_PUBLIC_URL` | address of the app, for the "Open the report" link |
| `INCIDENTPILOT_NOTIFY_TIMEOUT_S` | time each notifier gets (default 10 s) |
