#!/usr/bin/env bash
# Daily backup at BACKUP_AT_UTC (HH:MM, default 21:30 UTC = 03:00 IST); restore check
# on Sundays after the backup. Each run pings BACKUP_PING_URL, so a dead-man's-switch
# monitor (e.g. healthchecks.io) alerts when backups stop or fail.
if [[ -z "${RESTIC_REPOSITORY:-}" || -z "${RESTIC_PASSWORD:-}" ]]; then
  # Stay up (no restart loop) and keep saying so; the monitor ping marks it failed.
  while true; do
    echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) backup: NOT CONFIGURED - set RESTIC_REPOSITORY and RESTIC_PASSWORD"
    [[ -n "${BACKUP_PING_URL:-}" ]] && curl -fsS -m 10 "${BACKUP_PING_URL}/fail" >/dev/null || true
    sleep 3600
  done
fi
source /usr/local/bin/common.sh

at="${BACKUP_AT_UTC:-21:30}"
log "scheduler started; daily at $at UTC"
while true; do
  now=$(date -u +%s)
  next=$(date -u -d "today $at" +%s)
  (( next <= now )) && next=$(date -u -d "tomorrow $at" +%s)
  sleep $(( next - now ))
  if backup.sh && { [[ "$(date -u +%u)" != 7 ]] || verify-restore.sh; }; then
    ping_monitor ""
  else
    log "FAILED"
    ping_monitor "/fail"
  fi
done
