# ADR-0075: The first investigation is free and needs no key

- **Status:** proposed
- **Date:** 2027-01-02
- **Story:** opening the site to customers

## Context
A stranger who wants to try the product on their own logs first had to get a key from another company
(ADR-0072). Most would leave. The server has a key of its own, which the live demos use, with a daily limit
of 200,000 tokens on the free tier. An investigation takes about 25,000.

## Decision
The first investigation of an account runs on the server's key. The form then asks for a log file, what
went wrong, which service and when. Everything else is optional and folded away.

- It is free while the account has never started one. Hidden ones count (`account_runs`).
- At most `INCIDENTPILOT_FREE_INCIDENTS_PER_DAY` a day for everyone together, 3 unless set, so the demos
  (5 a day) still fit in the free tier. When they are taken, the form says so and accepts an own key.
- One that did not start, for example because the queue was full, is given back.
- A file longer than the API takes is cut in the browser to the part around its first error, and the form
  says so.
- Signing up from the form comes back to the form.

It follows the flag `own_incidents`, which is off.

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| Without an account | one step less | nobody to show the private report to, easy to repeat | an email address is a small ask |
| One free a month for each account | people come back | the daily limit would be gone at once | later, with a paid Groq plan |
| No daily limit for everyone | nobody is turned away | many sign-ups could use up the key, also for the demos | the limit bounds it |

## Consequences
- Someone with several addresses gets several free ones. The daily limit bounds what that takes.
- A free one that started and then failed is used up. The person can go on with an own key.
- On a paid Groq plan each free one costs about one US cent or less.
