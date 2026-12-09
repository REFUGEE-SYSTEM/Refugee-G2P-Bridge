"""Unit tests for custom/monitoring_summary.py (no live DB or vendor edits required)."""

import json
import os
import sys
import types
import unittest
from datetime import datetime, timedelta, timezone

CUSTOM_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "custom"))
if CUSTOM_DIR not in sys.path:
    sys.path.insert(0, CUSTOM_DIR)


def _install_openg2p_stubs() -> None:
    """Provide lightweight stubs for openg2p_* packages when running on host Python."""
    if "openg2p_fastapi_common" in sys.modules:
        return

    from pydantic import BaseModel

    def _pkg(name: str) -> types.ModuleType:
        mod = types.ModuleType(name)
        sys.modules[name] = mod
        return mod

    try:
        import fastapi  # noqa: F401
    except ImportError:
        _pkg("fastapi").Depends = lambda x=None: x

    fc = _pkg("openg2p_fastapi_common")
    fc_ctx = _pkg("openg2p_fastapi_common.context")
    fc_ctx.dbengine = types.SimpleNamespace(get=lambda: None)
    fc_ctrl = _pkg("openg2p_fastapi_common.controller")
    fc_ctrl.BaseController = type("BaseController", (), {"__init__": lambda self, **kw: None})
    fc_sch = _pkg("openg2p_fastapi_common.schemas")

    class _G2PResponseHeader(BaseModel):
        request_id: str = ""
        response_status: str = ""
        response_error_code: str = ""
        response_error_message: str = ""
        response_timestamp: datetime = datetime.now(timezone.utc)

    class _G2PResponseBody(BaseModel):
        pass

    class _G2PResponse(BaseModel):
        response_header: _G2PResponseHeader
        response_body: _G2PResponseBody

    fc_sch.G2PResponse = _G2PResponse
    fc_sch.G2PResponseBody = _G2PResponseBody
    fc_sch.G2PResponseHeader = _G2PResponseHeader
    fc_sch.G2PResponseStatus = types.SimpleNamespace(SUCCESS="succ", ERROR="err")
    fc_svc = _pkg("openg2p_fastapi_common.service")
    fc_svc.BaseService = type("BaseService", (), {})

    fpa = _pkg("openg2p_fastapi_partner_auth")
    fpa_jwt = _pkg("openg2p_fastapi_partner_auth.jwt_signature_validator")
    fpa_jwt.JWTSignatureValidator = type("JWTSignatureValidator", (), {})

    bm = _pkg("openg2p_g2p_bridge_models")
    bm_err = _pkg("openg2p_g2p_bridge_models.errors")
    bm_codes = _pkg("openg2p_g2p_bridge_models.errors.codes")
    bm_codes.G2PBridgeErrorCodes = types.SimpleNamespace(DISBURSEMENT_ENVELOPE_NOT_FOUND="ERR")
    bm_exc = _pkg("openg2p_g2p_bridge_models.errors.exceptions")
    bm_exc.DisbursementStatusException = Exception
    bm_exc.RequestValidationException = Exception
    bm_sch = _pkg("openg2p_g2p_bridge_models.schemas")
    bm_sch.DisbursementEnvelopeStatusRequest = BaseModel

    pa = _pkg("openg2p_g2p_bridge_partner_api")
    pa_cfg = _pkg("openg2p_g2p_bridge_partner_api.config")
    pa_cfg.Settings = types.SimpleNamespace(
        get_config=lambda: types.SimpleNamespace(logging_default_logger_name="test")
    )
    pa_svc = _pkg("openg2p_g2p_bridge_partner_api.services")
    pa_svc.RequestValidation = type("RequestValidation", (), {})


_install_openg2p_stubs()

import monitoring_summary as ms  # noqa: E402


class TestMonitoringSummaryPayload(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 7, 6, 50, 0, tzinfo=timezone.utc)

    def test_healthy_cash_cycle_separates_statement_and_zero_qty(self):
        payload = ms.build_monitoring_summary_payload(
            envelope={
                "id": "691afb91-f96b-441e-afb9-0b039116c599",
                "benefit_type": "CASH_DIGITAL",
                "benefit_code_mnemonic": "UGX",
                "measurement_unit": "UGX",
            },
            envelope_control={
                "number_of_disbursements_received": 73,
                "total_disbursement_quantity_received": 22000.0,
            },
            batch_control={
                "fa_resolution_status": "PROCESSED",
                "fa_resolution_timestamp": self.now - timedelta(minutes=40),
                "fa_resolution_attempts": 1,
                "sponsor_bank_dispatch_status": "PROCESSED",
                "sponsor_bank_dispatch_timestamp": self.now - timedelta(minutes=2),
                "sponsor_bank_dispatch_attempts": 1,
                "created_at": self.now - timedelta(minutes=45),
            },
            cash_status={
                "funds_available_with_bank": "FUNDS_AVAILABLE",
                "funds_available_latest_timestamp": self.now - timedelta(minutes=3),
                "funds_available_attempts": 1,
                "funds_blocked_with_bank": "FUNDS_BLOCK_SUCCESS",
                "funds_blocked_latest_timestamp": self.now - timedelta(minutes=2, seconds=30),
                "funds_blocked_attempts": 1,
                "number_of_disbursements_shipped": 11,
                "number_of_disbursements_reconciled": 20,
                "number_of_disbursements_reversed": 0,
            },
            disb_counts={"entitled_count": 22, "zero_quantity_count": 51, "total_quantity": 22000.0},
            spar_counts={"entitled_resolved": 11, "zero_quantity_resolved": 9},
            recon_counts={
                "reconciled_with_statement_count": 11,
                "reconciled_with_statement_amount": 11000.0,
                "reconciled_zero_quantity_count": 9,
            },
            statement_info={
                "statement_count": 1,
                "latest_statement_timestamp": self.now - timedelta(minutes=2),
            },
            error_recon_count=0,
            geo_rows=[],
            notification_log_count=0,
            now=self.now,
        )

        self.assertEqual(payload.entitled_count, 22)
        self.assertEqual(payload.zero_quantity_count, 51)
        self.assertEqual(payload.spar_lookup.entitled_resolved, 11)
        self.assertEqual(payload.spar_lookup.entitled_unresolved, 11)
        self.assertEqual(payload.cash_stages.bank_response.reconciled_with_statement_count, 11)
        self.assertEqual(payload.cash_stages.bank_response.reconciled_with_statement_amount, 11000.0)
        self.assertEqual(payload.cash_stages.bank_response.reconciled_zero_quantity_count, 9)
        self.assertEqual(payload.failure_categories.get("Missing registered bank account"), 11)

        dumped = json.dumps(payload.model_dump(mode="json"))
        for forbidden in ("beneficiary_id", "bank_account_number", "mobile_number", "email_address"):
            self.assertNotIn(forbidden, dumped)

    def test_stuck_cash_cycle_reports_age_and_zero_attempts(self):
        payload = ms.build_monitoring_summary_payload(
            envelope={
                "id": "691afb91-stuck",
                "benefit_type": "CASH_DIGITAL",
                "benefit_code_mnemonic": "UGX",
                "measurement_unit": "UGX",
            },
            envelope_control={
                "number_of_disbursements_received": 73,
                "total_disbursement_quantity_received": 22000.0,
            },
            batch_control={
                "fa_resolution_status": "PROCESSED",
                "fa_resolution_timestamp": self.now - timedelta(minutes=31),
                "fa_resolution_attempts": 1,
                "sponsor_bank_dispatch_status": "PENDING",
                "sponsor_bank_dispatch_attempts": 0,
                "created_at": self.now - timedelta(minutes=35),
            },
            cash_status={
                "funds_available_with_bank": "CHECK_IN_PROGRESS",
                "funds_available_latest_timestamp": None,
                "funds_available_attempts": 0,
                "funds_blocked_with_bank": "PENDING_BLOCK",
                "funds_blocked_attempts": 0,
                "created_at": self.now - timedelta(minutes=30),
            },
            disb_counts={"entitled_count": 22, "zero_quantity_count": 51, "total_quantity": 22000.0},
            spar_counts={"entitled_resolved": 11, "zero_quantity_resolved": 9},
            recon_counts={
                "reconciled_with_statement_count": 0,
                "reconciled_with_statement_amount": 0.0,
                "reconciled_zero_quantity_count": 0,
            },
            statement_info=None,
            error_recon_count=0,
            geo_rows=[],
            notification_log_count=0,
            now=self.now,
        )

        fc = payload.cash_stages.funds_check
        self.assertEqual(fc.status, "CHECK_IN_PROGRESS")
        self.assertEqual(fc.attempts, 0)
        self.assertGreaterEqual(fc.age_seconds, 1800.0)

    def test_in_kind_cycle_includes_warehouse_and_agency_names(self):
        payload = ms.build_monitoring_summary_payload(
            envelope={
                "id": "8d8a12f5-inkind",
                "benefit_type": "COMMODITY",
                "benefit_code_mnemonic": "RICE_KG",
                "measurement_unit": "KG",
            },
            envelope_control={
                "number_of_disbursements_received": 48,
                "total_disbursement_quantity_received": 600.0,
            },
            batch_control={
                "geo_resolution_status": "PROCESSED",
                "geo_resolution_timestamp": self.now - timedelta(minutes=10),
                "geo_resolution_attempts": 1,
                "warehouse_allocation_status": "PROCESSED",
                "warehouse_allocation_timestamp": self.now - timedelta(minutes=9),
                "warehouse_allocation_attempts": 1,
                "agency_allocation_status": "PROCESSED",
                "agency_allocation_timestamp": self.now - timedelta(minutes=8),
                "agency_allocation_attempts": 1,
                "created_at": self.now - timedelta(minutes=11),
            },
            cash_status=None,
            disb_counts={"entitled_count": 48, "zero_quantity_count": 0, "total_quantity": 600.0},
            spar_counts={},
            recon_counts={},
            statement_info=None,
            error_recon_count=0,
            geo_rows=[
                {
                    "administrative_zone_mnemonic_large": "Madi-Okollo",
                    "administrative_zone_mnemonic_small": "Rhino Camp",
                    "no_of_beneficiaries": 48,
                    "total_quantity": 600.0,
                    "warehouse_mnemonic": "WH_RHINO",
                    "warehouse_additional_attributes": json.dumps({"name": "Rhino Camp Central Store"}),
                    "warehouse_notification_status": "PROCESSED",
                    "warehouse_notification_attempts": 1,
                    "agency_mnemonic": "AG_WFP_UG",
                    "agency_additional_attributes": json.dumps({"name": "World Food Programme Uganda"}),
                    "agency_notification_status": "PROCESSED",
                    "agency_notification_attempts": 1,
                }
            ],
            notification_log_count=2,
            now=self.now,
        )

        self.assertIsNone(payload.cash_stages)
        self.assertIsNotNone(payload.in_kind_stages)
        self.assertEqual(len(payload.in_kind_stages.areas), 1)
        area = payload.in_kind_stages.areas[0]
        self.assertEqual(area.warehouse_name, "Rhino Camp Central Store")
        self.assertEqual(area.agency_name, "World Food Programme Uganda")
        self.assertEqual(payload.notification_log_count, 2)


if __name__ == "__main__":
    unittest.main()
