# ADR-0070: A palette, a tour, drafts kept in the tab, and links to one observation

- **Status:** proposed
- **Date:** 2026-12-29
- **Story:** app checklist (Ctrl+K, onboarding tour, drafts, filters, deep links, tooltips, local formats)

## Context
A report has five sections and up to dozens of observations. Someone who opens one for the first time does
not know what is where, and someone who comes back has only the header's links to get around. An observation
could be linked to, but the page did not open it. Dates and prices were written the American way for everyone,
and a refresh of a form lost what was typed.

## Decision
**Palette.** Ctrl+K, or Command+K, or the button in the header opens a list of pages, recorded reports, account
steps and, for someone signed in, their latest investigations. Typing narrows it by every word. A pasted run id
opens that run. It is a native `<dialog>`, so focus, Escape and the page behind it are the browser's work.

**Tour.** A finished report offers a tour of five stops, once per browser. "Show me around" starts it again
at any time. Nothing opens by itself, and the page stays usable during it.

**Drafts.** The picked failure and the email address are kept in `sessionStorage`: they survive a refresh
and go with the tab. A password, a code and a visitor's Groq key are never stored in the browser.

**Links.** Each observation has "Link to this observation", and a page opened at such an address shows it open.
The evidence can be narrowed to one source, together with the search.

**Words and numbers.** Buttons with only a picture show their name on hover and on keyboard focus, from CSS.
Dates, numbers and prices follow the browser's language. Prices stay in US dollars, which is what Groq charges.
The server writes them in English and the page changes them once it runs, so both agree at first.

**A browser test.** `tests/site` runs the built site in Chromium in CI, because jsdom has no layout, no
`<dialog>` and no Content-Security-Policy.

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| A palette or tour library | less code to own | inline styles, which our Content-Security-Policy blocks | about 300 lines do both |
| Start the tour by itself | everyone sees it | it stands between a reader and an answer they are waiting for | offered in one line instead |
| Drafts in `localStorage` | survive closing the tab | an address stays behind on a shared computer | a refresh is what loses things |
| Prices in the visitor's own currency | familiar | needs exchange rates, and the bill is in dollars | only the format is local |

## Consequences
- A new page or section has to be added to `web/src/lib/commands.ts`, and a renamed section to the tour.
- The site's CI job takes longer, since it installs Chromium.
