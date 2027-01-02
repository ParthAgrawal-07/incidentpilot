# ADR-0072: People investigate their own incidents from what they give us

- **Status:** proposed
- **Date:** 2027-01-02
- **Story:** opening the site to customers

## Context
The site investigates failures of our own demo shop. To use IncidentPilot on their own systems people
had to run the whole stack on a server of their own. That is too much to ask before someone knows
whether the product helps them, and there was nothing on the site to sell.

Their systems are not reachable from our server, and should not be at first: connecting to a
Prometheus or Loki that a stranger names means calling addresses strangers choose, and keeping
long-lived credentials to production.

## Decision
A signed-in person gives us the incident: its logs, a table of metrics, what changed, when it began
and which services it involves. `POST /v1/account/incidents` starts a private run (ADR-0071) on it.

- **Same agents, other tools.** `MaterialTools` implements the `ToolPort` the agents already use. It
  answers their log, metric and change queries from the material. Nothing else in the pipeline changes:
  plan, citations, critic, causal ranking and calibrated confidence are the ones the benchmark measures.
- **Any format, within reason.** `domain/material.py` reads JSON lines and plain text, the usual time
  formats, `git log`, and a table as Grafana exports it. A stack trace stays with its error. A line
  without a time is kept and says so.
- **Nothing shared.** These runs skip the cache, the incident memory and the fix agent, which every run
  shares or which work on our repository. The planner sees a catalog with this incident's services only.
  A private step whose material is gone fails; it never falls back to our systems.
- **Short-lived.** Key and material are encrypted in Redis, which is not backed up. The worker deletes
  both when the run ends, and they expire after an hour in any case. The report keeps the lines that
  the agents read, after the guardrails took out passwords, keys, e-mail addresses and card numbers.
- **Limits.** On the person's own Groq key, so it costs us no tokens. One at a time for each account and
  10 a day (`INCIDENTPILOT_OWN_INCIDENTS_PER_DAY`), a refused key included. 200,000 characters of logs.
- **Off by default.** `make deploy-flags NAME=own_incidents TO=on` opens it, and `off` closes it without
  a restart.

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| Connect to the customer's Prometheus and Loki | no copying; works on every alert | we call addresses a stranger chose, and keep credentials to production | the next step, for customers who ask; needs its own design |
| An agent the customer installs | nothing leaves their network but results | a second product to build and support | too early |
| Upload files | larger logs | storage that costs money and has to be emptied | a run can't read more than fits here |
| Runs on our Groq key | nothing to set up | our free tier allows about five a day for everyone | belongs to a paid plan |

## Consequences
- The first useful report takes a few minutes and a free Groq key, and no installation.
- Times without a zone are read as UTC. The form has to say so.
- The telemetry check (ADR-0043) knows our metric names. For pasted metrics it only knows that they are
  there, so the confidence of these reports rests on the critic and on JSON logs. The benchmark does not
  cover pasted logs yet, so we have no accuracy number for them, and must not claim one.
- One worker takes one run at a time. Several customers at once need a second worker (ADR-0049).
- Log lines of our own server can hold a rejected claim about a customer's incident. They are deleted
  after 7 days.
- API and workers have to be upgraded together, as the deploy does, before the flag goes on.
