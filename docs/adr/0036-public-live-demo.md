# ADR-0036: A public live demo with fixed failures and hard limits

- **Status:** proposed; the page itself is now [ADR-0040](0040-the-site-is-a-nextjs-app.md)
- **Date:** 2026-12-19
- **Story:** none (launch)

## Context
A visitor to the public page (ADR-0035) had nothing to open without a run id. The most convincing
thing to show is a real investigation, but every run spends Groq quota, the free tier allows only a
few requests a minute, and the server is one small VM. `POST /v1/runs` takes free text that reaches
a model's prompt, so it must stay private.

## Decision
The launch page (`web/`, static, built by `web/build.sh`) lets anyone start a demo through
`POST /v1/demo/runs`. The body is only the id of one of three presets in `api/demo.py`.
`DemoService` sends the demo shop normal traffic, injects the preset's fault, raises the alert it
causes and starts one normal run. It then restores the shop and waits 75 seconds, since the alert
rules look back one minute.

Limits, all kept in the shared `IdempotencyStore`: one demo at a time (a lock that expires), 20 a
UTC day, 3 per visitor address a day. Addresses are stored only as a salted hash whose salt is lost
at restart. `GET /v1/demo` shows everyone the demo in progress, so a second visitor can watch it.
A demo that cannot start its run gives its slots back.

With the demo on, Alertmanager's alerts start no runs. One fault fires up to three alerts, and
three runs at once exhaust the free tier. The feature is off unless `INCIDENTPILOT_DEMO_ENABLED`
is set, which `compose.public.yaml` does.

Recorded runs in `web/examples` keep the page useful when the limit is reached or the VM is down.

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| Open `POST /v1/runs` with a rate limit | no new route | free text reaches a prompt; a visitor picks the budget | too much to expose |
| Sign-in | real per-user limits | accounts, and fewer people try it | not worth it for a demo |
| Wait for the real Alertmanager alert | closest to production | a minute longer, and several runs per fault | slower and spends three times the quota |
| Recordings only | free | nothing to try | kept as the fallback |

## Consequences
- The daily limit bounds the cost: at most 20 runs, each within the run budget.
- Someone can use up the day's demos by calling the proxy directly with made-up addresses. That
  stops the demo until midnight UTC; it costs no more.
- The demo in progress is tracked in the API process, so this needs exactly one API process.
- The page offers the same presets as the API; a unit test checks it.
