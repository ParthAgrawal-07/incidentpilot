# ADR-0055: Postgres is backed up every day, and each backup is restored before it counts

- **Status:** proposed
- **Date:** 2026-12-26
- **Story:** engineering checklist (automated backups)

## Context
Postgres holds the accounts, the runs, their evidence and the audit log on one VM. The only backup
was a `pg_dump` command in the deploy guide that someone had to remember, and no restore had ever
been tried. The automatic deploy runs database migrations and, when a release fails, rolls back the
code but never the database.

## Decision
**Every day.** A `backup` container, the same image as Postgres so its tools match the server, runs
`scripts/backup.sh`: a `pg_dump` archive when the newest one is a day old, the newest 14 kept.

**Only what restores is a backup.** Each archive is restored into a scratch database on the same
server. It gets its final name after that database shows the same schema version and holds runs if
the live one does. The container is healthy while such a file is younger than 26 hours, so
`make deploy-up` and the smoke test fail without one.

**Before each automatic deploy.** `deploy_ec2.sh` backs up while the old release still runs, and
stops if it can't.

**Restoring is one command and can be undone.** `make deploy-restore FILE=...` fills a new database
and swaps the names in one transaction. The replaced database stays until someone drops it. CI does
this on every pull request.

**Where.** A folder beside the checkout: `docker compose down -v` does not delete it, and the API and
the worker, which can read the checkout, never see it. The files are readable by root only. Sign-in
sessions are left out, so a leaked backup opens no account.

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| Cron on the VM | no container | one more thing to set up by hand, unseen when it stops | Compose already restarts and watches things |
| EBS snapshots | whole machine, off the VM | cost money, need AWS set up, say nothing about restoring | still worth adding; the owner's decision |
| WAL archiving (pgBackRest) | lose minutes, not a day | needs storage elsewhere and care | too much for a demo's data |
| Amazon RDS | backups included | about as much per month as the VM | cost |

## Consequences
- A backup on the same disk undoes a bad release or a mistake, but not the loss of the VM. A copy
  elsewhere (S3, EBS snapshots) costs money and needs the owner's account.
- Up to a day of runs can be lost.
- The scratch restore needs free disk of about the size of the database, once a day.
- Backups hold a deleted account's data for about two weeks; the delete form says so.
