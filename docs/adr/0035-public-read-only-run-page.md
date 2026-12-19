# ADR-0035: A public, read-only run page on Vercel

- **Status:** proposed
- **Date:** 2026-12-19
- **Story:** none (deployment)

## Context
ADR-0020 keeps every port of the VM on 127.0.0.1, so showing someone an investigation means
giving them an SSH tunnel. We want a link instead. The API was not built to face the internet:
`POST /v1/runs` has no login and every run spends Groq quota, and `/metrics` and `/docs` are
open. The budget is $20 to $25 a month.

## Decision
Vercel serves the existing run page as static files (`vercel.json` copies them from
`src/incidentpilot/api/ui`) and forwards `/v1/runs/...` to the VM. On the VM, an optional
overlay, `compose.public.yaml` (`make deploy-up PUBLIC=1`), adds a Caddy proxy with an automatic
TLS certificate. It is the only service published beyond 127.0.0.1, and it allows only `GET` on a
run, its report and its events, plus `/healthz`. Everything else is a 404, whether or not the
request came through Vercel.

The host is a `t4g.small` (2 GB) with 4 GB of swap and standard CPU credits. Health checks now
run every 60 seconds once a container is healthy: every 5 to 10 seconds they used about two thirds
of the idle CPU, close to what the instance earns in credits.

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| Publish the whole API behind a login | visitors could start runs | needs user accounts and rate limits; one leak spends the Groq quota | more than a demo link needs |
| The page calls the VM directly | no forwarding through Vercel | needs CORS and a looser content security policy | the rewrite keeps one origin and the page unchanged |
| Serve the page from Caddy too | one host | no CDN, and the page is down whenever the VM is | Vercel was asked for |
| Cloudflare Tunnel | no open ports | another account and daemon; still needs the route list | no gain over Caddy here |

## Consequences
- Anyone who has a run id can read its report, log excerpts included. Ids are random UUIDs and
  no route lists them, but a shared link is public. Use this only with the demo services.
- Visitors cannot approve or reject anything, and can start only the fixed demos of
  [ADR-0036](0036-public-live-demo.md).
- The VM's public name is written in `vercel.json`; a new IP means changing it.
- A new API route stays private until it is added to `Caddyfile`; unit tests check the list.
- There is no rate limit on the public reads. Docker's memory limits and standard CPU credits
  bound the damage to a slow demo, not a bill.
