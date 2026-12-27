# ADR-0057: A light theme, short messages, and errors at the field

- **Status:** proposed
- **Date:** 2026-12-27
- **Story:** app checklist (dark mode, toast messages, clear form errors)

## Context
The site had one theme, dark, with colours written into rules. A form said one thing at a time, in a
line above its button, so on a phone the message could be out of sight of the field it was about.
After signing out or deleting an account the page changed without a word.

## Decision
**Two themes.** Dark stays what everyone sees first; a button in the header switches to light. The
choice is a `theme` cookie, and the server puts it on `<html data-theme>`, so a page arrives in the
right colours. Every colour is now a variable in `globals.css`, set in both themes. Yellow cannot be
read on white, so words and thin lines take a darker shade (`--mark-ink`) in the light theme. A test
works out the contrast of every text colour on every background in both themes (WCAG AA).

**Short messages.** `toast()` in `web/src/lib/toast.ts` shows a message at the edge of the page for
6 seconds, or 12 when it has a button, and waits while someone points at it or has its button in
focus. The list belongs to the layout, so a message outlives the page that sent it. Good news is a
`status`, problems are an `alert`. A message that must stay until it is dealt with is not a toast.

**Errors at the field.** `Field` shows what is wrong under its input and ties the two together
(`aria-invalid`, `aria-describedby`). A form marks every wrong field at once and moves to the first.
Refusals by the server go to their field too, by the problem's kind or its `errors` list. Only what
is about no field, such as too many attempts, stays above the button.

**Pictures.** The browser may keep `/shots/*` for a day; the CDN had them already.

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| Follow the device's setting | no button needed | most visitors would lose the look the site was designed in | light is a choice, not a surprise |
| Theme in `localStorage` | no cookie | the page arrives dark, then flashes; needs an inline script | the pages are made per request anyway |
| A toast library | less code to own | inline styles, which our Content-Security-Policy blocks | about 100 lines do it |
| The browser's own form bubbles | free | one at a time, gone after a moment, in the browser's language | the site's words are clearer |

## Consequences
- A new colour has to be added to both themes.
- The product pictures on the front page are still dark in the light theme.
- The API's own run page (`/ui`, behind the SSH tunnel) stays dark.
