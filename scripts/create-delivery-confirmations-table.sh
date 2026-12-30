#!/usr/bin/env bash
set -euo pipefail

# Idempotent creation of delivery_confirmations in g2pbridgedb under Bridge's own owner role.
# No GRANT, no REVOKE, no DROP, no superuser required.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
if [[ -f "$REPO_DIR/.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "$REPO_DIR/.env"
  set +a
fi

BRIDGE_PROJ="${COMPOSE_PROJECT_NAME:-refugee-g2p-bridge}"
PG_CONTAINER="${BRIDGE_PG_CONTAINER:-$(docker ps --filter "label=com.docker.compose.project=${BRIDGE_PROJ}" --filter "label=com.docker.compose.service=postgres" --format '{{.Names}}' | head -n 1)}"
PG_CONTAINER="${PG_CONTAINER:-${BRIDGE_PROJ}-postgres-1}"
DB_USER="${BRIDGE_DB_USER:-bridgeuser}"
DB_NAME="${BRIDGE_DB_NAME:-g2pbridgedb}"

docker exec -i "$PG_CONTAINER" psql -v ON_ERROR_STOP=1 -U "$DB_USER" -d "$DB_NAME" <<'SQL'
CREATE TABLE IF NOT EXISTS delivery_confirmations (
    disbursement_id VARCHAR PRIMARY KEY,
    disbursement_envelope_id VARCHAR NOT NULL,
    cycle_code_mnemonic VARCHAR NOT NULL,
    agency_id VARCHAR,
    agency_mnemonic VARCHAR,
    administrative_zone_mnemonic_small VARCHAR,
    quantity_confirmed DOUBLE PRECISION NOT NULL,
    confirmed_at TIMESTAMPTZ NOT NULL,
    proof_reference VARCHAR NOT NULL UNIQUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS ix_delivery_confirmations_envelope
    ON delivery_confirmations (disbursement_envelope_id);

CREATE INDEX IF NOT EXISTS ix_delivery_confirmations_cycle
    ON delivery_confirmations (cycle_code_mnemonic);
SQL

echo "[create-delivery-confirmations-table] delivery_confirmations is ready in ${DB_NAME}."
