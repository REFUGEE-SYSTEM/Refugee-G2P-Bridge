#!/usr/bin/env bash
set -euo pipefail

# Idempotent creation of delivery_confirmations in g2pbridgedb under Bridge's own owner role.
# No GRANT, no REVOKE, no DROP, no superuser required.

PG_CONTAINER="${BRIDGE_PG_CONTAINER:-refugee-g2p-bridge-postgres-1}"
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
