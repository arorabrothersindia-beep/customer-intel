#!/usr/bin/env bash
# Disaster recovery: replace the live database with a backup.
#   restore.sh --list                       show snapshots
#   restore.sh latest --replace-live-database
#   restore.sh <snapshot-id> --replace-live-database
# Stop app and worker first (docker compose stop app worker); start them afterwards.
source /usr/local/bin/common.sh

if [[ "${1:-}" == "--list" ]]; then
  restic snapshots --tag "$TAG"
  exit 0
fi
snapshot="${1:?usage: restore.sh <snapshot-id|latest> --replace-live-database}"
if [[ "${2:-}" != "--replace-live-database" ]]; then
  echo "Refusing: this replaces $POSTGRES_DB. Add --replace-live-database to confirm." >&2
  exit 2
fi

dir="$WORK/restore"
rm -rf "$dir" && mkdir -p "$dir"
trap 'rm -rf "$dir"' EXIT
fetch_snapshot "$snapshot" "$dir"
pg_restore --list "$dir/customer_intel.dump" >/dev/null

log "replacing database $POSTGRES_DB with snapshot $snapshot"
psql -X -q -d postgres -v ON_ERROR_STOP=1 \
  -c "DROP DATABASE IF EXISTS $POSTGRES_DB WITH (FORCE)" -c "CREATE DATABASE $POSTGRES_DB"
pg_restore --exit-on-error --no-owner --no-privileges -d "$POSTGRES_DB" "$dir/customer_intel.dump"

expected=$(cat "$dir/manifest.json")
actual=$(psql -X -q -t -A -v ON_ERROR_STOP=1 -d "$POSTGRES_DB" -c "$MANIFEST_SQL")
[[ "$expected" == "$actual" ]] || { log "row counts differ after restore"; exit 1; }
log "restore complete and verified; start app and worker again"
