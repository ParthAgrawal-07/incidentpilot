# ADR-0024: Live run events over SSE from a shared event log, and a small run page

- **Status:** accepted
- **Date:** 2026-12-18
- **Story:** IP-22

## Context
An on-call engineer wants to watch an investigation as it happens: which steps are running,
what each tool call found, what the critic threw out, and then decide on the fix. Until now the
scheduler's events (step started and finished, retries, tool calls, dropped and rejected
claims, the approval request) only went to the log, and the API could show a run's state only
when asked. The worker that produces the events and the API that serves the person are
different processes, often on different containers.

The story allows either Streamlit or a small HTML page for the UI.

## Decision
- **A `RunEventLog` port** (`domain/ports/event_log.py`) keeps each run's events in order with
  an opaque id per event: `publish(event)` and `read(run_id, after, wait_s)`. `read` returns
  the events after `after` at once, or waits up to `wait_s` for the next one. It is also an
  `EventSink`, so the scheduler writes to it through the existing `FanOutEventSink` next to
  the logging sink, with no change to the orchestrator.
- **Two adapters.** `RedisRunEventLog` keeps one Redis stream per run
  (`incidentpilot:events:<run id>`), appended with `XADD MAXLEN <max>` and read with
  `XREAD BLOCK`. The trim is exact, because an approximate one only drops whole stream nodes
  of 100 entries and would never trim a short run. A stream expires a week after its last
  event. Any API process can follow any run, and a restart loses nothing. `InMemoryRunEventLog` does the same in one process for
  local mode and tests; its ids are positions, so they survive trimming.
- **Server-sent events, not WebSockets.** `GET /v1/runs/{id}/events` is one-way, which is all
  we need, works through proxies and the SSH tunnel as plain HTTP, and the browser's
  `EventSource` reconnects by itself and sends `Last-Event-ID`, which maps straight to `after`.
  The stream replays the run's events, then follows it live; each event's name is its `kind`
  and its data is the event as JSON. It sends a comment line every 15 seconds of quiet so
  proxies keep the connection, and ends with an `end` event once the run has ended. A run
  waiting for a decision on its fix has not ended, so the stream stays open until the
  decision. The API publishes that decision as a `fix_decided` event, since it is the API, not
  a worker, that makes it.
- **A small static page, not Streamlit.** `/ui?run=<id>` is one HTML file, one script and one
  stylesheet served by the API itself. It draws the plan as a DAG (one column per level), each
  step's status, the findings and the report as they arrive (it reloads the run and report
  after each event), the timeline of events, and approve and reject buttons that call the
  existing routes with the approval token the person types in. Streamlit would be a second
  Python server, a large dependency and another port to tunnel, for one page.
- **The page is locked down.** It is served with a Content-Security-Policy that allows only the
  API's own script, styles and requests, no inline code, no frames and no other origin. The
  script writes every value with `textContent`, never as HTML, because findings quote log
  lines and code an attacker may control (ADR-0018). The token stays in the page and is
  cleared after each decision; it is never stored.

## Consequences
- Watching a run costs one open HTTP connection and one blocked Redis connection per viewer.
  That is fine for a handful of engineers; a busy deploy would put a fan-out in front.
- Events are kept for a week and at most 2000 per run (`INCIDENTPILOT_EVENT_LOG_TTL_S`,
  `INCIDENTPILOT_EVENT_LOG_MAX_EVENTS`). The run itself stays in Postgres; only the live
  timeline of an older run is gone.
- A failure to write an event never fails a step or a decision: the event is logged and lost.
- The page needs no build step and no Node at run time, and it is covered by API tests (routes,
  headers, no inline code); its drawing is checked by hand, not by a browser test.
