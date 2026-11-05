#!/usr/bin/env bash
# Deploy a release tarball on the VPS (deploy.ps1 uploads it and calls this):
#   bash deploy.sh /tmp/customer-intel-<sha>.tar.gz
#   bash deploy.sh --rollback <sha>      # restart a previous release's images
# Order: pre-deploy backup -> build -> migrate (one-shot service) -> app, worker -> smoke test.
set -euo pipefail
base=/opt/customer-intel
env_file="$base/shared/.env"
[[ -f "$env_file" ]] || { echo "missing $env_file; run install-vps.sh first" >&2; exit 1; }
setting() { grep -E "^$1=" "$env_file" | head -1 | cut -d= -f2-; }
domain=$(setting DOMAIN)

if [[ "${1:-}" == "--rollback" ]]; then
  sha="${2:?usage: deploy.sh --rollback <sha>}"
  rel="$base/releases/$sha"
  [[ -d "$rel" ]] || { echo "no release $sha in $base/releases" >&2; exit 1; }
  echo "Rolling back code to $sha. The database schema is NOT rolled back; if the newer"
  echo "release migrated it, restore the pre-deploy backup (docs/RUNBOOK.md)."
else
  tarball="${1:?usage: deploy.sh <release.tar.gz>}"
  sha=$(basename "$tarball" .tar.gz); sha=${sha#customer-intel-}
  rel="$base/releases/$sha"
  rm -rf "$rel" && mkdir -p "$rel"
  tar -xzf "$tarball" -C "$rel"
fi
ln -sf "$env_file" "$rel/deploy/.env"
cd "$rel/deploy"
compose() { APP_VERSION="$sha" docker compose -p customer-intel -f compose.prod.yml "$@"; }

if [[ -z "$(setting RESTIC_REPOSITORY)" ]]; then
  echo "WARNING: BACKUPS NOT CONFIGURED (RESTIC_REPOSITORY is empty)."
elif docker ps --format '{{.Names}}' | grep -qx customer-intel-backup-1; then
  echo "Pre-deploy backup..."
  docker exec customer-intel-backup-1 backup.sh || { echo "backup failed; deploy stopped" >&2; exit 1; }
fi

compose build --pull
compose up -d --remove-orphans

echo "Waiting for https://$domain ..."
for _ in $(seq 1 60); do
  if curl -fsS --resolve "$domain:443:127.0.0.1" "https://$domain/healthz" >/dev/null 2>&1; then
    ok=1; break
  fi
  sleep 3
done
[[ "${ok:-}" == 1 ]] || { echo "app did not become healthy; see: docker compose logs app" >&2; exit 1; }
sleep 20  # first worker heartbeat
curl -fsS --resolve "$domain:443:127.0.0.1" "https://$domain/healthz/worker" \
  || { echo "worker not reporting; see: docker compose logs worker" >&2; exit 1; }
echo

ln -sfn "$rel" "$base/current"
# Keep the 5 newest releases; never the one just made current, whatever its folder name.
find "$base/releases" -mindepth 1 -maxdepth 1 -type d -printf '%T@ %p\0' \
  | sort -z -rn | tail -z -n +6 | cut -z -d' ' -f2- \
  | while IFS= read -r -d '' old; do [[ "$old" == "$rel" ]] || rm -rf -- "$old"; done
docker image prune -f >/dev/null
echo "Deployed $sha to https://$domain"
