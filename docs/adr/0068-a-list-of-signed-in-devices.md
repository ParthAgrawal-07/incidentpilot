# ADR-0068: A list of signed-in devices

- **Status:** proposed
- **Date:** 2026-12-29
- **Story:** app checklist (show all logged-in devices)

## Context
A session lasts 14 days (ADR-0038). Someone who forgot to sign out on a shared computer, or who saw a
sign-in they did not make, could only reset the password to end the other sessions, and could not see
whether there were any.

## Decision
Each session gets an id, the time it was opened, the time it was last used and the name of the device. The
history page lists them under "Signed-in devices", marks the one in use, and signs out one or all others.
Signing out deletes the session's row, so the next request from there is refused.

The name is worked out from the browser's `User-Agent` when someone signs in: the browser and the system,
like "Chrome on Windows". The full text and the address are not kept, and neither is a place. "Last used" is
written at most once an hour for each session, so that reading a page does not write to the database.

Row level security (ADR-0059) covers the new queries as it is: a person's transaction sees only their
sessions.

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| Show the address and the city too | easier to spot a stranger | keeps where people were, needs a place database, and phones change address all day | too much to keep for what it adds |
| Name a session by its token's hash | no new column | puts the hash in the page and in logs | the id gives nothing away |
| An email at each new sign-in | noticed without looking | Cognito's free sender has 50 emails a day, for confirmation codes | an email service costs money |

## Consequences
- Sessions from before the change have no name and show as "Unknown device" until they end.
- A browser can say it is another one, so the name helps to recognise a device and proves nothing.
