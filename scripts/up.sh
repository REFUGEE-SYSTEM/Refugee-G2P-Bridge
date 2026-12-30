#!/usr/bin/env bash
set -euo pipefail

if [[ "${1:-}" == "--help" || "${1:-}" == "-h" ]]; then
  cat <<'EOF'
Usage: ./scripts/up.sh

Starts Refugee-G2P-Bridge (Postgres, Redis, DB migrations for g2pbridgedb and
examplebankdb, Partner API, Bridge Celery, Example Bank API & Celery),
idempotently seeds the Example Bank treasury account, creates delivery
confirmation DDL, and grants bridge_ro when PBMS & Registry Postgres are up.
EOF
  exit 0
fi

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

if [[ ! -f .env ]]; then
  echo "[up] .env not found; running ./scripts/init-env.sh ..."
  ./scripts/init-env.sh
fi

set -a
# shellcheck disable=SC1091
source .env
set +a

echo "[up] Starting Postgres and Redis ..."
docker compose up -d --wait postgres redis

echo "[up] Running Bridge and Example Bank DB migrations ..."
docker compose --profile bootstrap run --rm --build bridge-init
docker compose --profile bootstrap run --rm --build example-bank-init

echo "[up] Building and starting all Refugee-G2P-Bridge services ..."
docker compose up -d --build --wait

BRIDGE_PROJ="${COMPOSE_PROJECT_NAME:-refugee-g2p-bridge}"
BRIDGE_PG="$(docker ps --filter "label=com.docker.compose.project=${BRIDGE_PROJ}" --filter "label=com.docker.compose.service=postgres" --format '{{.Names}}' | head -n 1)"
DB_USER="${BRIDGE_DB_USER:-bridgeuser}"
BRIDGE_DB="${BRIDGE_DB_NAME:-g2pbridgedb}"
EB_DB="${EXAMPLE_BANK_DB_NAME:-examplebankdb}"

echo "[up] Ensuring Example Bank treasury account (${EXAMPLE_BANK_TREASURY_ACCOUNT_NUMBER:-1000000001})..."
docker exec -i "$BRIDGE_PG" psql -v ON_ERROR_STOP=1 -U "$DB_USER" -d "$EB_DB" \
  -v acct_num="${EXAMPLE_BANK_TREASURY_ACCOUNT_NUMBER:-1000000001}" \
  -v bal="${EXAMPLE_BANK_TREASURY_AVAILABLE_BALANCE:-1000000000}" \
  -v ccy="${EXAMPLE_BANK_TREASURY_ACCOUNT_CURRENCY:-UGX}" <<'SQL' >/dev/null
UPDATE accounts
SET available_balance = :'bal'::double precision,
    account_currency = :'ccy'
WHERE account_number = :'acct_num';
SQL

echo "[up] Ensuring delivery_confirmations table & summary view in ${BRIDGE_DB}..."
docker exec -i "$BRIDGE_PG" psql -v ON_ERROR_STOP=1 -U "$DB_USER" -d "$BRIDGE_DB" <<'SQL' >/dev/null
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
CREATE INDEX IF NOT EXISTS ix_delivery_confirmations_envelope ON delivery_confirmations (disbursement_envelope_id);
CREATE INDEX IF NOT EXISTS ix_delivery_confirmations_cycle ON delivery_confirmations (cycle_code_mnemonic);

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
GROUP BY e.id, e.benefit_program_mnemonic, e.cycle_code_mnemonic, e.benefit_code_mnemonic, COALESCE(NULLIF(e.measurement_unit, ''), 'kit');
SQL

PBMS_PG="$(docker ps --filter "label=com.docker.compose.project=${PBMS_COMPOSE_PROJECT:-refugee-pbms}" --filter "label=com.docker.compose.service=postgres" --format '{{.Names}}' | head -n 1)"
REG_PG="$(docker ps --filter "label=com.docker.compose.project=${REGISTRY_COMPOSE_PROJECT:-refugee-registry}" --filter "label=com.docker.compose.service=postgres" --format '{{.Names}}' | head -n 1)"
if [[ -n "$PBMS_PG" && -n "$REG_PG" && -n "${BRIDGE_RO_PASSWORD:-}" && "${BRIDGE_RO_PASSWORD}" != "__CHANGE_ME__" ]]; then
  echo "[up] Granting read-only access for bridge_ro on PBMS & Registry..."
  docker exec -i "$PBMS_PG" sh -c 'psql -v ON_ERROR_STOP=1 -U "${POSTGRES_USER:-postgres}" -d pbmsdb -v pw="$1"' _ "$BRIDGE_RO_PASSWORD" <<'SQL' >/dev/null
SELECT format('CREATE ROLE bridge_ro WITH LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE', :'pw')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'bridge_ro') \gexec
ALTER ROLE bridge_ro WITH LOGIN PASSWORD :'pw' NOSUPERUSER NOCREATEDB NOCREATEROLE;
GRANT CONNECT ON DATABASE pbmsdb TO bridge_ro;
GRANT USAGE ON SCHEMA public TO bridge_ro;
GRANT SELECT ON TABLE
  g2p_administrative_area_large, g2p_administrative_area_small, g2p_warehouse,
  g2p_warehouse_program_benefit_codes, g2p_administrative_area_large_g2p_warehouse_rel,
  g2p_agency, g2p_agency_program_benefit_codes, g2p_administrative_area_small_g2p_agency_rel
TO bridge_ro;
SQL
  docker exec -i "$REG_PG" sh -c 'psql -v ON_ERROR_STOP=1 -U "${POSTGRES_USER:-postgres}" -d refugee_registry_db -v pw="$1"' _ "$BRIDGE_RO_PASSWORD" <<'SQL' >/dev/null
SELECT format('CREATE ROLE bridge_ro WITH LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE', :'pw')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'bridge_ro') \gexec
ALTER ROLE bridge_ro WITH LOGIN PASSWORD :'pw' NOSUPERUSER NOCREATEDB NOCREATEROLE;
GRANT CONNECT ON DATABASE refugee_registry_db TO bridge_ro;
GRANT USAGE ON SCHEMA public TO bridge_ro;
REVOKE SELECT ON TABLE public.g2p_register_refugees FROM bridge_ro;
GRANT SELECT (internal_record_id, current_region, current_settlement) ON public.g2p_register_refugees TO bridge_ro;
SQL
fi

echo "[up] Refugee-G2P-Bridge is ready!"
echo "  Partner API:   http://localhost:${BRIDGE_API_PORT:-8395}/docs"
echo "  Example Bank:  http://localhost:${EXAMPLE_BANK_PORT:-8396}/docs"
