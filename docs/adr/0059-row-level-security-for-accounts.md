# ADR-0059: Row level security for accounts

- **Status:** proposed
- **Date:** 2026-12-27
- **Story:** app checklist (row level security)

## Context
Email addresses, sessions and histories of different people share three tables (ADR-0038). What kept
them apart was a `where` in every query. One forgotten `where` would show or delete someone else's
rows, and no test of ours would have to notice.

Turning policies on is not enough. The deploy's database user is a superuser, and Postgres never
applies row level security to a superuser or to a table's owner.

## Decision
Migration 0008 makes a role, `incidentpilot_person`, that cannot log in, and policies for it on
`accounts`, `sessions`, `account_runs` and `runs`. `PostgresAccountStore` starts every transaction by
switching to that role and naming who is asking: an account, a session's hash or, for a password
reset, an email address. Both last until the transaction ends, so nothing is left on a pooled
connection. With nobody named, the role sees no rows at all.

The role may read and change the three account tables, and find and delete runs that are in the
person's own history. It can reach no other table.

Everything else keeps the database user's rights. Runs belong to nobody: the worker writes them for
any alert, and anyone with a link may read one (ADR-0035). Migrations and backups need all rows.

The same migration run by an ordinary user works if that user may create roles, as on managed
databases.

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| A second login with its own password | the API could not switch back | one more secret on every deploy; a release that needs it cannot be rolled back | guards against stolen SQL access, which is not the risk here |
| `force row level security` | no role needed | does nothing for a superuser, and would break backups for an owner | the role covers both |
| Policies on every table | uniform | most tables have no person to check against | a policy that says "all" protects nothing |

## Consequences
- One more short statement at the start of each account transaction.
- This stops our own mistakes, not someone who can run SQL of their choice as the database user.
- A new per-person table needs a policy, a grant and a line in `tests/integration/test_row_level_security.py`.
- The previous release still works on the new schema: its superuser is not affected.
- Roles are not part of a backup, so `scripts/backup.sh` makes the role before it restores one.
- The connection pools got a smaller ceiling, since three API processes and three workers could
  together have asked for more than Postgres's 100.
