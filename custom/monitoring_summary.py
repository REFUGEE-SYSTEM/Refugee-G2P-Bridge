"""Read-only aggregate monitoring summary endpoint for G2P Bridge.

Exposes ``POST /get_disbursement_monitoring_summary`` using the same
JWTSignatureValidator authentication and G2P request/response envelope as
``/get_disbursement_envelope_status``, without modifying any vendor files.

Privacy: returns aggregate counts, statuses, timestamps, stage ages, attempt
counts, warehouse/agency names, and plain-language failure categories only.
Never includes beneficiary IDs, names, phones, emails, or account numbers.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import Depends
from openg2p_fastapi_common.context import dbengine
from openg2p_fastapi_common.controller import BaseController
from openg2p_fastapi_common.schemas import (
    G2PResponse,
    G2PResponseBody,
    G2PResponseHeader,
    G2PResponseStatus,
)
from openg2p_fastapi_common.service import BaseService
from openg2p_fastapi_partner_auth.jwt_signature_validator import JWTSignatureValidator
from openg2p_g2p_bridge_models.errors.codes import G2PBridgeErrorCodes
from openg2p_g2p_bridge_models.errors.exceptions import (
    DisbursementStatusException,
    RequestValidationException,
)
from openg2p_g2p_bridge_models.schemas import DisbursementEnvelopeStatusRequest
from openg2p_g2p_bridge_partner_api.config import Settings
from openg2p_g2p_bridge_partner_api.services import RequestValidation
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker
from typing_extensions import Annotated

_config = Settings.get_config()
_logger = logging.getLogger(_config.logging_default_logger_name)


class StageStateSummary(BaseModel):
    status: str
    timestamp: Optional[datetime] = None
    age_seconds: Optional[float] = None
    attempts: int = 0
    latest_error_code: Optional[str] = None


class BankResponseSummary(BaseModel):
    shipped_count: int = 0
    reconciled_with_statement_count: int = 0
    reconciled_with_statement_amount: float = 0.0
    reconciled_zero_quantity_count: int = 0
    reversed_count: int = 0
    statement_count: int = 0
    latest_statement_timestamp: Optional[datetime] = None
    latest_statement_age_seconds: Optional[float] = None


class CashStagesSummary(BaseModel):
    account_lookup: StageStateSummary
    funds_check: StageStateSummary
    funds_block: StageStateSummary
    dispatch: StageStateSummary
    bank_response: BankResponseSummary


class SparLookupSummary(BaseModel):
    entitled_total: int = 0
    entitled_resolved: int = 0
    entitled_unresolved: int = 0
    zero_quantity_total: int = 0
    zero_quantity_resolved: int = 0
    zero_quantity_unresolved: int = 0


class InKindAreaSummary(BaseModel):
    zone_large: str
    zone_small: str
    beneficiaries_count: int = 0
    total_quantity: float = 0.0
    warehouse_name: Optional[str] = None
    warehouse_notification_status: str
    warehouse_notification_attempts: int = 0
    agency_name: Optional[str] = None
    agency_notification_status: str
    agency_notification_attempts: int = 0


class InKindStagesSummary(BaseModel):
    geo_resolution: StageStateSummary
    warehouse_allocation: StageStateSummary
    agency_allocation: StageStateSummary
    areas: List[InKindAreaSummary] = []
    no_of_pods_received: int = 0
    pod_confirmed_at: Optional[datetime] = None


class DisbursementMonitoringSummaryPayload(BaseModel):
    disbursement_envelope_id: str
    benefit_type: str
    benefit_code_mnemonic: str
    measurement_unit: str
    total_disbursements_received: int = 0
    total_quantity_received: float = 0.0
    entitled_count: int = 0
    zero_quantity_count: int = 0
    cash_stages: Optional[CashStagesSummary] = None
    spar_lookup: Optional[SparLookupSummary] = None
    in_kind_stages: Optional[InKindStagesSummary] = None
    notification_log_count: int = 0
    failure_categories: Dict[str, int] = {}
    generated_at: datetime


class DisbursementMonitoringSummaryResponseBody(G2PResponseBody):
    response_payload: Optional[DisbursementMonitoringSummaryPayload] = None


class DisbursementMonitoringSummaryResponse(G2PResponse):
    response_body: DisbursementMonitoringSummaryResponseBody


def _compute_age_seconds(ts: Optional[datetime], now: datetime) -> Optional[float]:
    if ts is None:
        return None
    ts_utc = ts if ts.tzinfo is not None else ts.replace(tzinfo=timezone.utc)
    now_utc = now if now.tzinfo is not None else now.replace(tzinfo=timezone.utc)
    return max(0.0, round((now_utc - ts_utc).total_seconds(), 2))


def _extract_partner_name(attrs_raw: Optional[str], mnemonic: Optional[str]) -> Optional[str]:
    if attrs_raw:
        try:
            parsed = json.loads(attrs_raw)
            if isinstance(parsed, dict):
                for key in ("name", "warehouse_name", "agency_name", "display_name"):
                    val = parsed.get(key)
                    if isinstance(val, str) and val.strip():
                        return val.strip()
        except (ValueError, TypeError):
            pass
    return mnemonic.strip() if isinstance(mnemonic, str) and mnemonic.strip() else None


def _stage_summary(
    status: Optional[str],
    ts: Optional[datetime],
    fallback_ts: Optional[datetime],
    attempts: Optional[int],
    latest_error_code: Optional[str],
    now: datetime,
) -> StageStateSummary:
    effective_ts = ts or fallback_ts
    return StageStateSummary(
        status=status or "NOT_APPLICABLE",
        timestamp=effective_ts,
        age_seconds=_compute_age_seconds(effective_ts, now),
        attempts=int(attempts or 0),
        latest_error_code=latest_error_code,
    )


def build_monitoring_summary_payload(
    *,
    envelope: Dict[str, Any],
    envelope_control: Optional[Dict[str, Any]],
    batch_control: Optional[Dict[str, Any]],
    cash_status: Optional[Dict[str, Any]],
    disb_counts: Dict[str, Any],
    spar_counts: Dict[str, Any],
    recon_counts: Dict[str, Any],
    statement_info: Optional[Dict[str, Any]],
    error_recon_count: int,
    geo_rows: List[Dict[str, Any]],
    notification_log_count: int,
    now: Optional[datetime] = None,
    pods_received: int = 0,
    pod_confirmed_at: Optional[datetime] = None,
) -> DisbursementMonitoringSummaryPayload:
    """Build a PII-free monitoring summary payload from aggregate query results."""
    now_utc = now or datetime.now(timezone.utc)
    benefit_type = str(envelope.get("benefit_type") or "")
    is_cash = benefit_type.startswith("CASH")
    bc = batch_control or {}
    cs = cash_status or {}
    ec = envelope_control or {}

    entitled_count = int(disb_counts.get("entitled_count") or 0)
    zero_qty_count = int(disb_counts.get("zero_quantity_count") or 0)
    total_received = int(
        ec.get("number_of_disbursements_received")
        or (entitled_count + zero_qty_count)
    )
    total_qty = float(
        ec.get("total_disbursement_quantity_received")
        or disb_counts.get("total_quantity")
        or 0.0
    )

    failures: Dict[str, int] = {}
    cash_stages: Optional[CashStagesSummary] = None
    spar_lookup: Optional[SparLookupSummary] = None
    in_kind_stages: Optional[InKindStagesSummary] = None

    if is_cash:
        acct_lookup = _stage_summary(
            bc.get("fa_resolution_status"),
            bc.get("fa_resolution_timestamp"),
            bc.get("created_at"),
            bc.get("fa_resolution_attempts"),
            bc.get("fa_resolution_latest_error_code"),
            now_utc,
        )
        funds_check = _stage_summary(
            cs.get("funds_available_with_bank"),
            cs.get("funds_available_latest_timestamp"),
            cs.get("created_at") or bc.get("fa_resolution_timestamp"),
            cs.get("funds_available_attempts"),
            cs.get("funds_available_latest_error_code"),
            now_utc,
        )
        funds_block = _stage_summary(
            cs.get("funds_blocked_with_bank"),
            cs.get("funds_blocked_latest_timestamp"),
            cs.get("funds_available_latest_timestamp") or cs.get("created_at"),
            cs.get("funds_blocked_attempts"),
            cs.get("funds_blocked_latest_error_code"),
            now_utc,
        )
        dispatch = _stage_summary(
            bc.get("sponsor_bank_dispatch_status"),
            bc.get("sponsor_bank_dispatch_timestamp"),
            cs.get("funds_blocked_latest_timestamp") or cs.get("created_at"),
            bc.get("sponsor_bank_dispatch_attempts"),
            bc.get("sponsor_bank_dispatch_latest_error_code"),
            now_utc,
        )

        stmt_ts = (statement_info or {}).get("latest_statement_timestamp")
        bank_response = BankResponseSummary(
            shipped_count=int(cs.get("number_of_disbursements_shipped") or 0),
            reconciled_with_statement_count=int(
                recon_counts.get("reconciled_with_statement_count") or 0
            ),
            reconciled_with_statement_amount=float(
                recon_counts.get("reconciled_with_statement_amount") or 0.0
            ),
            reconciled_zero_quantity_count=int(
                recon_counts.get("reconciled_zero_quantity_count") or 0
            ),
            reversed_count=int(cs.get("number_of_disbursements_reversed") or 0),
            statement_count=int((statement_info or {}).get("statement_count") or 0),
            latest_statement_timestamp=stmt_ts,
            latest_statement_age_seconds=_compute_age_seconds(stmt_ts, now_utc),
        )
        cash_stages = CashStagesSummary(
            account_lookup=acct_lookup,
            funds_check=funds_check,
            funds_block=funds_block,
            dispatch=dispatch,
            bank_response=bank_response,
        )

        entitled_resolved = int(spar_counts.get("entitled_resolved") or 0)
        entitled_unresolved = max(0, entitled_count - entitled_resolved)
        zero_resolved = int(spar_counts.get("zero_quantity_resolved") or 0)
        zero_unresolved = max(0, zero_qty_count - zero_resolved)
        spar_lookup = SparLookupSummary(
            entitled_total=entitled_count,
            entitled_resolved=entitled_resolved,
            entitled_unresolved=entitled_unresolved,
            zero_quantity_total=zero_qty_count,
            zero_quantity_resolved=zero_resolved,
            zero_quantity_unresolved=zero_unresolved,
        )

        if entitled_unresolved > 0 and acct_lookup.status == "PROCESSED":
            failures["Missing registered bank account"] = entitled_unresolved
        if funds_check.latest_error_code or "FAIL" in funds_check.status.upper():
            failures["Funds check failed"] = failures.get("Funds check failed", 0) + 1
        if funds_block.latest_error_code or "FAIL" in funds_block.status.upper():
            failures["Funds block failed"] = failures.get("Funds block failed", 0) + 1
        if dispatch.latest_error_code or "FAIL" in dispatch.status.upper():
            failures["Bank dispatch failed"] = failures.get("Bank dispatch failed", 0) + 1
        if bank_response.reversed_count > 0:
            failures["Bank payment reversed"] = bank_response.reversed_count
        if error_recon_count > 0:
            failures["Statement reconciliation error"] = error_recon_count
    else:
        geo_stage = _stage_summary(
            bc.get("geo_resolution_status"),
            bc.get("geo_resolution_timestamp"),
            bc.get("created_at"),
            bc.get("geo_resolution_attempts"),
            bc.get("geo_resolution_latest_error_code"),
            now_utc,
        )
        wh_stage = _stage_summary(
            bc.get("warehouse_allocation_status"),
            bc.get("warehouse_allocation_timestamp"),
            bc.get("geo_resolution_timestamp") or bc.get("created_at"),
            bc.get("warehouse_allocation_attempts"),
            bc.get("warehouse_allocation_latest_error_code"),
            now_utc,
        )
        ag_stage = _stage_summary(
            bc.get("agency_allocation_status"),
            bc.get("agency_allocation_timestamp"),
            bc.get("warehouse_allocation_timestamp") or bc.get("created_at"),
            bc.get("agency_allocation_attempts"),
            bc.get("agency_allocation_latest_error_code"),
            now_utc,
        )
        areas: List[InKindAreaSummary] = []
        wh_fail = 0
        ag_fail = 0
        for row in geo_rows:
            wh_status = str(row.get("warehouse_notification_status") or "PENDING")
            ag_status = str(row.get("agency_notification_status") or "PENDING")
            if "FAIL" in wh_status.upper() or row.get("warehouse_notification_latest_error_code"):
                wh_fail += 1
            if "FAIL" in ag_status.upper() or row.get("agency_notification_latest_error_code"):
                ag_fail += 1
            areas.append(
                InKindAreaSummary(
                    zone_large=str(row.get("administrative_zone_mnemonic_large") or ""),
                    zone_small=str(row.get("administrative_zone_mnemonic_small") or ""),
                    beneficiaries_count=int(row.get("no_of_beneficiaries") or 0),
                    total_quantity=float(row.get("total_quantity") or 0.0),
                    warehouse_name=_extract_partner_name(
                        row.get("warehouse_additional_attributes"),
                        row.get("warehouse_mnemonic"),
                    ),
                    warehouse_notification_status=wh_status,
                    warehouse_notification_attempts=int(
                        row.get("warehouse_notification_attempts") or 0
                    ),
                    agency_name=_extract_partner_name(
                        row.get("agency_additional_attributes"),
                        row.get("agency_mnemonic"),
                    ),
                    agency_notification_status=ag_status,
                    agency_notification_attempts=int(
                        row.get("agency_notification_attempts") or 0
                    ),
                )
            )
        in_kind_stages = InKindStagesSummary(
            geo_resolution=geo_stage,
            warehouse_allocation=wh_stage,
            agency_allocation=ag_stage,
            areas=areas,
            no_of_pods_received=int(pods_received or 0),
            pod_confirmed_at=pod_confirmed_at,
        )
        if wh_fail > 0:
            failures["Warehouse notification failed"] = wh_fail
        if ag_fail > 0:
            failures["Agency notification failed"] = ag_fail

    return DisbursementMonitoringSummaryPayload(
        disbursement_envelope_id=str(envelope.get("id") or ""),
        benefit_type=benefit_type,
        benefit_code_mnemonic=str(envelope.get("benefit_code_mnemonic") or ""),
        measurement_unit=str(envelope.get("measurement_unit") or ""),
        total_disbursements_received=total_received,
        total_quantity_received=total_qty,
        entitled_count=entitled_count,
        zero_quantity_count=zero_qty_count,
        cash_stages=cash_stages,
        spar_lookup=spar_lookup,
        in_kind_stages=in_kind_stages,
        notification_log_count=int(notification_log_count or 0),
        failure_categories=failures,
        generated_at=now_utc,
    )


class MonitoringSummaryService(BaseService):
    async def get_monitoring_summary(
        self, request: DisbursementEnvelopeStatusRequest
    ) -> DisbursementMonitoringSummaryPayload:
        envelope_id = request.request_body.request_payload
        session_maker = async_sessionmaker(dbengine.get(), expire_on_commit=False)
        async with session_maker() as session:
            env_row = (
                await session.execute(
                    text(
                        """
                        SELECT id, benefit_type, benefit_code_mnemonic, measurement_unit
                        FROM disbursement_envelopes
                        WHERE id = :env_id
                        """
                    ),
                    {"env_id": envelope_id},
                )
            ).mappings().first()
            if not env_row:
                raise DisbursementStatusException(
                    code=G2PBridgeErrorCodes.DISBURSEMENT_ENVELOPE_NOT_FOUND,
                    message="Disbursement envelope not found",
                )

            ec_row = (
                await session.execute(
                    text(
                        """
                        SELECT number_of_disbursements_received, total_disbursement_quantity_received
                        FROM envelope_control
                        WHERE disbursement_envelope_id = :env_id
                        """
                    ),
                    {"env_id": envelope_id},
                )
            ).mappings().first()

            bc_row = (
                await session.execute(
                    text(
                        """
                        SELECT id,
                               fa_resolution_status, fa_resolution_timestamp,
                               fa_resolution_latest_error_code, fa_resolution_attempts,
                               sponsor_bank_dispatch_status, sponsor_bank_dispatch_timestamp,
                               sponsor_bank_dispatch_latest_error_code, sponsor_bank_dispatch_attempts,
                               geo_resolution_status, geo_resolution_timestamp,
                               geo_resolution_latest_error_code, geo_resolution_attempts,
                               warehouse_allocation_status, warehouse_allocation_timestamp,
                               warehouse_allocation_latest_error_code, warehouse_allocation_attempts,
                               agency_allocation_status, agency_allocation_timestamp,
                               agency_allocation_latest_error_code, agency_allocation_attempts,
                               created_at
                        FROM disbursement_batch_control
                        WHERE disbursement_envelope_id = :env_id
                        ORDER BY created_at DESC
                        LIMIT 1
                        """
                    ),
                    {"env_id": envelope_id},
                )
            ).mappings().first()

            cs_row = (
                await session.execute(
                    text(
                        """
                        SELECT funds_available_with_bank, funds_available_latest_timestamp,
                               funds_available_latest_error_code, funds_available_attempts,
                               funds_blocked_with_bank, funds_blocked_latest_timestamp,
                               funds_blocked_latest_error_code, funds_blocked_attempts,
                               number_of_disbursements_shipped,
                               number_of_disbursements_reconciled,
                               number_of_disbursements_reversed,
                               created_at
                        FROM envelope_batch_status_for_cash
                        WHERE disbursement_envelope_id = :env_id
                        """
                    ),
                    {"env_id": envelope_id},
                )
            ).mappings().first()

            disb_counts = (
                await session.execute(
                    text(
                        """
                        SELECT
                          COUNT(*) FILTER (WHERE disbursement_quantity > 0) AS entitled_count,
                          COUNT(*) FILTER (WHERE disbursement_quantity <= 0) AS zero_quantity_count,
                          COALESCE(SUM(disbursement_quantity), 0) AS total_quantity
                        FROM disbursements
                        WHERE disbursement_envelope_id = :env_id
                        """
                    ),
                    {"env_id": envelope_id},
                )
            ).mappings().first() or {}

            spar_counts = (
                await session.execute(
                    text(
                        """
                        SELECT
                          COUNT(*) FILTER (
                            WHERE d.disbursement_quantity > 0
                              AND (
                                COALESCE(fa.bank_account_number, '') <> ''
                                OR COALESCE(fa.mobile_number, '') <> ''
                                OR COALESCE(fa.mapper_resolved_fa, '') <> ''
                              )
                          ) AS entitled_resolved,
                          COUNT(*) FILTER (
                            WHERE d.disbursement_quantity <= 0
                              AND (
                                COALESCE(fa.bank_account_number, '') <> ''
                                OR COALESCE(fa.mobile_number, '') <> ''
                                OR COALESCE(fa.mapper_resolved_fa, '') <> ''
                              )
                          ) AS zero_quantity_resolved
                        FROM disbursements d
                        JOIN disbursement_resolution_financial_address fa
                          ON fa.disbursement_id = d.id
                        WHERE d.disbursement_envelope_id = :env_id
                        """
                    ),
                    {"env_id": envelope_id},
                )
            ).mappings().first() or {}

            recon_counts = (
                await session.execute(
                    text(
                        """
                        SELECT
                          COUNT(*) FILTER (
                            WHERE r.remittance_statement_id IS NOT NULL
                              AND d.disbursement_quantity > 0
                          ) AS reconciled_with_statement_count,
                          COALESCE(SUM(d.disbursement_quantity) FILTER (
                            WHERE r.remittance_statement_id IS NOT NULL
                              AND d.disbursement_quantity > 0
                          ), 0) AS reconciled_with_statement_amount,
                          COUNT(*) FILTER (
                            WHERE r.remittance_statement_id IS NULL
                              OR d.disbursement_quantity <= 0
                          ) AS reconciled_zero_quantity_count
                        FROM disbursement_recons r
                        JOIN disbursements d ON d.id = r.disbursement_id
                        WHERE r.disbursement_envelope_id = :env_id
                        """
                    ),
                    {"env_id": envelope_id},
                )
            ).mappings().first() or {}

            stmt_info = (
                await session.execute(
                    text(
                        """
                        SELECT
                          COUNT(DISTINCT r.remittance_statement_id) AS statement_count,
                          MAX(s.statement_upload_timestamp) AS latest_statement_timestamp
                        FROM disbursement_recons r
                        JOIN account_statements s ON s.statement_id = r.remittance_statement_id
                        WHERE r.disbursement_envelope_id = :env_id
                          AND r.remittance_statement_id IS NOT NULL
                        """
                    ),
                    {"env_id": envelope_id},
                )
            ).mappings().first()

            err_recon = (
                await session.execute(
                    text(
                        """
                        SELECT COUNT(*) AS cnt
                        FROM disbursement_error_recons er
                        JOIN account_statements s ON s.statement_id = er.statement_id
                        WHERE er.statement_id IN (
                          SELECT DISTINCT remittance_statement_id
                          FROM disbursement_recons
                          WHERE disbursement_envelope_id = :env_id
                            AND remittance_statement_id IS NOT NULL
                        )
                        """
                    ),
                    {"env_id": envelope_id},
                )
            ).scalar() or 0

            geo_rows = [
                dict(r)
                for r in (
                    await session.execute(
                        text(
                            """
                            SELECT administrative_zone_mnemonic_large,
                                   administrative_zone_mnemonic_small,
                                   no_of_beneficiaries,
                                   total_quantity,
                                   warehouse_mnemonic,
                                   warehouse_additional_attributes,
                                   warehouse_notification_status,
                                   warehouse_notification_attempts,
                                   warehouse_notification_latest_error_code,
                                   agency_mnemonic,
                                   agency_additional_attributes,
                                   agency_notification_status,
                                   agency_notification_attempts,
                                   agency_notification_latest_error_code
                            FROM disbursement_batch_control_geo
                            WHERE disbursement_envelope_id = :env_id
                            ORDER BY administrative_zone_mnemonic_large, administrative_zone_mnemonic_small
                            """
                        ),
                        {"env_id": envelope_id},
                    )
                ).mappings().all()
            ]

            notif_count = (
                await session.execute(
                    text(
                        """
                        SELECT COUNT(*) AS cnt
                        FROM notification_logs
                        WHERE payload LIKE :env_pat
                        """
                    ),
                    {"env_pat": f"%{envelope_id}%"},
                )
            ).scalar() or 0

            pods_received = 0
            pod_confirmed_at = None
            if str(env_row.get("benefit_type") or "").upper() == "COMMODITY":
                try:
                    pod_row = (
                        await session.execute(
                            text(
                                """
                                SELECT COUNT(*) AS cnt, MAX(confirmed_at) AS latest_ts
                                FROM delivery_confirmations
                                WHERE disbursement_envelope_id = :env_id
                                """
                            ),
                            {"env_id": envelope_id},
                        )
                    ).mappings().first()
                    if pod_row:
                        pods_received = int(pod_row["cnt"] or 0)
                        pod_confirmed_at = pod_row["latest_ts"]
                except Exception:
                    pods_received = 0
                    pod_confirmed_at = None

            return build_monitoring_summary_payload(
                envelope=dict(env_row),
                envelope_control=dict(ec_row) if ec_row else None,
                batch_control=dict(bc_row) if bc_row else None,
                cash_status=dict(cs_row) if cs_row else None,
                disb_counts=dict(disb_counts),
                spar_counts=dict(spar_counts),
                recon_counts=dict(recon_counts),
                statement_info=dict(stmt_info) if stmt_info else None,
                error_recon_count=int(err_recon),
                geo_rows=geo_rows,
                notification_log_count=int(notif_count),
                pods_received=pods_received,
                pod_confirmed_at=pod_confirmed_at,
            )

    def construct_success_response(
        self,
        request: DisbursementEnvelopeStatusRequest,
        payload: DisbursementMonitoringSummaryPayload,
    ) -> DisbursementMonitoringSummaryResponse:
        return DisbursementMonitoringSummaryResponse(
            response_header=G2PResponseHeader(
                request_id=request.request_header.request_id,
                response_status=G2PResponseStatus.SUCCESS,
                response_error_code="",
                response_error_message="",
                response_timestamp=datetime.now(timezone.utc),
            ),
            response_body=DisbursementMonitoringSummaryResponseBody(
                response_payload=payload
            ),
        )

    def construct_error_response(
        self,
        request: DisbursementEnvelopeStatusRequest,
        error_code: str,
    ) -> DisbursementMonitoringSummaryResponse:
        return DisbursementMonitoringSummaryResponse(
            response_header=G2PResponseHeader(
                request_id=request.request_header.request_id,
                response_status=G2PResponseStatus.ERROR,
                response_error_code=error_code,
                response_error_message="",
                response_timestamp=datetime.now(timezone.utc),
            ),
            response_body=DisbursementMonitoringSummaryResponseBody(
                response_payload=None
            ),
        )


class MonitoringSummaryController(BaseController):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.monitoring_service = MonitoringSummaryService.get_component()
        self.router.tags += ["G2P Bridge Disbursement Monitoring Summary"]
        self.router.add_api_route(
            "/get_disbursement_monitoring_summary",
            self.get_disbursement_monitoring_summary,
            responses={200: {"model": DisbursementMonitoringSummaryResponse}},
            methods=["POST"],
        )

    async def get_disbursement_monitoring_summary(
        self,
        request: DisbursementEnvelopeStatusRequest,
        is_signature_valid: Annotated[bool, Depends(JWTSignatureValidator())],
    ) -> DisbursementMonitoringSummaryResponse:
        _logger.info("Getting disbursement monitoring summary payload")
        try:
            RequestValidation.get_component().validate_signature(is_signature_valid)
            RequestValidation.get_component().validate_request(request)
            payload = await self.monitoring_service.get_monitoring_summary(request)
            return self.monitoring_service.construct_success_response(request, payload)
        except RequestValidationException as e:
            _logger.error("Error validating monitoring summary request")
            return self.monitoring_service.construct_error_response(request, e.code)
        except DisbursementStatusException as e:
            _logger.error(f"Error getting disbursement monitoring summary: {e}")
            return self.monitoring_service.construct_error_response(request, e.code)
