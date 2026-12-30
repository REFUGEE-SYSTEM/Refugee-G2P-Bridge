#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

if [ -z "${BRIDGE_RO_PASSWORD:-}" ] && [ -f "$REPO_DIR/.env" ]; then
  BRIDGE_RO_PASSWORD="$(grep -E '^BRIDGE_RO_PASSWORD=' "$REPO_DIR/.env" | tail -n 1 | cut -d= -f2- | sed 's/^["'\'']//;s/["'\'']$//')"
fi

if [ -z "${BRIDGE_RO_PASSWORD:-}" ] || [ "${BRIDGE_RO_PASSWORD}" = "__CHANGE_ME__" ]; then
  echo "ERROR: BRIDGE_RO_PASSWORD is empty or placeholder. Export BRIDGE_RO_PASSWORD or set it in $REPO_DIR/.env." >&2
  exit 1
fi

resolve_pg() {
  local proj="$1"
  local c
  c="$(docker ps --filter "label=com.docker.compose.project=${proj}" --filter "label=com.docker.compose.service=postgres" --format '{{.Names}}' | head -n 1)"
  echo "${c:-${proj}-postgres-1}"
}

PBMS_PG_CONTAINER="${PBMS_PG_CONTAINER:-$(resolve_pg "${PBMS_COMPOSE_PROJECT:-refugee-pbms}")}"
REGISTRY_PG_CONTAINER="${REGISTRY_PG_CONTAINER:-$(resolve_pg "${REGISTRY_COMPOSE_PROJECT:-refugee-registry}")}"

echo "Granting read-only access to role 'bridge_ro' on pbmsdb ($PBMS_PG_CONTAINER)..."
docker exec -i "$PBMS_PG_CONTAINER" sh -c 'psql -v ON_ERROR_STOP=1 -U "${POSTGRES_USER:-postgres}" -d pbmsdb -v pw="$1"' _ "$BRIDGE_RO_PASSWORD" << 'SQL'
SELECT format(
  'CREATE ROLE bridge_ro WITH LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE',
  :'pw'
)
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'bridge_ro')
\gexec

ALTER ROLE bridge_ro WITH LOGIN PASSWORD :'pw' NOSUPERUSER NOCREATEDB NOCREATEROLE;

GRANT CONNECT ON DATABASE pbmsdb TO bridge_ro;
GRANT USAGE ON SCHEMA public TO bridge_ro;
GRANT SELECT ON TABLE
  public.g2p_administrative_area_large,
  public.g2p_administrative_area_small,
  public.g2p_warehouse,
  public.g2p_warehouse_program_benefit_codes,
  public.g2p_administrative_area_large_g2p_warehouse_rel,
  public.g2p_agency,
  public.g2p_agency_program_benefit_codes,
  public.g2p_administrative_area_small_g2p_agency_rel
TO bridge_ro;
SQL

echo "Granting column-level read-only access to role 'bridge_ro' on refugee_registry_db ($REGISTRY_PG_CONTAINER)..."
docker exec -i "$REGISTRY_PG_CONTAINER" sh -c 'psql -v ON_ERROR_STOP=1 -U "${POSTGRES_USER:-postgres}" -d refugee_registry_db -v pw="$1"' _ "$BRIDGE_RO_PASSWORD" << 'SQL'
SELECT format(
  'CREATE ROLE bridge_ro WITH LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE',
  :'pw'
)
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'bridge_ro')
\gexec

ALTER ROLE bridge_ro WITH LOGIN PASSWORD :'pw' NOSUPERUSER NOCREATEDB NOCREATEROLE;

GRANT CONNECT ON DATABASE refugee_registry_db TO bridge_ro;
GRANT USAGE ON SCHEMA public TO bridge_ro;
REVOKE SELECT ON TABLE public.g2p_register_refugees FROM bridge_ro;
GRANT SELECT (internal_record_id, current_region, current_settlement)
  ON public.g2p_register_refugees TO bridge_ro;
SQL

echo "Done: bridge_ro grants applied."
