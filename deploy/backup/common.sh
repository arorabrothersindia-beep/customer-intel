#!/usr/bin/env bash
# Shared settings for the backup scripts.
# shellcheck disable=SC2034  # variables here are used by the scripts that source this
set -euo pipefail

: "${RESTIC_REPOSITORY:?RESTIC_REPOSITORY is not set}"
: "${RESTIC_PASSWORD:?RESTIC_PASSWORD is not set}"
: "${POSTGRES_USER:?}" "${POSTGRES_PASSWORD:?}" "${POSTGRES_DB:?}"
export PGHOST="${PGHOST:-db}" PGUSER="$POSTGRES_USER" PGPASSWORD="$POSTGRES_PASSWORD"
export RESTIC_REPOSITORY RESTIC_PASSWORD
WORK=/work
DUMP_DIR=$WORK/dump  # backed up from here; files sit at the snapshot root
TAG=customer-intel-db

log() { echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) backup: $*"; }
trap 'log "failed at line $LINENO of $(basename "$0")"' ERR

fetch_snapshot() {  # $1 = snapshot id or "latest", $2 = target directory
  restic dump --tag "$TAG" "$1" /customer_intel.dump > "$2/customer_intel.dump"
  restic dump --tag "$TAG" "$1" /manifest.json > "$2/manifest.json"
}

# Row count of every table in one line of JSON, ordered, so two databases compare as text.
MANIFEST_SQL="SELECT json_object_agg(table_name, n ORDER BY table_name) FROM (
  SELECT table_name,
         (xpath('/row/c/text()', query_to_xml(format('select count(*) as c from public.%I',
                table_name), false, true, '')))[1]::text::bigint AS n
  FROM information_schema.tables
  WHERE table_schema = 'public' AND table_type = 'BASE TABLE') t"

ping_monitor() {  # $1 = "" on success, "/fail" on failure (healthchecks.io style)
  if [[ -n "${BACKUP_PING_URL:-}" ]]; then
    curl -fsS -m 10 --retry 3 "${BACKUP_PING_URL}$1" >/dev/null || log "monitor ping failed"
  fi
}
