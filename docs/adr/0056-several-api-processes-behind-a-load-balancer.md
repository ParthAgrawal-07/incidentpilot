# ADR-0056: Several API processes behind a load balancer

- **Status:** proposed
- **Date:** 2026-12-26
- **Story:** engineering checklist (stateless servers, load balancing, horizontal scaling)

## Context
ADR-0049 made it safe to run several workers and almost safe to run several API processes. Two
things were left. The live demo's progress was in the memory of the process that started it, so
another process told visitors that no demo was running. And every API process migrates the database
when it starts: four that started together on an empty database failed. Nothing in the deploy
spread requests either.

## Decision
**The demo's progress is on a board in Redis.** `DemoBoard` is one text with an expiry. The process
that accepts a demo still plays it, holding the lock it always had, and writes each stage. Every
process reads the board for `GET /v1/demo`. The board is cleared before the lock is released, so an
old demo cannot overwrite the next one. If the process dies, the board and the lock run out together.
Without Redis the demo still ends properly and puts the shop back.

**One process migrates at a time.** `migrate` takes a Postgres advisory lock for its transaction.
The others wait and find nothing to do.

**A load balancer in Compose.** `APIS=2`, or `DEPLOY_APIS=2` in `.env`, adds `compose.balanced.yaml`: a
Caddy that finds the copies through Docker's DNS and sends each request to the one with the fewest
open. A copy that does not take the connection is skipped within a second. A request that a copy
has already taken is repeated only if it is a GET. The public proxy goes through the balancer.

CI starts the deploy with two API processes, runs the whole smoke test through the balancer, then
kills one copy and checks that no request fails.

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| Sticky sessions | the demo could stay in memory | a visitor who joins later still sees nothing | the state has to be shared |
| The worker plays the demo | the API does no long work at all | the worker needs the demo shop's fault endpoints and a new kind of job | more than this needs; the lock already makes it safe |
| `uvicorn --workers 2` | no balancer | `/metrics` counts one process at random; a stuck process is not seen | containers are watched and scraped one by one |
| Nginx | well known | open source Nginx re-reads DNS only with workarounds | Caddy is already in the deploy |
| AWS load balancer | works across machines | costs about as much as the VM | the owner's decision, with a second VM |

## Consequences
- The API can lose a process without a visitor noticing. The VM, Postgres and Redis are still
  single.
- The balancer goes by whether a copy takes the connection. A copy listens only after it has
  reached and migrated the database. A load balancer across machines should ask `/readyz`.
- Going back to one process needs a `make deploy-down` first, because the balancer holds the port.
- If the process that plays a demo is killed, no new demo can start until the lock runs out, as
  before.
