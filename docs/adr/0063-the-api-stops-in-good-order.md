# ADR-0063: The API stops in good order

- **Status:** proposed
- **Date:** 2026-12-28
- **Story:** app checklist (graceful shutdown)

## Context
Every merge to `main` restarts the API. On SIGTERM uvicorn waits for open connections, and a live event
stream lasts as long as its run, which can be minutes. Docker waits 10 s and then kills the process. The
app's own cleanup never ran, so a demo in progress left the shop broken and kept its lock until that
expired. Workers already stop in good order (ADR-0049).

## Decision
The server tells the app that it is stopping before it waits for connections. Live streams then end at
once, open requests get 10 s, and the cleanup runs. The container gets 40 s before Docker kills it, and a
test keeps that longer than what it has to cover.

A stream that ends this way sends no `end` event, so the browser reconnects by itself and gets only what
it missed (`Last-Event-ID`).

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| Only uvicorn's `timeout_graceful_shutdown` | one setting | every deploy with a page open waits the full time and logs two errors with a stack trace | kept as the limit for requests that hang |
| Only a longer grace period | one line | a stream can outlast any of them | does not fix it |
| Two API processes, replaced one by one | no gap at all | more memory than the server has | costs money |

## Consequences
- With one API process a deploy still has a few seconds in which nobody answers. The site says so and
  tries again.
- `python -m incidentpilot api` builds the app itself and serves it through `api/server.py`.
