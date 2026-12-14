#!/usr/bin/env bash
set -euo pipefail

if [[ "${1:-}" == "--help" || "${1:-}" == "-h" ]]; then
  cat <<'EOF'
Usage: ./scripts/init-env.sh

Creates .env from .env.example with a freshly generated random BRIDGE_DB_PASSWORD
if .env does not already exist. Never overwrites an existing .env.
EOF
  exit 0
fi

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

gen_secret() {
  python3 -c 'import secrets; print(secrets.token_urlsafe(24).replace("-", "A").replace("_", "B"))'
}

if [[ -f .env ]]; then
  changed=0
  if grep -qE '^BRIDGE_DB_PASSWORD=(__CHANGE_ME__)?$' .env; then
    sed -i "s|^BRIDGE_DB_PASSWORD=.*|BRIDGE_DB_PASSWORD=$(gen_secret)|" .env
    echo "[init-env] Populated BRIDGE_DB_PASSWORD in existing .env."
    changed=1
  fi
  if grep -qE '^BRIDGE_RO_PASSWORD=(__CHANGE_ME__)?$' .env; then
    sed -i "s|^BRIDGE_RO_PASSWORD=.*|BRIDGE_RO_PASSWORD=$(gen_secret)|" .env
    echo "[init-env] Populated BRIDGE_RO_PASSWORD in existing .env."
    changed=1
  fi
  if ! grep -qE '^BRIDGE_AGENCY_DEMO_TOKEN=' .env; then
    printf '\n# Agency demo token for POST /confirm_delivery\nBRIDGE_AGENCY_DEMO_TOKEN=%s\n' "$(gen_secret)" >> .env
    echo "[init-env] Added BRIDGE_AGENCY_DEMO_TOKEN to existing .env."
    changed=1
  elif grep -qE '^BRIDGE_AGENCY_DEMO_TOKEN=(__CHANGE_ME__)?$' .env; then
    sed -i "s|^BRIDGE_AGENCY_DEMO_TOKEN=.*|BRIDGE_AGENCY_DEMO_TOKEN=$(gen_secret)|" .env
    echo "[init-env] Populated BRIDGE_AGENCY_DEMO_TOKEN in existing .env."
    changed=1
  fi
  if [[ "$changed" -eq 0 ]]; then
    echo "[init-env] .env already exists; leaving it untouched."
  fi
  exit 0
fi

BRIDGE_DB_PASSWORD="$(gen_secret)"
BRIDGE_RO_PASSWORD="$(gen_secret)"
BRIDGE_AGENCY_DEMO_TOKEN="$(gen_secret)"

sed \
  -e "s|^BRIDGE_DB_PASSWORD=.*|BRIDGE_DB_PASSWORD=${BRIDGE_DB_PASSWORD}|" \
  -e "s|^BRIDGE_RO_PASSWORD=.*|BRIDGE_RO_PASSWORD=${BRIDGE_RO_PASSWORD}|" \
  -e "s|^BRIDGE_AGENCY_DEMO_TOKEN=.*|BRIDGE_AGENCY_DEMO_TOKEN=${BRIDGE_AGENCY_DEMO_TOKEN}|" \
  .env.example > .env

chmod 600 .env
echo "[init-env] Created .env with generated secrets."
