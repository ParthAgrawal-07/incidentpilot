# ADR-0047: Finished runs are announced in Slack and PagerDuty

- **Status:** accepted
- **Date:** 2026-12-20
- **Story:** review follow-up (integrations, P2)

## Context

A run's result was only on the run page and in the API. An on-call engineer had to know a run
existed and go and look. The review asked for Slack, PagerDuty and other integrations, because
that is where incident work already happens.

## Decision

- A domain `RunNotice` is built from a run that has just stopped (succeeded, partial, waiting
  for approval or failed). It carries the alert, the named cause, its certainty and the plain
  summary of ADR-0045, and a link to the run page. It never carries raw evidence: log lines can
  hold customer data, and a channel is a wider audience than the run page.
- A `Notifier` port, with two adapters:
  - **Slack**, through an incoming webhook. Report text is escaped, so a claim cannot ping a
    channel (`<!here>`) or hide a link; only the "Open the report" link is a real link. The
    webhook must be on `hooks.slack.com`.
  - **PagerDuty**, through the Events API v2. Each notice is a `trigger` whose `dedup_key` is
    the alert's name, service and start time, so a re-run or a second notice for the same firing
    alert updates one PagerDuty incident instead of opening another. Only alerts at or above
    `INCIDENTPILOT_PAGERDUTY_MIN_SEVERITY` (critical by default) page anyone.
- The worker sends the notice after saving and remembering the run, best effort: each notifier
  has a timeout (`INCIDENTPILOT_NOTIFY_TIMEOUT_S`, 10 s) and a failure is logged with its
  exception type only (the text can hold the webhook URL) and never fails the run.
- Both secrets are optional settings; with neither set nothing is built and nothing is sent.
  `INCIDENTPILOT_PUBLIC_URL` sets the link and must be a plain http(s) address.

## Alternatives considered

| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| A Slack app with a bot token | Threads, buttons, updates to one message | An app to install and review; a token with workspace scopes | A webhook is one channel and one secret; enough to be told |
| Alertmanager routes to PagerDuty | Already in the stack | Pages on the alert, before any diagnosis | Both can run: Alertmanager pages early, this adds the cause to the same alert |
| Generic outgoing webhook | Any tool | Every receiver needs its own glue | Slack and PagerDuty cover most teams; the port makes a third adapter small |
| Notify from the API on every status change | More updates | Noise; the API does not see the worker's end | One notice when a run stops is what a person acts on |

## Consequences

- An approved or rejected fix is not announced again: the person deciding is already looking.
- PagerDuty incidents opened here must be resolved in PagerDuty; IncidentPilot sends no
  `resolve`, because a diagnosis does not mean the fault is gone.
- Slack's text is clipped to 600 characters a field so a long claim stays readable.
- Teams, Opsgenie and others are a new adapter behind the same port.
