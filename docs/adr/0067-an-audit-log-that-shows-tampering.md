# ADR-0067: An audit log that shows tampering

- **Status:** proposed
- **Date:** 2026-12-29
- **Story:** app checklist (tamper-proof audit log)

## Context
The audit log (ADR-0048) records who started runs, decided fixes and changed flags. The app only ever adds
rows, but nothing stopped anyone else with access to the database from changing or deleting one, and nobody
would have noticed.

## Decision
Two things, both in Postgres, which the deploy already has:

- A trigger refuses every update, delete and truncate of `audit_events`.
- Each new event gets the next number and a seal: the SHA-256 of the event, its number and the seal before
  it. `python -m incidentpilot audit` reads the log from the start and names the first event that does not
  fit. Writers take turns with an advisory lock, so there is one line of events also with several API
  processes.

The seal also goes into the API's log lines, which leave the database.

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| Storage that nobody can delete from, such as S3 Object Lock | even an administrator cannot change it | a new service with a monthly bill | costs money |
| Seals made with a private key | someone with only the database cannot make new ones | a changed key breaks the check, and the key is on the same server | the copy in the log lines does the same job |
| Only the trigger | one line | whoever owns the table can switch it off, unseen | shows nothing |

## Consequences
- Someone with full rights on the server can still rewrite the whole log and its seals. Comparing with an
  older seal, from the log lines, a backup or `make deploy-audit`, shows that. The same goes for events
  taken off the end.
- Events from before this have no seal. The trigger protects them, the check leaves them out.
- The log cannot be shortened without dropping the trigger. It grows by a few hundred bytes for each run.
