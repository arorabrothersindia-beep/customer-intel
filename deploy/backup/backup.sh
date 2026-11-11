#!/usr/bin/env bash
# Dump the database and store it, with a row-count manifest, in the restic repository.
# The dump and the manifest come from one exported snapshot, so they always agree.
source /usr/local/bin/common.sh

restic cat config >/dev/null 2>&1 || { log "initialising repository"; restic init; }

dir="$DUMP_DIR"
rm -rf "$dir" && mkdir -p "$dir"
trap 'rm -rf "$dir"' EXIT

coproc PSQL { psql -X -q -t -A -v ON_ERROR_STOP=1 -d "$POSTGRES_DB"; }
echo "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY; SELECT pg_export_snapshot();" >&"${PSQL[1]}"
read -r snapshot <&"${PSQL[0]}"
pg_dump --snapshot="$snapshot" --format=custom --no-owner --no-privileges \
  -d "$POSTGRES_DB" -f "$dir/customer_intel.dump"
echo "$MANIFEST_SQL;" >&"${PSQL[1]}"
read -r manifest <&"${PSQL[0]}"
echo "COMMIT;" >&"${PSQL[1]}"
eval "exec ${PSQL[1]}>&-"  # EOF ends psql
wait "$PSQL_PID" || true

pg_restore --list "$dir/customer_intel.dump" >/dev/null  # the dump is readable
echo "$manifest" > "$dir/manifest.json"
size=$(du -h "$dir/customer_intel.dump" | cut -f1)
# The erasure log (audit M6): erasures and opt-outs to replay after restoring an older dump.
files=(customer_intel.dump manifest.json)
if [ -f "${ERASURE_LOG:-}" ]; then
  cp "$ERASURE_LOG" "$dir/erasures.jsonl"
  files+=(erasures.jsonl)
fi

( cd "$dir" && restic backup --quiet --tag "$TAG" --host customer-intel "${files[@]}" )
restic forget --quiet --tag "$TAG" --keep-daily "${BACKUP_KEEP_DAILY:-14}" \
  --keep-weekly "${BACKUP_KEEP_WEEKLY:-8}" --keep-monthly "${BACKUP_KEEP_MONTHLY:-12}" --prune
log "backup stored (dump $size)"
