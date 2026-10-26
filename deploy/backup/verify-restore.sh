#!/usr/bin/env bash
# Restore the latest backup into a scratch database and check every table's row count
# against the manifest taken with the dump. Never touches the live database.
source /usr/local/bin/common.sh

scratch=restore_check
dir="$WORK/verify"
rm -rf "$dir" && mkdir -p "$dir"
trap 'rm -rf "$dir"; psql -X -q -d postgres -c "DROP DATABASE IF EXISTS $scratch WITH (FORCE)" >/dev/null 2>&1 || true' EXIT

fetch_snapshot latest "$dir"
psql -X -q -d postgres -v ON_ERROR_STOP=1 \
  -c "DROP DATABASE IF EXISTS $scratch WITH (FORCE)" -c "CREATE DATABASE $scratch"
pg_restore --exit-on-error --no-owner --no-privileges -d "$scratch" "$dir/customer_intel.dump"

expected=$(cat "$dir/manifest.json")
actual=$(psql -X -q -t -A -v ON_ERROR_STOP=1 -d "$scratch" -c "$MANIFEST_SQL")
if [[ "$expected" != "$actual" ]]; then
  log "RESTORE CHECK FAILED: row counts differ"
  log "expected $expected"
  log "actual   $actual"
  exit 1
fi
tables=$(tr ',' '\n' <<<"$actual" | wc -l)
log "restore check passed: $tables tables match the manifest"
