# ADR-0023: One OpenTelemetry trace per run, keyed by the run id

- **Status:** accepted
- **Date:** 2026-12-17
- **Story:** IP-21

## Context
A run crosses processes and time. The API plans it, a worker runs its steps (and another worker
may resume it after a crash, ADR-0010), and a person may approve its fix hours later through
the API again. To debug a bad diagnosis we need to see, in one place, which step ran which
agent, which tool calls it made, and every LLM call with its model, prompt version, tokens and
cost. OpenTelemetry is the standard for this, and Jaeger is a free, small, multi-arch viewer.

The usual way to join spans across processes is to pass a trace context along with each
message. Our steps go through a Redis queue and Postgres checkpoints, and approvals arrive as
plain HTTP calls with no trace header, so every hop would need plumbing.

## Decision
- **The trace id is the run id.** A run's UUID is 128 bits, the same size as a trace id, so
  `trace_id = run.id.int` and the hex form is `run.id.hex`. Any process that knows the run id
  can add spans to its trace without receiving anything. The API returns `trace_id` on every
  run and on the report, and the markdown report names it, so you can open
  `http://localhost:16686/trace/<trace_id>` straight away.
- **Top-level spans are roots inside the run's trace.** `run_span(run_id, name)` in
  `orchestrator/tracing.py` starts a span with no parent and sets the run id for an id
  generator (`adapters/tracing.py`, `RunIdGenerator`), which gives that root span the run's
  trace id. The roots are `plan` (API), `step <id>` (worker, one per attempt) and `decision`
  (API, approve or reject). Spans inside them nest normally:
  `step` > `agent <kind>` > `tool <name>` and `llm <task>`.
- **What the spans carry.** LLM spans use the OpenTelemetry GenAI names where they exist
  (`gen_ai.request.model`, `gen_ai.response.model`, `gen_ai.usage.input_tokens`,
  `gen_ai.usage.output_tokens`) and add `incidentpilot.prompt` (for example `logs/v2`),
  `incidentpilot.llm.cost_usd`, `incidentpilot.llm.attempts` and whether a fallback model
  answered. A failed call still records what it spent. Tool spans carry the source, item count
  and whether the result was cut. Step spans carry the action, attempt and number of findings.
- **Ports stay clean.** Spans are added by wrappers around the ports (`TracedLLMClient`,
  `TracedTools`) and by the scheduler, planner service and agents through the OpenTelemetry
  API only. The SDK and the OTLP exporter live in an adapter and are set up in `bootstrap`.
- **Off by default.** With no `INCIDENTPILOT_OTEL_ENDPOINT` the API's no-op tracer is used and
  nothing is sent. `docker compose up` starts Jaeger (`jaegertracing/jaeger`, OTLP over HTTP on
  4318, UI on 16686, traces in memory); the one-VM deploy points the app at it and keeps both
  ports on 127.0.0.1.

## Consequences
- One trace shows a run from plan to decision, across the API and any number of workers, with
  no context passing. The API request that created a run is not the parent of its `plan` span;
  the run, not the request, is the unit we debug.
- A run's trace can stay open for hours (until the decision). Jaeger shows the spans that have
  arrived, so this is not a problem in practice.
- Trace ids are not random for runs. They are as unguessable as the run ids, which are already
  public in the API, so nothing new is exposed.
- Jaeger keeps traces in memory, capped by the container's 256 MB limit; a restart loses them.
  For a longer history, point the endpoint at any OTLP backend instead (Grafana Tempo,
  AWS X-Ray through the ADOT collector, Honeycomb).
- Tests record spans in memory (`InMemorySpanExporter`) and need no collector; the deploy smoke
  test sends a run span and finds it in Jaeger by the run's trace id.
