"""Unit tests for custom/delivery_confirmation.py and monitoring_summary POD fields."""

import asyncio
import os
import sys
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

# Install openg2p stubs when running outside the Bridge container
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "custom"))
from tests.test_monitoring_summary import _install_openg2p_stubs  # noqa: E402

_install_openg2p_stubs()

from fastapi import HTTPException  # noqa: E402
from delivery_confirmation import (  # noqa: E402
    ConfirmDeliveryRequest,
    DeliveryConfirmationService,
    _verify_agency_token,
    compute_confirmation_plan,
)
from monitoring_summary import build_monitoring_summary_payload  # noqa: E402


class TestDeliveryConfirmation(unittest.TestCase):
    def _sample_rows(self, n=17):
        return [
            {
                "disbursement_id": f"disb-{i:03d}",
                "disbursement_envelope_id": "env-ik-7",
                "disbursement_quantity": 1.0,
                "agency_id": "AG-1",
                "agency_mnemonic": "AG_UNHCR_UG_001",
                "administrative_zone_mnemonic_small": "NAKIVALE",
            }
            for i in range(1, n + 1)
        ]

    def test_token_auth_rejects_missing_or_wrong_token(self):
        old = os.environ.get("BRIDGE_AGENCY_DEMO_TOKEN")
        try:
            os.environ["BRIDGE_AGENCY_DEMO_TOKEN"] = "unit-test-token-value"
            with self.assertRaises(HTTPException) as ctx1:
                _verify_agency_token(None, None)
            self.assertEqual(ctx1.exception.status_code, 401)

            with self.assertRaises(HTTPException) as ctx2:
                _verify_agency_token("wrong-token", None)
            self.assertEqual(ctx2.exception.status_code, 401)

            # Valid X-Agency-Token and Bearer header both succeed
            _verify_agency_token("unit-test-token-value", None)
            _verify_agency_token(None, "Bearer unit-test-token-value")
        finally:
            if old is None:
                os.environ.pop("BRIDGE_AGENCY_DEMO_TOKEN", None)
            else:
                os.environ["BRIDGE_AGENCY_DEMO_TOKEN"] = old

    def test_partial_idempotent_and_cap_at_planned(self):
        rows = self._sample_rows(17)
        already = set()
        refs = set()

        # Confirm 12 of 17
        p1 = compute_confirmation_plan(
            rows, already, refs, cycle_code_mnemonic="Disbursement Cycle 7", count=12, confirm_all=False
        )
        self.assertEqual(p1["planned_total"], 17)
        self.assertEqual(p1["confirmed_before"], 0)
        self.assertEqual(len(p1["selected"]), 12)
        self.assertEqual(p1["remaining_after"], 5)
        self.assertEqual(p1["selected"][0]["proof_reference"], "DEMO-POD-7-001")
        self.assertEqual(p1["selected"][11]["proof_reference"], "DEMO-POD-7-012")

        # Mark those 12 as confirmed, then ask for 20 -> must stop at remaining 5 (17 total)
        already.update(r["disbursement_id"] for r in p1["selected"])
        p2 = compute_confirmation_plan(
            rows, already, refs, cycle_code_mnemonic="Disbursement Cycle 7", count=20, confirm_all=False
        )
        self.assertEqual(p2["confirmed_before"], 12)
        self.assertEqual(len(p2["selected"]), 5)
        self.assertEqual(p2["remaining_after"], 0)
        self.assertEqual(p2["selected"][0]["proof_reference"], "DEMO-POD-7-013")

        # Running again with all 17 confirmed selects 0 (idempotent)
        already.update(r["disbursement_id"] for r in p2["selected"])
        p3 = compute_confirmation_plan(
            rows, already, refs, cycle_code_mnemonic="Disbursement Cycle 7", count=None, confirm_all=True
        )
        self.assertEqual(p3["confirmed_before"], 17)
        self.assertEqual(len(p3["selected"]), 0)
        self.assertEqual(p3["remaining_after"], 0)

    def test_monitoring_summary_pods_and_cash_regression(self):
        now = datetime(2026, 12, 9, 5, 30, tzinfo=timezone.utc)
        # In-kind summary carries no_of_pods_received & pod_confirmed_at
        ik = build_monitoring_summary_payload(
            envelope={"id": "env-ik-7", "benefit_type": "COMMODITY", "benefit_code_mnemonic": "MATERNAL_KIT", "measurement_unit": "kits"},
            envelope_control={"number_of_disbursements_received": 48, "total_disbursement_quantity_received": 17},
            batch_control={"geo_resolution_status": "PROCESSED", "warehouse_allocation_status": "PROCESSED", "agency_allocation_status": "PROCESSED"},
            cash_status=None,
            disb_counts={"entitled_count": 17, "zero_quantity_count": 31, "total_quantity": 17},
            spar_counts={},
            recon_counts={},
            statement_info=None,
            error_recon_count=0,
            geo_rows=[],
            notification_log_count=0,
            now=now,
            pods_received=12,
            pod_confirmed_at=now,
        )
        self.assertEqual(ik.in_kind_stages.no_of_pods_received, 12)
        self.assertEqual(ik.in_kind_stages.pod_confirmed_at, now)

        # Cash cycle regression: in_kind_stages stays None, cash_stages unchanged
        cash = build_monitoring_summary_payload(
            envelope={"id": "env-cash-2", "benefit_type": "CASH_DIGITAL", "benefit_code_mnemonic": "CASH_UGX", "measurement_unit": "UGX"},
            envelope_control={"number_of_disbursements_received": 73, "total_disbursement_quantity_received": 22000},
            batch_control={"fa_resolution_status": "PROCESSED"},
            cash_status={"funds_available_with_bank": "PROCESSED", "funds_blocked_with_bank": "PROCESSED", "number_of_disbursements_shipped": 11},
            disb_counts={"entitled_count": 22, "zero_quantity_count": 51, "total_quantity": 22000},
            spar_counts={"entitled_resolved": 11, "entitled_unresolved": 11},
            recon_counts={"reconciled_with_statement_count": 11, "reconciled_with_statement_amount": 11000},
            statement_info={"statement_count": 1},
            error_recon_count=0,
            geo_rows=[],
            notification_log_count=0,
            now=now,
        )
        self.assertIsNone(cash.in_kind_stages)
        self.assertEqual(cash.cash_stages.bank_response.reconciled_with_statement_count, 11)

    def test_confirmation_plan_no_pii_and_ist_timestamp(self):
        """Confirmation plan only returns aggregate counts and DEMO-POD refs without PII."""
        rows = self._sample_rows(17)
        plan = compute_confirmation_plan(
            rows,
            set(),
            set(),
            cycle_code_mnemonic="Disbursement Cycle 7",
            count=5,
            confirm_all=False,
        )
        self.assertEqual(plan["planned_total"], 17)
        self.assertEqual(len(plan["selected"]), 5)
        self.assertEqual(plan["remaining_after"], 12)
        for item in plan["selected"]:
            self.assertTrue(item["proof_reference"].startswith("DEMO-POD-7-"))
            self.assertNotIn("beneficiary_name", item)
            self.assertNotIn("phone", item)
            self.assertNotIn("email", item)

    def test_confirm_delivery_filters_commodity_and_uses_batch_control(self):
        """Cycle number shared by cash & in-kind selects COMMODITY, calls dbengine.get(), and queries disbursement_batch_control."""
        executed_sqls = []
        executed_params = []

        class _FakeResult:
            def __init__(self, rows):
                self._rows = rows

            def mappings(self):
                return self

            def all(self):
                return self._rows

        class _FakeSession:
            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return False

            async def execute(self, stmt, params=None):
                sql = str(stmt)
                executed_sqls.append(sql)
                executed_params.append(params or {})
                if "FROM disbursement_envelopes" in sql:
                    return _FakeResult([
                        {
                            "id": "env-cash-7",
                            "benefit_program_mnemonic": "CASH_PROG",
                            "benefit_code_mnemonic": "UGX_CASH",
                            "benefit_type": "CASH_DIGITAL",
                            "cycle_code_mnemonic": "Disbursement Cycle 7",
                            "total_disbursement_quantity": 22000,
                        },
                        {
                            "id": "env-ik-7",
                            "benefit_program_mnemonic": "RWCNSP",
                            "benefit_code_mnemonic": "MATERNAL_KIT",
                            "benefit_type": "COMMODITY",
                            "cycle_code_mnemonic": "Disbursement Cycle 7",
                            "total_disbursement_quantity": 17,
                        },
                    ])
                if "FROM disbursement_batch_control" in sql:
                    return _FakeResult([
                        {"disbursement_envelope_id": "env-ik-7", "agency_allocation_status": "PROCESSED"}
                    ])
                if "FROM disbursements d" in sql:
                    return _FakeResult([
                        {
                            "disbursement_id": f"disb-{i:03d}",
                            "disbursement_envelope_id": "env-ik-7",
                            "disbursement_quantity": 1.0,
                            "agency_id": "AG-1",
                            "agency_mnemonic": "AG_UNHCR_UG_001",
                            "administrative_zone_mnemonic_small": "RHINO_CAMP",
                        }
                        for i in range(1, 18)
                    ])
                if "FROM delivery_confirmations" in sql:
                    return _FakeResult([])
                return _FakeResult([])

        class _FakeEngine:
            pass

        svc = DeliveryConfirmationService()
        get_calls = []

        def _fake_dbengine_get(*args):
            get_calls.append(args)
            return _FakeEngine()

        with patch("delivery_confirmation.dbengine.get", side_effect=_fake_dbengine_get), \
             patch("delivery_confirmation.async_sessionmaker", return_value=lambda: _FakeSession()):
            resp = asyncio.run(
                svc.confirm_delivery(ConfirmDeliveryRequest(cycle_number=7, count=5, dry_run=True))
            )

        self.assertEqual(get_calls, [()])  # dbengine.get() called with no positional args
        self.assertEqual(resp.benefit_code_mnemonic, "MATERNAL_KIT")
        self.assertEqual(resp.planned_total, 17)
        self.assertEqual(resp.would_confirm, 5)
        self.assertTrue(any("FROM disbursement_batch_control" in s for s in executed_sqls))
        self.assertFalse(any("FROM envelope_control" in s for s in executed_sqls))
        batch_params = [p for s, p in zip(executed_sqls, executed_params) if "FROM disbursement_batch_control" in s][0]
        self.assertEqual(batch_params["env_ids"], ["env-ik-7"])

    def test_confirm_delivery_refuses_cash_only_cycle(self):
        """Cash-only cycle raises HTTP 400."""
        class _FakeResult:
            def __init__(self, rows):
                self._rows = rows

            def mappings(self):
                return self

            def all(self):
                return self._rows

        class _FakeSession:
            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return False

            async def execute(self, stmt, params=None):
                if "FROM disbursement_envelopes" in str(stmt):
                    return _FakeResult([
                        {
                            "id": "env-cash-1",
                            "benefit_program_mnemonic": "CASH_PROG",
                            "benefit_code_mnemonic": "UGX_CASH",
                            "benefit_type": "CASH_DIGITAL",
                            "cycle_code_mnemonic": "Disbursement Cycle 1",
                            "total_disbursement_quantity": 22000,
                        }
                    ])
                return _FakeResult([])

        svc = DeliveryConfirmationService()
        with patch("delivery_confirmation.dbengine.get", return_value=object()), \
             patch("delivery_confirmation.async_sessionmaker", return_value=lambda: _FakeSession()):
            with self.assertRaises(HTTPException) as ctx:
                asyncio.run(svc.confirm_delivery(ConfirmDeliveryRequest(cycle_number=1, count=5, dry_run=True)))
            self.assertEqual(ctx.exception.status_code, 400)

    def test_ensure_delivery_confirmations_table_idempotent_no_drop_no_grant(self):
        """Startup table helper runs CREATE TABLE IF NOT EXISTS without DROP or GRANT."""
        from delivery_confirmation import ensure_delivery_confirmations_table

        executed = []

        class _FakeConn:
            async def execute(self, stmt):
                executed.append(str(stmt))

        class _FakeBegin:
            async def __aenter__(self):
                return _FakeConn()

            async def __aexit__(self, exc_type, exc, tb):
                return False

        class _FakeEngine:
            def begin(self):
                return _FakeBegin()

        asyncio.run(ensure_delivery_confirmations_table(engine=_FakeEngine()))
        self.assertGreaterEqual(len(executed), 3)
        joined = "\n".join(executed).upper()
        self.assertIn("CREATE TABLE IF NOT EXISTS DELIVERY_CONFIRMATIONS", joined)
        self.assertNotIn("DROP", joined)
        self.assertNotIn("GRANT", joined)
        self.assertNotIn("REVOKE", joined)


if __name__ == "__main__":
    unittest.main()
