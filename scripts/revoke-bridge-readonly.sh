#!/usr/bin/env bash
set -euo pipefail

PBMS_PG_CONTAINER="${PBMS_PG_CONTAINER:-refugee-pbms-postgres-1}"
REGISTRY_PG_CONTAINER="${REGISTRY_PG_CONTAINER:-refugee-registry-postgres-1}"

echo "Revoking read-only access for role 'bridge_ro' on pbmsdb ($PBMS_PG_CONTAINER)..."
docker exec -i "$PBMS_PG_CONTAINER" sh -c 'psql -v ON_ERROR_STOP=1 -U "${POSTGRES_USER:-postgres}" -d pbmsdb' << 'SQL'
SELECT 'REVOKE SELECT ON TABLE
  public.g2p_administrative_area_large,
  public.g2p_administrative_area_small,
  public.g2p_warehouse,
  public.g2p_warehouse_program_benefit_codes,
  public.g2p_administrative_area_large_g2p_warehouse_rel,
  public.g2p_agency,
  public.g2p_agency_program_benefit_codes,
  public.g2p_administrative_area_small_g2p_agency_rel
FROM bridge_ro;'
WHERE EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'bridge_ro')
\gexec

SELECT 'REVOKE USAGE ON SCHEMA public FROM bridge_ro;'
WHERE EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'bridge_ro')
\gexec

SELECT 'REVOKE CONNECT ON DATABASE pbmsdb FROM bridge_ro;'
WHERE EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'bridge_ro')
\gexec

SELECT 'DROP ROLE bridge_ro;'
WHERE EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'bridge_ro')
  AND NOT EXISTS (
    SELECT 1 FROM pg_shdepend d
    JOIN pg_roles r ON r.oid = d.refobjid
    WHERE r.rolname = 'bridge_ro'
  )
\gexec
SQL

echo "Revoking read-only access for role 'bridge_ro' on refugee_registry_db ($REGISTRY_PG_CONTAINER)..."
docker exec -i "$REGISTRY_PG_CONTAINER" sh -c 'psql -v ON_ERROR_STOP=1 -U "${POSTGRES_USER:-postgres}" -d refugee_registry_db' << 'SQL'
SELECT 'REVOKE SELECT ON TABLE public.g2p_register_refugees FROM bridge_ro;'
WHERE EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'bridge_ro')
\gexec

SELECT 'REVOKE USAGE ON SCHEMA public FROM bridge_ro;'
WHERE EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'bridge_ro')
\gexec

SELECT 'REVOKE CONNECT ON DATABASE refugee_registry_db FROM bridge_ro;'
WHERE EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'bridge_ro')
\gexec

SELECT 'DROP ROLE bridge_ro;'
WHERE EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'bridge_ro')
  AND NOT EXISTS (
    SELECT 1 FROM pg_shdepend d
    JOIN pg_roles r ON r.oid = d.refobjid
    WHERE r.rolname = 'bridge_ro'
  )
\gexec
SQL

echo "Done: bridge_ro revoke completed."
