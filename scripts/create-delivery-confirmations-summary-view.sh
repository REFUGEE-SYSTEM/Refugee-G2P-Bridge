#!/usr/bin/env bash
set -euo pipefail

# Idempotent creation of aggregate-only delivery_confirmations_summary view in g2pbridgedb.
# Runs under Bridge's own owner role. No GRANT, no REVOKE, no DROP, no superuser required.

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
CREATE OR REPLACE VIEW public.delivery_confirmations_summary AS
SELECT
    e.id AS disbursement_envelope_id,
    e.benefit_program_mnemonic,
    e.cycle_code_mnemonic,
    e.benefit_code_mnemonic,
    COALESCE(NULLIF(e.measurement_unit, ''), 'kit') AS measurement_unit,
    COUNT(d.id) FILTER (WHERE d.disbursement_quantity > 0)::int AS kits_planned,
    COUNT(dc.disbursement_id)::int AS kits_confirmed,
    MAX(dc.confirmed_at) AS last_confirmed_at
FROM disbursement_envelopes e
LEFT JOIN disbursements d ON d.disbursement_envelope_id = e.id
LEFT JOIN delivery_confirmations dc ON dc.disbursement_id = d.id
WHERE COALESCE(e.benefit_type, 'CASH_DIGITAL') = 'COMMODITY'
  AND e.id NOT ILIKE '%smoke%'
GROUP BY
    e.id,
    e.benefit_program_mnemonic,
    e.cycle_code_mnemonic,
    e.benefit_code_mnemonic,
    e.measurement_unit;
SQL

echo "[create-delivery-confirmations-summary-view] public.delivery_confirmations_summary is ready in ${DB_NAME}."
