# ADR-0052: Time limits on every call, and circuit breakers for Groq and Cognito

- **Status:** proposed
- **Date:** 2026-12-25
- **Story:** engineering checklist (API timeouts, circuit breakers)

## Context
Calls to Groq, Cognito, Slack and the tool servers had timeouts. Postgres had none: a stuck
statement or an unreachable server held a request or a worker for as long as TCP allowed. Redis
only had redis-py's defaults, and those broke something: its 5 s read timeout also ends a
blocking read, so the live event stream of a run that was quiet for 5 s failed and the page had
to reconnect. No request had a limit of its own.

When Groq is down, every model call waited for the same timeouts again: up to three tries of 60 s
on each of two models, for every step of every run.

## Decision
| What | Limit | Then |
| --- | --- | --- |
| A request | 30 s | 504 `request-timeout`; a start can be retried with its key |
| Postgres: connect, free connection, statement | 5, 10, 15 s | the call fails; migrations and `index` have no statement limit |
| Redis: connect, answer | 5, 5 s, two quick retries | the call fails; blocking reads add the time they mean to wait |

The live event stream, approving or rejecting a fix, and deleting an account have no request
limit: the first lasts as long as the run, the others must not be cut off half done.

**Circuit breaker.** Five calls in a row without an answer (timeout, dropped connection or 5xx)
open it, and for 30 s callers skip that service at once. Then one call is let through; if it is
answered, calls resume. Refusals such as a wrong password or a 429 are answers and do not count.
There is one breaker per Groq model, so a run goes straight to the other model, and with both
open to the paths that need no model (the default plan, a report from evidence). One breaker
covers Cognito: sign-in then fails at once with the same 503 as before.

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| Breaker state in Redis | all processes learn together | another dependency in the failure path | each process learns after five calls |
| A library (`purgatory`, `aiobreaker`) | ready-made | a dependency for 60 lines | the logic is small and tested here |
| Breakers for Prometheus and Loki too | consistent | a run makes a few calls, and a missing source is something the critic must see | their 30 s timeout is enough |
| `statement_timeout` in Postgres | the server enforces it | does not help when the server is unreachable | asyncpg's limit covers both and cancels the statement |

## Consequences
- A slow database shows up as fast errors, which `GET /readyz` and the logs report.
- A bulk read added later must ask for its own limit, as `index` does.
- API processes keep one more Redis connection pool, for the event streams.
