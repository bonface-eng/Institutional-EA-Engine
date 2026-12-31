#!/usr/bin/env bash
set -Eeuo pipefail

if [[ "${EUID}" -ne 0 ]]; then
  echo "Run as root: sudo bash deploy/scripts/install-systemd-templates.sh" >&2
  exit 1
fi

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "${SCRIPT_DIR}/../.." && pwd)"
SOURCE_DIR="${REPO_ROOT}/deploy/systemd"
TARGET_DIR="/etc/systemd/system"

units=(
  "institutional-ea-mt5@.service"
  "institutional-ea-engine@.service"
  "institutional-ea-bridge@.service"
  "institutional-ea-companion@.service"
  "institutional-ea-public-gateway@.service"
)

for unit in "${units[@]}"; do
  source_file="${SOURCE_DIR}/${unit}"
  if [[ ! -s "${source_file}" ]]; then
    echo "Required systemd template missing or empty: ${source_file}" >&2
    exit 1
  fi
done

install -d -o root -g root -m 0755 "${TARGET_DIR}"
for unit in "${units[@]}"; do
  install -o root -g root -m 0644 "${SOURCE_DIR}/${unit}" "${TARGET_DIR}/${unit}"
done

systemctl daemon-reload
echo "Installed all five Institutional EA systemd templates."
echo "No account instance was enabled or started."
echo "Provision each account's user, private Wine prefix, terminal, app checkout, venv, and protected environment file before starting its services."
