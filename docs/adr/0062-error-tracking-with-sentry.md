# ADR-0062: Error tracking with Sentry's free plan, and nothing about people in it

- **Status:** proposed
- **Date:** 2026-12-27
- **Story:** app checklist (error tracking, health checks)

## Context
Errors of the API and the worker end up in Loki, where someone has to look for them. Errors in a
visitor's browser are seen by nobody. Tracking must cost nothing and must not hand visitors' data to
another company.

## Decision
With a DSN set, every `ERROR` log line of the API and the worker, and every uncaught error in the
browser, goes to a Sentry project, which groups them and sends an email about a new one. Without a
DSN nothing is set up, nothing is sent and the page's security policy stays as it was.

- **A new event, not a cleaned one:** both sides build the report from a short list of parts: kind of
  error, first line of the message without secrets and email addresses, stack, service, run id (API and
  worker) or page path (browser). Requests, cookies, headers, variables, user and IP address are not
  on the list. Only the first line, because Postgres and Pydantic put people's values in the later ones.
  Of a log line only the words in our code go, never the values filled in.
- **Within the free plan:** the same error is sent once in 5 minutes by each process, and a page sends
  at most 5. No traces, replays, logs or metrics are sent.
- **Light for visitors:** the browser loads the code that talks to Sentry with the first error.
- **A wrong DSN** is logged and the app starts without it.

Two gaps are closed along the way. The worker has a health check: it touches a file with every
heartbeat, and is unhealthy once the file is a minute old. Loki deletes logs after 7 days; until now it
kept them until the disk was full. An alert, `ApiErrors`, fires when over 5% of requests fail.

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| Loki and Grafana only | nothing new | no grouping, no browser errors, no email | someone has to look |
| Sentry or GlitchTip on our VM | data stays with us | more containers and memory than the VM has to spare | a bigger server costs money |
| `@sentry/nextjs` | server errors of the site too | large, wraps the build, wants an account token | Vercel's own logs show those |
| The browser reports to our API | no policy change | an open endpoint that anyone can fill | more to guard than it saves |

## Consequences
- The owner opens the Sentry account. The free plan had 5,000 errors a month, one user and 30 days of
  history on 2026-12-26. It has no way to pay for more, so past the limit reports stop and nothing is
  charged.
- A run id in a report opens that run's page for whoever can read the Sentry project.
- Two more packages: `sentry-sdk`, and `@sentry/browser` in the site.
- After a deploy that changes a file in `observability/`, those containers are restarted.
