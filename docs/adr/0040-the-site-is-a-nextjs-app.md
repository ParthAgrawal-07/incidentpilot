# ADR-0040: The public site is a Next.js app

- **Status:** proposed
- **Date:** 2026-12-19
- **Story:** none (launch)

## Context
The public site grew from one static page into a launch page, a live demo, sign-in, a history and the
run page, written as plain HTML and scripts. The header was copied into every file, each script
kept its own state and updated the page by hand, and the history could only appear after a second
request from the browser. Nothing checked types.

## Decision
`web/` is a Next.js app (App Router, strict TypeScript) that Vercel builds with `web` as its root.

- **Server components read.** Who is signed in, the history and the recorded reports are read on
  the server, with the visitor's session cookie, so pages arrive complete and signed-out visitors
  are redirected before anything is sent. Functions run in Sydney, next to the API.
- **Client components act.** The demo, the live run and the forms call this site's own `/v1/...`
  addresses, which `next.config.ts` forwards to the API. Events of a live run still stream.
- **Logic stays out of components**, in `src/lib`, where it is tested without a browser.
- **The security policy stays strict.** Next.js starts pages with inline scripts. `src/proxy.ts` gives
  each page a nonce for them, so no other inline script runs. Every page is therefore rendered per
  request.

The API keeps its plain run page at `/ui`: people who host IncidentPilot themselves need no Node.

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| Keep plain HTML and scripts | no build, static | the problems above, and more with each page | the site is an app now |
| `'unsafe-inline'` scripts, static pages | served from the CDN | one injection could read passwords and API keys | the site asks for both |
| Serve the run page only from the Next.js app | one run page | self-hosting would need Node and a second service | the API's page is the one on-call people use |

## Consequences
- There are two run pages. They read the same API and share their look, not their code.
- Pages are rendered per request, so a visit uses a Vercel function and is slower than a static file.
- `npm` packages need updates; CI runs `npm audit` on those that ship.
- If the API is down the launch page still opens, with the recorded runs.
- `tools/site_shots.py` retakes the screenshots from the site itself.
