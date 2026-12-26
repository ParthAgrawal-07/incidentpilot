# ADR-0054: Long lists come in pages, runs load in batches, answers are compressed

- **Status:** proposed
- **Date:** 2026-12-26
- **Story:** engineering checklist (pagination, N+1 queries, Brotli)

## Context
The run history showed the newest 30 runs and nothing older, and sent one query for the list plus
four for every run on it: 121 for a full page. `GET /v1/audit` stopped at 500 events with no way
to the ones before. Reports carry their evidence as JSON and were sent uncompressed.

## Decision
**Pages.** `GET /v1/account/runs` and `GET /v1/audit` take `before` and `limit`. When there is
more, a `Link: <...>; rel="next"` header (RFC 8288) has the next page's address, with the other
filters kept. The body is the same list as before, so an older website still works. `before` marks
the time and id of the last entry, not a page number: new entries at the top do not shift it, and
Postgres finds the place through the index. The history page has a "Show older" button.

**Batches.** `StateStore.load_runs(ids)` loads up to 50 runs with four queries. The history uses
it, and so does the indexing of past incidents. A full history page now sends 5 queries.

**Compression.** The API answers with Brotli, or gzip for callers without it, when a JSON, Markdown
or text answer is over 1 kB. The three recorded example runs (30 to 52 kB)
shrink to about a tenth of their size. Only whole answers are compressed, never the live event stream, which must
reach the page piece by piece. Vercel already compresses the website's own pages.

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| Page numbers (`offset`) | jump to any page | entries repeat or go missing while new ones arrive; slow far back | nobody jumps to page 7 |
| `{items, next}` in the body | one place to look | breaks every caller of today's list | the header adds the same without that |
| One SQL join per run list | one query | evidence times findings rows, sent again and again | four queries stay small |
| Cache finished reports in Redis | no queries at all | deleting an account must also delete them there | five queries are fast enough |
| `encode` in Caddy | no code | stock Caddy has no Brotli | the API knows which answers stream |

## Consequences
- `brotli` is a new dependency.
- A run read through `load_runs` is written in full if it is saved next, which no caller does.
- Compressing costs a few milliseconds of CPU; answers over 256 kB are compressed in a thread.
