# Refugee-G2P-Bridge

Standalone OpenG2P Bridge + Example Bank Simulator (`EXAMPLE-BANK` in `UGX`) for the Refugee project.

> **Demo Notice**: All bank accounts, treasury balances (`1000000001`, `UGX`), and disbursements processed by `EXAMPLE-BANK` are **100% fictional**. No real bank, mobile wallet, or payment network is connected.

## Quick Start

1. Ensure `Refugee-SPAR` is running and seeded (`:8390`).
2. Start `Refugee-G2P-Bridge`:

```bash
./scripts/init-env.sh
./scripts/up.sh
./scripts/seed-demo.sh
./scripts/smoke-test.sh
```

## Endpoints & Ports

| Service | Host Port | URL |
|---|---|---|
| Bridge Partner API | `8395` | `http://localhost:8395/docs` |
| Example Bank Simulator API | `8396` | `http://localhost:8396/docs` |
| Postgres (`g2pbridgedb`, `examplebankdb`) | `5736` | `localhost:5736` |
| Redis | `6681` | `localhost:6681` |

## Bridge Endpoints Called by PBMS
- `POST /create_disbursement_envelopes`
- `POST /create_disbursements`
- `POST /get_disbursement_envelope_status`
- `POST /get_disbursement_batch_control`

## Operations

- `./scripts/status.sh` — container status and endpoints
- `./scripts/logs.sh [service]` — tail service logs
- `./scripts/down.sh` — stop containers (preserves volumes)
- `./scripts/reset.sh [--yes]` — stop containers and delete `refugee_bridge_*` volumes only

## Testing

The GitHub Actions pipeline validates Python compilation, shell syntax, and Docker Compose configuration, then starts a complete SPAR + Bridge + Example Bank integration environment using fictional fixtures.

The integration job runs:
- Bridge Partner API unit tests
- Bridge Celery worker tests for funds checks, fund blocking, payment dispatch, SPAR mapper resolution, and MT940 processing
- Bridge Celery beat producer tests
- Example Bank API and worker tests
- Live API contract checks against the Partner API and Example Bank OpenAPI specifications, including malformed-request rejection
- Full 3-beneficiary end-to-end flow: disbursement envelope, SPAR financial-address resolution, Example Bank payment processing, and MT940 reconciliation

Run the API contract checks after starting the Bridge and Example Bank stack: python3 tests/e2e/test_api_contract.py

Run the full end-to-end flow after starting and seeding both SPAR and Bridge: ./scripts/smoke-test.sh

CI uses fictional beneficiary IDs and bank accounts, generated credentials, isolated ports, and removes its containers and volumes after the run. No real financial institution or payment network is contacted.

## Resource Use & Timing (Cleancheck Verified)
- **E2E 3-beneficiary disbursement + MT940 reconciliation**: ~`25s` (`Poll 5`, 5s beat intervals)
- **Memory (`docker stats --no-stream`, 8 containers)**: `~837.6 MiB` total (`bridge-celery-worker` `201.4 MiB`, `bridge-celery-beat` `167.8 MiB`, `example-bank-celery-beat` `127.2 MiB`, `example-bank-celery-worker` `121.9 MiB`, `bridge-partner-api` `73.45 MiB`, `postgres` `72.26 MiB`, `example-bank-api` `68.42 MiB`, `redis` `5.21 MiB`)
