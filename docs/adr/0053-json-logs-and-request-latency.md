# ADR-0053: JSON logs, and p95 latency of our own API

- **Status:** proposed
- **Date:** 2026-12-25
- **Story:** engineering checklist (structured logging, tracing, p95 latency)

## Context
IncidentPilot watches the demo services' metrics, logs and traces, but not its own API. Its logs
were plain text on stdout, `INCIDENTPILOT_LOG_LEVEL` was read and never used, and nothing measured
how long a request took. Runs have traces (ADR-0023). FastAPI traces requests by itself, but it
did so for every health check too, with extra spans for each dependency.

## Decision
**Logs.** In production every line is one JSON object with time, level, logger, service and
message, plus the `run_id` while a run is worked and `trace_id` and `span_id` inside a span.
Elsewhere lines stay plain text; `INCIDENTPILOT_LOG_JSON` overrides either. The log level setting
now works. On the VM, Alloy ships the API's and worker's lines to Loki as `job="incidentpilot"`.

**Requests.** One middleware records each request twice: a duration in a Prometheus histogram by
method, route template and status, and one log line. FastAPI's own span is kept, one per request,
and the log line has its trace id. Health checks and scrapes are left out of all three. The live
event stream lasts as long as a run, so it has a span and a line but no duration. Log lines have
no client address, header or query string, so uvicorn's own access log, which has addresses, is
off. Spans have the query string, never the address; Jaeger is not public.

**p95.** Prometheus on the VM scrapes every API process and records the p95 per route over 5
minutes. `ApiSlow` fires when a route stays above 1 s for 5 minutes. The "IncidentPilot / API"
Grafana dashboard shows p50, p95 and p99, p95 by route, errors and the logs.

`ApiSlow` has no `service` label. The webhook ignores alerts without one, so a slow API never
makes IncidentPilot investigate itself and spend model quota while it is struggling.

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| structlog | nicer API for fields | every module's logging changes | the standard library's `extra` and one formatter do it |
| FastAPI's own metrics and logs | no code | need an OpenTelemetry metrics and log collector | Prometheus and Loki already run |
| OpenTelemetry metrics | one SDK for all signals | needs a collector for metrics | Prometheus already runs and scrapes |
| A summary (quantiles in the process) | exact p95 per process | cannot be added up across processes | the histogram can |

## Consequences
- `prometheus-client` is now a dependency of the app, not only of the demo services.
- The p95 is an estimate within a histogram bucket.
- On a laptop the API runs outside Compose, so Prometheus does not scrape it; `GET /metrics`
  still shows the numbers.
