#!/usr/bin/env bash
# One-time setup of an Ubuntu 22.04/24.04 VPS, run as root from an unpacked release:
#   bash deploy/install-vps.sh intel.example.com ops@example.com
# Installs Docker, a firewall (SSH, HTTP, HTTPS only) and automatic security updates,
# and writes /opt/customer-intel/shared/.env with fresh secrets. Safe to re-run: an
# existing .env is never overwritten.
set -euo pipefail
domain="${1:?usage: install-vps.sh <domain> <acme-email>}"
email="${2:?usage: install-vps.sh <domain> <acme-email>}"
here="$(cd "$(dirname "$0")" && pwd)"
base=/opt/customer-intel

[[ $EUID -eq 0 ]] || { echo "run as root" >&2; exit 1; }
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -y -q ca-certificates curl gnupg openssl ufw unattended-upgrades

if ! command -v docker >/dev/null; then
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
  chmod a+r /etc/apt/keyrings/docker.asc
  . /etc/os-release
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu ${VERSION_CODENAME} stable" \
    > /etc/apt/sources.list.d/docker.list
  apt-get update -q
  apt-get install -y -q docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
fi
systemctl enable --now docker

ufw default deny incoming
ufw default allow outgoing
ufw allow OpenSSH
ufw allow 80/tcp
ufw allow 443/tcp
ufw allow 443/udp
ufw --force enable
echo 'APT::Periodic::Unattended-Upgrade "1";' > /etc/apt/apt.conf.d/20auto-upgrades
echo 'APT::Periodic::Update-Package-Lists "1";' >> /etc/apt/apt.conf.d/20auto-upgrades

mkdir -p "$base/releases" "$base/shared"
chmod 700 "$base/shared"
env_file="$base/shared/.env"
if [[ -f "$env_file" ]]; then
  echo "kept existing $env_file"
else
  key() { openssl rand 32 | base64 | tr '+/' '-_'; }
  pw=$(openssl rand -hex 24)
  sed -e "s|^DOMAIN=.*|DOMAIN=$domain|" \
      -e "s|^ACME_EMAIL=.*|ACME_EMAIL=$email|" \
      -e "s|^POSTGRES_PASSWORD=__generated__|POSTGRES_PASSWORD=$pw|" \
      -e "s|customer_intel:__generated__@db|customer_intel:$pw@db|" \
      -e "s|^PII_ENCRYPTION_KEY=__generated__|PII_ENCRYPTION_KEY=$(key)|" \
      -e "s|^PII_INDEX_KEY=__generated__|PII_INDEX_KEY=$(key)|" \
      -e "s|^RESTIC_PASSWORD=__generated__|RESTIC_PASSWORD=$(openssl rand -base64 33)|" \
      -e "s|^SEARXNG_SECRET=__generated__|SEARXNG_SECRET=$(openssl rand -hex 32)|" \
      "$here/env.prod.example" > "$env_file"
  chmod 600 "$env_file"
  cat <<MSG

Wrote $env_file with new secrets.
NOW, before importing any customer data:
  1. Copy PII_ENCRYPTION_KEY, PII_INDEX_KEY and RESTIC_PASSWORD into your password manager.
  2. Set RESTIC_REPOSITORY (and its credentials) for off-server backups.
  3. Set SEARCH_API_KEY (Serper) and ANTHROPIC_API_KEY, or switch to the free options
     described next to them.
  4. Optionally set ALERT_WEBHOOK_URL and BACKUP_PING_URL.
     nano $env_file
MSG
fi
echo "VPS ready. Point DNS for $domain at this server, then deploy."
