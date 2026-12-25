# ADR-0050: Production starts closed, and every caller has a request limit

- **Status:** proposed
- **Date:** 2026-12-25
- **Story:** engineering checklist (roles, rate limiting)

## Context
Roles exist (ADR-0048), but only once someone sets `INCIDENTPILOT_ACCESS_FILE`. Until then
anyone who reaches the API can start runs, and every run spends model quota. ADR-0035 also
noted that the public reads had no limit: only the demo and sign-in counted callers.

## Decision
**Closed by default.** With `INCIDENTPILOT_ENVIRONMENT=production` (what `compose.deploy.yaml`
sets) and no access list, `POST /v1/runs` answers 503 `starting-runs-disabled` and the refusal
is audited. Alertmanager's webhook and the public demo are not affected: they have their own
secret and limits. On a laptop (`local`, `ci`) nothing changes, so `make e2e` and the benchmark
still need no key.

**Request limits.** An ASGI middleware counts every `/v1` request per caller and minute, before
any route runs, in three groups: reads (600), writes (60) and the webhook (300). Over the limit
the answer is a 429 problem with `Retry-After`. `/healthz`, `/readyz`, `/metrics` and the run
page are not counted. Counters live in Redis (`RequestCounter` port, one atomic script), so all
API processes share them; local mode counts in memory.

A caller is counted twice: as the visitor address the proxy passes on, and as the address that
really connected, with ten times the limit. The first can be made up by calling the proxy
directly, the second cannot. Addresses are kept only as hashes with the daily salt of ADR-0049.

If Redis fails or takes over 0.5 s, requests go through and a warning is logged.

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| Refuse to start without an access list | impossible to miss | breaks a deploy that only takes alerts | closing one route is enough |
| Limits in Caddy | refused before the API | stock Caddy has no rate limiter; a custom build to maintain | the API knows its routes and has Redis |
| Token bucket or sliding window | no double burst at a window's edge | more state per caller | twice the limit for a moment does no harm here |
| Refuse when Redis is down | strict | Redis trouble would take reading reports down too | the demo and sign-in limits still fail closed |

## Consequences
- A production deploy that started runs with a plain `POST /v1/runs` now needs a key:
  `make access-key`, then `INCIDENTPILOT_ACCESS_FILE`.
- One small Redis round trip per API request.
- Reading a run still needs only its id (ADR-0035); scoping reads by team is still open.
