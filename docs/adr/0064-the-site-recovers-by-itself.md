# ADR-0064: The site recovers part by part, and backs off

- **Status:** proposed
- **Date:** 2026-12-28
- **Story:** app checklist (error states with retry, error boundaries, backoff, scroll position)

## Context
"Try again" on the error page cleared the error but did not ask the server again, so a history page that
failed once kept failing. One broken part of a report replaced the whole page, and an error in the layout
showed the framework's bare page. While the server was down every open page asked it again at a fixed pace.
Coming back from a report, the history was short again and the place in it was lost.

## Decision
- The error page retries with the framework's `retry`, which loads the page again. A second one
  (`global-error.tsx`) covers the layout.
- `Part` wraps each section of a report. A section that breaks says so and can be tried again; the rest
  stays.
- Repeated requests wait twice as long after each failure, up to a minute for a run and two for the demo.
  Half of the wait is random, so that open pages do not all return at once.
- What "Show older" added stays in the tab's memory for the same person, and is dropped on signing out.

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| Keep the older pages in `sessionStorage` | survives a reload | leaves what someone investigated on the device | the site stores nothing about a person there |
| The number of rows in the address | works after a reload | the server sends everything again, up to 100 rows | more requests for a small gain |
| Virtual scrolling for the history | fewer elements for thousands of rows | breaks the browser's search and screen readers, new package | the list grows 30 at a time; the event log lets the browser skip rows out of sight instead |

## Consequences
- After a long outage a page can take up to two minutes to notice that the demo is back. Both the demo and
  the run page have a button that asks at once.
