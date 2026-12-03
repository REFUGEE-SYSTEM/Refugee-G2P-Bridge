#!/usr/bin/env python3
"""Live contract checks for the Bridge Partner API and Example Bank simulator.

Run after docker compose is healthy:
  python3 tests/e2e/test_api_contract.py
The complete payment lifecycle is exercised separately by scripts/smoke-test.sh.
"""
from __future__ import annotations

import json
import os
from urllib.error import HTTPError
from urllib.request import Request, urlopen

BRIDGE_URL = os.getenv("BRIDGE_API_URL", "http://127.0.0.1:8395").rstrip("/")
BANK_URL = os.getenv("EXAMPLE_BANK_API_URL", "http://127.0.0.1:8396").rstrip("/")


def get_json(url: str) -> dict:
    with urlopen(url, timeout=10) as response:
        assert response.status == 200, f"{url}: HTTP {response.status}"
        return json.loads(response.read().decode("utf-8"))


def post_json(url: str, payload: dict, expected_status: int) -> tuple[int, dict]:
    request = Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=10) as response:
            status, body = response.status, response.read()
    except HTTPError as exc:
        status, body = exc.code, exc.read()
    parsed = json.loads(body) if body else {}
    assert status == expected_status, (
        f"{url}: expected HTTP {expected_status}, got {status}: {parsed}"
    )
    return status, parsed


def main() -> None:
    # Service liveness and published API contracts.
    for label, base in (("Bridge", BRIDGE_URL), ("Example Bank", BANK_URL)):
        ping = urlopen(f"{base}/ping", timeout=10)
        assert ping.status == 200 and b"pong" in ping.read().lower()
        print(f"PASS {label} health endpoint")

    bridge_openapi = get_json(f"{BRIDGE_URL}/openapi.json")
    bank_openapi = get_json(f"{BANK_URL}/openapi.json")
    bridge_paths = bridge_openapi.get("paths", {})
    bank_paths = bank_openapi.get("paths", {})

    required_bridge = {
        "/create_disbursement_envelopes",
        "/create_disbursements",
        "/cancel_disbursement_envelope",
        "/amend_disbursement_envelope",
        "/cancel_disbursements",
        "/get_disbursement_envelope_status",
        "/get_disbursement_batch_control",
        "/upload_mt940",
    }
    missing_bridge = sorted(required_bridge - set(bridge_paths))
    assert not missing_bridge, f"Bridge OpenAPI missing routes: {missing_bridge}"
    print(f"PASS Bridge OpenAPI exposes {len(required_bridge)} required partner routes")

    required_bank = {
        "/check_funds",
        "/block_funds",
        "/initiate_payment",
        "/generate_account_statement",
    }
    missing_bank = sorted(required_bank - set(bank_paths))
    assert not missing_bank, f"Example Bank OpenAPI missing routes: {missing_bank}"
    print(f"PASS Example Bank OpenAPI exposes {len(required_bank)} required bank routes")

    # Malformed payloads must be rejected by FastAPI schema validation before
    # business processing or background jobs are enqueued.
    for path in (
        "/create_disbursement_envelopes",
        "/create_disbursements",
        "/get_disbursement_envelope_status",
    ):
        post_json(f"{BRIDGE_URL}{path}", {}, 422)
        print(f"PASS Bridge rejects malformed payload: {path}")


if __name__ == "__main__":
    main()
