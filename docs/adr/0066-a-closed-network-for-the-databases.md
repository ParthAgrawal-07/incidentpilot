# ADR-0066: A closed network for the databases

- **Status:** proposed
- **Date:** 2026-12-29
- **Story:** app checklist (outgoing traffic, firewall, denial of service)

## Context
Every container of the deploy shared one Docker network. The demo shop, which visitors break on purpose,
could open a connection to Postgres and Redis, and Redis has no password. The databases could also open
connections to the internet, which they never need and which someone inside one would use to send data out.

The public proxy already lets only listed routes through, with small bodies, and the API limits each
caller (ADR-0050). A client could still hold many connections open by sending its headers very slowly.

## Decision
Postgres, Redis and the backups move to a Docker network called `data` that is `internal`: it has no route
out. The API and the workers are on it and on the default network. Nothing else is. The deploy smoke test
checks both directions.

The public proxy gives a connection 5 s to send its headers and closes an idle one after 2 minutes.

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| Close off every container | the monitoring has no way out either | Docker does not publish a port of a container that is only on an internal network, and Grafana is reached through one | breaks the SSH tunnel |
| An outgoing proxy with a list of allowed hosts | the app could only reach Groq, Cognito and GitHub | one more service, on a server with little memory left | the app opens no address that a visitor gives it |
| A managed firewall in front of the API | rules for known attacks, kept up to date | a monthly price | costs money |
| Limits on reading the body too | ends slow uploads as well | Go counts them from the start of the request, so they end live event streams | the API answers a slow request with 504 (ADR-0052) |

## Consequences
- The first deploy with this recreates Postgres and Redis, so the API is away for a little longer than
  usual. The data is on a volume and stays.
- A new service that needs a database has to say so, with `networks: [default, data]`.
- The site itself is behind Vercel, which absorbs floods on every plan. The API's own address has
  what AWS gives every instance, and the limits above.
