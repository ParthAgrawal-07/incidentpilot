# ADR-0015: The HTTP API creates runs idempotently, and the alert webhook fails closed

- **Status:** accepted
- **Date:** 2026-12-16
- **Story:** IP-14 (API, Alertmanager webhook, end-to-end run)

## Context
Until now a run could only start from code. IP-14 lets people and Alertmanager start one over
HTTP and read the result. Three things make that harder than a plain CRUD route. Clients and
Alertmanager retry, so the same request can arrive twice, and each duplicate would plan and
pay for a second run. The webhook is reachable by anything on the network, so a forged alert
would spend LLM budget. And the project must still run on one laptop with no Postgres or
Redis (NFR: local first), while the same code scales out to separate workers.

## Decision
- **Routes.** `POST /v1/runs` (start from an alert), `GET /v1/runs/{id}` (status and steps),
  `GET /v1/runs/{id}/report` (findings, root cause, cited evidence, prompts, usage),
  `POST /v1/webhooks/alertmanager` and `GET /healthz`. OpenAPI is served at `/docs`.
- **Idempotency is a port.** `IdempotencyStore.remember(key, value, ttl)` stores a value only
  if the key is new and returns the existing value otherwise, in one atomic step (Redis
  `SET NX PX GET`; a lock-free dict in memory). `POST /v1/runs` needs an `Idempotency-Key`.
  The run id is chosen before planning and stored with a digest of the body, so a repeat gets
  the same run (`200`, `Idempotent-Replayed: true`), a different body under the same key gets
  `422`, and a repeat while the first is still planning gets `409` with `Retry-After`. If
  planning fails the key is freed, so a retry can succeed. Keys live 24 hours.
- **Webhook dedupe.** Each firing alert's key is its Alertmanager fingerprint plus `startsAt`,
  so a re-sent group does not start a second run, while the same alert firing again later
  does. Resolved alerts and alerts without `alertname` and `service` labels are skipped and
  reported as ignored.
- **Webhook auth fails closed.** With no `INCIDENTPILOT_WEBHOOK_SECRET` the route answers
  `503`. A request is accepted with `Authorization: Bearer <secret>` (what Alertmanager can
  send) or an `X-IncidentPilot-Signature: sha256=<HMAC of the body>` header (for senders that
  can sign). When a signature header is present it alone decides. All comparisons are
  constant time.
- **Errors are RFC 9457 problem details** (`application/problem+json`, `type`
  `urn:incidentpilot:problem:<slug>`), including validation errors and unexpected `500`s,
  which are logged but never echo the exception.
- **Two modes, one code path.** `bootstrap.api_runtime` builds a `RunService` from settings.
  With no `INCIDENTPILOT_DATABASE_URL` it uses in-memory adapters and runs a worker inside the
  API process (`make api`). With one it uses Postgres, the Redis queue and Redis idempotency,
  and workers run separately (`make worker`).

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| No idempotency, let clients avoid retries | Simplest | Every retry plans and pays for a new run | Alertmanager retries by design |
| Dedupe by alert labels only | No key needed | The same alert firing next week would be skipped | `startsAt` separates firings |
| HMAC signature only | Body integrity | Alertmanager cannot sign | Bearer covers it; HMAC kept for others |
| Open webhook when no secret is set | Easier demo | A forgotten secret exposes LLM spend | Fail closed; the e2e script sets one |
| Always require Postgres and Redis | One mode | Breaks local-first and the quick start | In-memory mode costs one branch in bootstrap |

## Consequences
- A client that retries with the same key never starts two runs; one that changes the body
  must use a new key.
- Operators must set the same secret in IncidentPilot and as Alertmanager's
  `ALERT_WEBHOOK_TOKEN`; until then alerts get `503` and nothing is spent.
- In local mode runs live only as long as the API process.
- The webhook starts runs but does not yet open an `Incident`; that link comes with the report
  story.
