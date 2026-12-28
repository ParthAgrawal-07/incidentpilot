#!/usr/bin/env bash
# Invoked by deploy/ec2.yml under the VM checkout lock, after fetching origin/main.
set -euo pipefail
target=$1
[[ "$target" =~ ^[0-9a-f]{40}$ && "$2" =~ ^[01]$ && "$3" =~ ^[01]$ ]]
[[ $(git rev-parse FETCH_HEAD) == "$target" ]]
[[ -s .env ]] || { echo "Missing VM .env" >&2; exit 1; }
[[ $(git branch --show-current) == main ]] || { echo "Expected main" >&2; exit 1; }
changes=$(git status --porcelain)
[[ -z "$changes" ]] || { echo "Refusing to overwrite local changes" >&2; exit 1; }

# Make tests these flags for non-empty strings, so even "0" would enable the overlay.
overlays=()
if [[ "$2" == 1 ]]; then overlays+=(PUBLIC=1); fi
if [[ "$3" == 1 ]]; then overlays+=(FIXES=1); fi

previous=$(git rev-parse HEAD)
git merge-base --is-ancestor "$previous" "$target" || {
  echo "The VM checkout cannot fast-forward to $target" >&2
  exit 1
}
git merge --ff-only "$target"
[[ $(git rev-parse HEAD) == "$target" ]]

# Compose does not notice that a mounted config file has changed.
reload() {
  git diff --quiet "$previous" "$target" -- observability || make deploy-reload "${overlays[@]}"
}

deploy() {
  make deploy-up "${overlays[@]}" && reload && make deploy-smoke
}

# A release can change the database, and a rollback never changes it back (see below), so save it
# while the old release still runs. No backup, no deploy: nothing has been touched yet.
make deploy-backup "${overlays[@]}" || {
  echo "Backup failed; not deploying $target" >&2
  git reset --keep "$previous"
  exit 1
}

if deploy; then
  echo "Deployed $target"
  # The release is live and tested, so a failed cleanup must not fail the job.
  make deploy-clean || echo "Disk cleanup failed. Check free space with df -h /." >&2
  exit 0
fi

echo "Deployment failed at $target" >&2
if [[ "$previous" != "$target" && $(git rev-parse HEAD) == "$target" ]]; then
  # Restore application code only. Never drop volumes or reverse migrations.
  echo "Attempting to restore $previous" >&2
  if git reset --keep "$previous" && deploy; then
    echo "Restored $previous. Inspect migrations before retrying." >&2
  else
    echo "Rollback failed. Inspect the checkout and running stack immediately." >&2
  fi
fi
exit 1
