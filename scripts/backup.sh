#!/usr/bin/env bash
# Backs up the one-VM deploy's Postgres and restores it (ADR-0055, docs/deploy.md). Runs in the
# `backup` container of compose.deploy.yaml, which has the server's own pg_dump and pg_restore.
#
#   loop            back up whenever the newest backup is BACKUP_EVERY_H old; the container's command
#   once            back up now, prove that it restores, then delete the oldest ones
#   list            the backups, newest first
#   healthy         succeed while the newest backup is recent; the container's health check
#   restore FILE    put FILE in place of the database; the database it replaces is kept
#
# A backup is a pg_dump archive. It only gets its final name after it was restored into a scratch
# database and that database held the same schema version and the same number of runs.
set -euo pipefail
umask 077 # backups hold people's email addresses

DIR=${BACKUP_DIR:-/backups}
EVERY_H=${BACKUP_EVERY_H:-24}
KEEP=${BACKUP_KEEP:-14}
DB=${PGDATABASE:-incidentpilot}
SCRATCH=${DB}_backup_check
part="" # the unfinished backup; not local, because the exit trap still needs it

log() { echo "backup: $*"; }
fail() { echo "backup: $*" >&2; exit 1; }
export PGOPTIONS="-c client_min_messages=warning"
admin() { psql --no-psqlrc --quiet --tuples-only --no-align -v ON_ERROR_STOP=1 -d postgres -c "$1"; }
ask() { psql --no-psqlrc --quiet --tuples-only --no-align -v ON_ERROR_STOP=1 -d "$1" -c "$2"; }
newest_first() { find "$DIR" -maxdepth 1 -name "$DB-*.dump" -printf '%f\n' | sort -r; }
version_of() { ask "$1" 'select version_num from alembic_version'; }

restore_into() { # database, file: a new database holding the backup
  admin "drop database if exists \"$1\" with (force)"
  admin "create database \"$1\""
  # The backup's row level security names this role, and a new server does not have it (ADR-0059).
  admin "do \$\$ begin create role incidentpilot_person nologin; exception when duplicate_object then null; end \$\$"
  pg_restore --no-owner --exit-on-error -d "$1" "$2"
}

once() {
  mkdir -p "$DIR"
  if [ -z "$(ask "$DB" "select to_regclass('alembic_version')")" ]; then
    log "the database is still empty; nothing to back up"
    return
  fi
  # One at a time: a deploy may ask for a backup while the loop is making one.
  exec 9>"$DIR/.lock"
  flock -w 600 9 || fail "another backup is still running"
  local name version runs
  name="$DB-$(date -u +%Y%m%dT%H%M%SZ).dump"
  part="$DIR/.$name.part"
  trap 'rm -f "$part"; admin "drop database if exists \"$SCRATCH\" with (force)" || true' EXIT
  rm -f "$DIR"/.*.part
  runs=$(ask "$DB" 'select count(*) from runs')
  version=$(version_of "$DB")
  # Sessions stay out: after a restore people sign in again, and a leaked file opens no account.
  pg_dump --format=custom --exclude-table-data=sessions --file "$part" "$DB"

  restore_into "$SCRATCH" "$part"
  [ "$(version_of "$SCRATCH")" = "$version" ] || fail "the restored copy has another schema version"
  # Runs may have been added or deleted between the count and the dump, but not all of them.
  local restored
  restored=$(ask "$SCRATCH" 'select count(*) from runs')
  [ "$runs" -eq 0 ] || [ "$restored" -gt 0 ] || fail "the restored copy has none of the $runs runs"

  mv "$part" "$DIR/$name"
  log "saved $name ($(du -h "$DIR/$name" | cut -f1), schema $version, $restored runs), restore tested"
  newest_first | tail -n "+$((KEEP + 1))" | while read -r old; do
    rm -f "${DIR:?}/$old"
    log "deleted $old, keeping the newest $KEEP"
  done
}

due() { # hours: true when no backup is younger than that
  [ -z "$(find "$DIR" -maxdepth 1 -name "$DB-*.dump" -mmin "-$(($1 * 60))" -print -quit 2>/dev/null)" ]
}

loop() {
  trap 'exit 0' TERM INT
  while true; do
    if due "$EVERY_H"; then
      "$0" once || log "this backup failed; trying again in 10 minutes" >&2
    fi
    sleep 600 &
    wait $!
  done
}

restore() {
  local file="$DIR/$(basename "$1")" new="${DB}_restored" kept
  kept="${DB}_before_$(date -u +%Y%m%dt%H%M%S)"
  [ -f "$file" ] || fail "no backup named $(basename "$1"); see: list"
  restore_into "$new" "$file"
  version_of "$new" >/dev/null
  admin "select pg_terminate_backend(pid) from pg_stat_activity where datname = '$DB'" >/dev/null
  # Two renames in one transaction: there is always a database under the usual name.
  admin "begin; alter database \"$DB\" rename to \"$kept\"; alter database \"$new\" rename to \"$DB\"; commit"
  log "restored $(basename "$file") ($(ask "$DB" 'select count(*) from runs') runs)"
  log "the database it replaced is kept as $kept; drop it once everything looks right"
}

case "${1:-}" in
  once) once ;;
  loop) loop ;;
  list) newest_first ;;
  healthy) ! due "$((EVERY_H + 2))" ;;
  restore) restore "${2:?which backup? see: list}" ;;
  *) fail "say loop, once, list, healthy or restore FILE" ;;
esac
