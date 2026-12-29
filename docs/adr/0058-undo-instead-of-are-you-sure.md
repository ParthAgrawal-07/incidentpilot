# ADR-0058: Undo instead of "are you sure?"

- **Status:** proposed
- **Date:** 2026-12-27
- **Story:** app checklist (undo button)

## Context
The history kept every demo a person started, and the only way to get rid of one was to delete the
whole account. Removing things needs a way back from a slip of the finger.

## Decision
Every line of the history has **Remove**. It acts at once, and a message with **Undo** stays for 12
seconds, longer while someone points at it.

`POST /v1/account/runs/remove` sets `account_runs.hidden_at` and `POST /v1/account/runs/restore` clears
it. Nothing is deleted, so Undo cannot fail because something is already gone, and it still works
after the page was closed. Both answer 404 for a run that is not in the caller's own history. Deleting
the account still deletes hidden runs and their reports.

The page shows the change before the server answers and takes it back if the server refused.

Other actions stay as they were: deleting an account asks for the password because nothing can bring
it back, and approving or rejecting a fix is a decision on the record, not a setting.

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| "Are you sure?" first | no undo needed | in the way every time; people press yes without reading | a slip is cheaper to undo |
| Wait 12 seconds, then delete | no new column | lost when the page closes; an API that lies for 12 seconds | a column is simpler |
| Delete the report as well | nothing left behind | Undo would have to rebuild it; shared links break | deleting the account does that |

## Consequences
- A removed run still takes its space until the account is deleted.
- The report of a removed run can be opened by anyone who has its link, as before (ADR-0035).
- Added 2026-12-29: several runs can be removed in one request, up to 40, and one Undo puts them all back.
  A request that names runs of someone else as well changes only the person's own.
