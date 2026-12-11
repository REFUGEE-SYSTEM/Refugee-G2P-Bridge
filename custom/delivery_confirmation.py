"""Custom in-kind delivery confirmation (POD) receiver for G2P Bridge.

Mounts ``POST /confirm_delivery`` in ``monitoring_app.py`` without editing any
vendor files. Requires an agency token from the ``BRIDGE_AGENCY_DEMO_TOKEN``
environment variable, validates in-kind cycle eligibility, records confirmations
idempotently by ``disbursement_id``, and returns aggregate counts only (zero PII).
"""

from __future__ import annotations

import hmac
import logging
import os
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from fastapi import Header, HTTPException
from openg2p_fastapi_common.context import dbengine
from openg2p_fastapi_common.controller import BaseController
from openg2p_fastapi_common.service import BaseService
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

_logger = logging.getLogger("bridge_delivery_confirmation")
_IST = timezone(timedelta(hours=5, minutes=30))
_ENV_TOKEN_NAME = "BRIDGE_AGENCY_DEMO_TOKEN"


def _format_ist(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    local = dt.astimezone(_IST)
    return f"{local.day} {local.strftime('%b %Y, %H:%M IST')}"


def _verify_agency_token(
    x_agency_token: Optional[str],
    authorization: Optional[str],
) -> None:
    expected = (os.environ.get(_ENV_TOKEN_NAME) or "").strip()
    if not expected:
        raise HTTPException(
            status_code=401,
            detail=f"Agency token is not configured ({_ENV_TOKEN_NAME}).",
        )
    provided = (x_agency_token or "").strip()
    if not provided and authorization:
        parts = authorization.strip().split(None, 1)
        if len(parts) == 2 and parts[0].lower() == "bearer":
            provided = parts[1].strip()
    if not provided or not hmac.compare_digest(provided, expected):
        raise HTTPException(status_code=401, detail="Invalid or missing agency token.")


def _extract_cycle_number(cycle_code: str) -> str:
    m = re.search(r"(\d+)", str(cycle_code or ""))
    return m.group(1) if m else re.sub(r"[^A-Za-z0-9]+", "", str(cycle_code or "0"))[:8]


class ConfirmDeliveryRequest(BaseModel):
    cycle_number: Optional[int] = None
    cycle_code_mnemonic: Optional[str] = None
    count: Optional[int] = None
    all: bool = False
    dry_run: bool = True
    proof_prefix: str = "DEMO-POD"


class ConfirmDeliveryResponse(BaseModel):
    cycle_code_mnemonic: str
    benefit_code_mnemonic: str
    dry_run: bool
    planned_total: int
    confirmed_before: int
    confirmed_this_run: int
    would_confirm: int
    confirmed_total: int
    remaining: int
    percent_confirmed: float
    proof_prefix: str
    timestamp_ist: str
    message: str


def compute_confirmation_plan(
    entitled_rows: List[Dict[str, Any]],
    already_confirmed_ids: set[str],
    existing_proof_refs: set[str],
    *,
    cycle_code_mnemonic: str,
    count: Optional[int],
    confirm_all: bool,
    proof_prefix: str = "DEMO-POD",
) -> Dict[str, Any]:
    """Pure planner for idempotent delivery confirmation (testable without DB)."""
    planned_total = len(entitled_rows)
    confirmed_before = sum(1 for r in entitled_rows if r["disbursement_id"] in already_confirmed_ids)
    remaining_rows = [r for r in entitled_rows if r["disbursement_id"] not in already_confirmed_ids]

    if confirm_all or count is None:
        target = len(remaining_rows)
    else:
        if count < 0:
            raise ValueError("Count must be zero or positive.")
        target = min(int(count), len(remaining_rows))

    selected = remaining_rows[:target]
    cyc_num = _extract_cycle_number(cycle_code_mnemonic)
    clean_prefix = re.sub(r"[^A-Za-z0-9-]+", "", proof_prefix or "DEMO-POD") or "DEMO-POD"

    seq = 1
    planned_inserts: List[Dict[str, Any]] = []
    for row in selected:
        while f"{clean_prefix}-{cyc_num}-{seq:03d}" in existing_proof_refs:
            seq += 1
        ref = f"{clean_prefix}-{cyc_num}-{seq:03d}"
        existing_proof_refs.add(ref)
        seq += 1
        planned_inserts.append(
            {
                "disbursement_id": row["disbursement_id"],
                "disbursement_envelope_id": row["disbursement_envelope_id"],
                "cycle_code_mnemonic": cycle_code_mnemonic,
                "agency_id": row.get("agency_id"),
                "agency_mnemonic": row.get("agency_mnemonic"),
                "administrative_zone_mnemonic_small": row.get("administrative_zone_mnemonic_small"),
                "quantity_confirmed": float(row.get("disbursement_quantity") or 1.0),
                "proof_reference": ref,
            }
        )

    return {
        "planned_total": planned_total,
        "confirmed_before": confirmed_before,
        "selected": planned_inserts,
        "remaining_after": max(0, len(remaining_rows) - len(planned_inserts)),
    }


_TABLE_DDL = (
    """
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
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS ix_delivery_confirmations_envelope
        ON delivery_confirmations (disbursement_envelope_id)
    """,
    """
    CREATE INDEX IF NOT EXISTS ix_delivery_confirmations_cycle
        ON delivery_confirmations (cycle_code_mnemonic)
    """,
)


async def ensure_delivery_confirmations_table(engine=None) -> None:
    """Idempotently create delivery_confirmations under Bridge's own owner role."""
    target_engine = engine or dbengine.get()
    async with target_engine.begin() as conn:
        for stmt in _TABLE_DDL:
            await conn.execute(text(stmt))


class DeliveryConfirmationService(BaseService):
    async def confirm_delivery(self, req: ConfirmDeliveryRequest) -> ConfirmDeliveryResponse:
        if req.cycle_number is None and not (req.cycle_code_mnemonic or "").strip():
            raise HTTPException(status_code=400, detail="Provide cycle_number or cycle_code_mnemonic.")

        cycle_target = (
            req.cycle_code_mnemonic.strip()
            if (req.cycle_code_mnemonic or "").strip()
            else f"Disbursement Cycle {int(req.cycle_number)}"
        )

        engine = dbengine.get()
        session_maker = async_sessionmaker(engine, expire_on_commit=False)
        now_utc = datetime.now(timezone.utc)

        async with session_maker() as session:
            env_rows = (
                await session.execute(
                    text(
                        """
                        SELECT id, benefit_program_mnemonic, benefit_code_mnemonic,
                               benefit_type, cycle_code_mnemonic, total_disbursement_quantity
                        FROM disbursement_envelopes
                        WHERE cycle_code_mnemonic = :cyc
                          AND id NOT ILIKE '%smoke%'
                        ORDER BY created_at ASC
                        """
                    ),
                    {"cyc": cycle_target},
                )
            ).mappings().all()

            if not env_rows:
                raise HTTPException(status_code=404, detail=f"Cycle '{cycle_target}' was not found.")

            # Select in-kind (COMMODITY) envelopes; refuse cash-only cycles
            inkind_envs = [
                e for e in env_rows
                if str(e["benefit_type"] or "").upper() == "COMMODITY"
                and "CASH" not in str(e["benefit_code_mnemonic"] or "").upper()
            ]
            if not inkind_envs:
                raise HTTPException(
                    status_code=400,
                    detail=f"Cycle '{cycle_target}' is a cash cycle, not an in-kind cycle.",
                )
            env_rows = inkind_envs

            env_ids = [str(e["id"]) for e in env_rows]
            geo_rows = (
                await session.execute(
                    text(
                        """
                        SELECT disbursement_envelope_id, agency_allocation_status
                        FROM disbursement_batch_control
                        WHERE disbursement_envelope_id = ANY(:env_ids)
                        """
                    ),
                    {"env_ids": env_ids},
                )
            ).mappings().all()

            if not geo_rows or any(str(g["agency_allocation_status"] or "").upper() != "PROCESSED" for g in geo_rows):
                raise HTTPException(
                    status_code=400,
                    detail=f"Cycle '{cycle_target}' is not ready for delivery confirmation yet.",
                )

            entitled_rows = [
                dict(r)
                for r in (
                    await session.execute(
                        text(
                            """
                            SELECT d.id AS disbursement_id,
                                   d.disbursement_envelope_id,
                                   d.disbursement_quantity,
                                   g.agency_id,
                                   g.agency_mnemonic,
                                   g.administrative_zone_mnemonic_small
                            FROM disbursements d
                            LEFT JOIN disbursement_resolution_geo_address g
                              ON g.disbursement_id = d.id
                            WHERE d.disbursement_envelope_id = ANY(:env_ids)
                              AND d.disbursement_quantity > 0
                            ORDER BY d.id ASC
                            """
                        ),
                        {"env_ids": env_ids},
                    )
                ).mappings().all()
            ]

            if not entitled_rows:
                raise HTTPException(
                    status_code=400,
                    detail=f"Cycle '{cycle_target}' has no entitled kits to confirm.",
                )

            try:
                existing_rows = (
                    await session.execute(
                        text(
                            """
                            SELECT disbursement_id, proof_reference
                            FROM delivery_confirmations
                            WHERE disbursement_envelope_id = ANY(:env_ids)
                            """
                        ),
                        {"env_ids": env_ids},
                    )
                ).mappings().all()
            except Exception as exc:
                raise HTTPException(
                    status_code=503,
                    detail="Delivery confirmations table is not initialized. Run scripts/create-delivery-confirmations-table.sh first.",
                ) from exc

            already_ids = {str(r["disbursement_id"]) for r in existing_rows}
            existing_refs = {str(r["proof_reference"]) for r in existing_rows}

            try:
                plan = compute_confirmation_plan(
                    entitled_rows,
                    already_ids,
                    existing_refs,
                    cycle_code_mnemonic=cycle_target,
                    count=req.count,
                    confirm_all=req.all,
                    proof_prefix=req.proof_prefix,
                )
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

            planned_total = plan["planned_total"]
            confirmed_before = plan["confirmed_before"]
            to_insert = plan["selected"]

            confirmed_this_run = 0
            if not req.dry_run and to_insert:
                for item in to_insert:
                    res = await session.execute(
                        text(
                            """
                            INSERT INTO delivery_confirmations (
                                disbursement_id,
                                disbursement_envelope_id,
                                cycle_code_mnemonic,
                                agency_id,
                                agency_mnemonic,
                                administrative_zone_mnemonic_small,
                                quantity_confirmed,
                                confirmed_at,
                                proof_reference
                            ) VALUES (
                                :disbursement_id,
                                :disbursement_envelope_id,
                                :cycle_code_mnemonic,
                                :agency_id,
                                :agency_mnemonic,
                                :administrative_zone_mnemonic_small,
                                :quantity_confirmed,
                                :confirmed_at,
                                :proof_reference
                            )
                            ON CONFLICT (disbursement_id) DO NOTHING
                            """
                        ),
                        {**item, "confirmed_at": now_utc},
                    )
                    confirmed_this_run += res.rowcount or 0
                await session.commit()

            confirmed_total = confirmed_before + confirmed_this_run
            remaining = max(0, planned_total - confirmed_total)
            pct = round((100.0 * confirmed_total) / planned_total, 1) if planned_total > 0 else 0.0
            ts_ist = _format_ist(now_utc)
            benefit_code = str(env_rows[0]["benefit_code_mnemonic"] or "")

            if req.dry_run:
                msg = (
                    f"Dry run: would confirm {len(to_insert)} kits for {cycle_target}. "
                    f"Current total: {confirmed_before} of {planned_total} kits ({pct} percent)."
                )
            else:
                msg = (
                    f"Confirmed {confirmed_this_run} kits this run for {cycle_target}. "
                    f"Total confirmed: {confirmed_total} of {planned_total} kits ({pct} percent)."
                )

            _logger.info(
                "Delivery confirmation %s for %s: this_run=%d total=%d planned=%d",
                "dry-run" if req.dry_run else "applied",
                cycle_target,
                len(to_insert) if req.dry_run else confirmed_this_run,
                confirmed_total,
                planned_total,
            )

            return ConfirmDeliveryResponse(
                cycle_code_mnemonic=cycle_target,
                benefit_code_mnemonic=benefit_code,
                dry_run=req.dry_run,
                planned_total=planned_total,
                confirmed_before=confirmed_before,
                confirmed_this_run=confirmed_this_run,
                would_confirm=len(to_insert) if req.dry_run else confirmed_this_run,
                confirmed_total=confirmed_total,
                remaining=remaining,
                percent_confirmed=pct,
                proof_prefix=req.proof_prefix,
                timestamp_ist=ts_ist,
                message=msg,
            )


class DeliveryConfirmationController(BaseController):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.service = DeliveryConfirmationService.get_component()
        self.router.tags += ["G2P Bridge Delivery Confirmation"]
        self.router.add_api_route(
            "/confirm_delivery",
            self.confirm_delivery,
            responses={200: {"model": ConfirmDeliveryResponse}},
            methods=["POST"],
        )

    async def confirm_delivery(
        self,
        request: ConfirmDeliveryRequest,
        x_agency_token: Optional[str] = Header(default=None, alias="X-Agency-Token"),
        authorization: Optional[str] = Header(default=None, alias="Authorization"),
    ) -> ConfirmDeliveryResponse:
        _verify_agency_token(x_agency_token, authorization)
        return await self.service.confirm_delivery(request)
