# ADR-0071: Investigations only their owner can read

- **Status:** proposed
- **Date:** 2027-01-02
- **Story:** opening the site to customers

## Context
Anyone with a run's id can read its report (ADR-0035). That suits the demo, whose reports hold only
data of our own shop. People are to investigate their own incidents next, and those reports quote
their logs. A link that gets around must not open one.

Runs are also shared in less visible ways: every finished run teaches the planner through the incident
memory (ADR-0019), and is announced in the Slack and PagerDuty of whoever runs the server (ADR-0047).

## Decision
A run can be **private**. The mark is an input of its planning step, so it is stored with the run and
no lookup can lose it. Anything but a plain `false` counts as private.

- Its page, report, Markdown and live events answer only to a session of the account that started it.
  Everyone else gets the 404 of a run that does not exist. Nothing in between may cache the answers.
- It is in the owner's history before it is saved, so there is no moment when it belongs to nobody, and
  deleting the account always finds it.
- It never enters the incident memory and is never announced.
- `python -m incidentpilot failed` shows that it failed, not what it was about, and does not start it
  again.

Nothing starts a private run yet. That comes with [ADR-0072](0072-investigate-your-own-incident.md).

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| Make every run private | one rule | the demo is meant to be watched and shared | two kinds of run really exist |
| A column or table that says who owns a run | easy to query | a missing row would show the run to everyone | this fails open |
| A secret in the link | sharing stays easy | a link in a chat or a log is the leak we want to prevent | can be added later as "share this report" |
| Workspaces with several members | teams | roles, invitations, billing per team | the next step once people ask for it |

## Consequences
- One more query for each read of a private run. Ordinary runs cost the same as before.
- A private report can't be shared by its link yet. The Markdown can be copied.
- Whoever runs the server can still read the database. The privacy page has to say so.
- The previous release does not know the mark, and would show private runs to anyone with the id. Before
  going back to it, switch off what starts them and delete those runs.
