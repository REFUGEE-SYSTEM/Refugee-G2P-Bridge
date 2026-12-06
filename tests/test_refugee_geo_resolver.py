import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# Provide a lightweight stub for openg2p_g2p_bridge_geo_resolver when running outside the container
if "openg2p_g2p_bridge_geo_resolver" not in sys.modules:
    pkg = types.ModuleType("openg2p_g2p_bridge_geo_resolver")
    iface_pkg = types.ModuleType("openg2p_g2p_bridge_geo_resolver.interface")
    iface_mod = types.ModuleType("openg2p_g2p_bridge_geo_resolver.interface.geo_resolver_interface")

    class _GeoResolver:
        def __init__(self, name: str = "", **kwargs):
            self.name = name

    iface_mod.GeoResolver = _GeoResolver
    iface_pkg.geo_resolver_interface = iface_mod
    pkg.interface = iface_pkg
    sys.modules["openg2p_g2p_bridge_geo_resolver"] = pkg
    sys.modules["openg2p_g2p_bridge_geo_resolver.interface"] = iface_pkg
    sys.modules["openg2p_g2p_bridge_geo_resolver.interface.geo_resolver_interface"] = iface_mod

try:
    from custom.refugee_geo_resolver.resolver import RefugeeGeoResolverImpl  # noqa: E402
except ModuleNotFoundError:
    from refugee_geo_resolver.resolver import RefugeeGeoResolverImpl  # noqa: E402


class _FakeResult:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return self._rows


class _FakeSession:
    def __init__(self, rows):
        self._rows = rows

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def execute(self, *args, **kwargs):
        return _FakeResult(self._rows)


PBMS_AREAS = [
    SimpleNamespace(id=1, area_mnemonic="NAKIVALE", administrative_area_large_id=1, administrative_area_large_mnemonic="Western"),
    SimpleNamespace(id=2, area_mnemonic="KYAKA_II", administrative_area_large_id=1, administrative_area_large_mnemonic="Western"),
    SimpleNamespace(id=3, area_mnemonic="BIDI_BIDI", administrative_area_large_id=2, administrative_area_large_mnemonic="Northern"),
    SimpleNamespace(id=4, area_mnemonic="RHINO_CAMP", administrative_area_large_id=2, administrative_area_large_mnemonic="Northern"),
    SimpleNamespace(id=5, area_mnemonic="RWAMWANJA", administrative_area_large_id=1, administrative_area_large_mnemonic="Western"),
    SimpleNamespace(id=6, area_mnemonic="KYANGWALI", administrative_area_large_id=1, administrative_area_large_mnemonic="Western"),
    SimpleNamespace(id=7, area_mnemonic="IMVEPI", administrative_area_large_id=2, administrative_area_large_mnemonic="Northern"),
    SimpleNamespace(id=8, area_mnemonic="PALABEK", administrative_area_large_id=2, administrative_area_large_mnemonic="Northern"),
    SimpleNamespace(id=9, area_mnemonic="ADJUMANI", administrative_area_large_id=2, administrative_area_large_mnemonic="Northern"),
    SimpleNamespace(id=10, area_mnemonic="KIRYANDONGO", administrative_area_large_id=1, administrative_area_large_mnemonic="Western"),
    SimpleNamespace(id=11, area_mnemonic="KAMPALA", administrative_area_large_id=3, administrative_area_large_mnemonic="Central"),
]


class RefugeeGeoResolverTests(unittest.TestCase):
    def _make_resolver(self, reg_rows):
        return RefugeeGeoResolverImpl(
            name="refugees",
            registry_session_factory=lambda: _FakeSession(reg_rows),
            pbms_session_factory=lambda: _FakeSession(PBMS_AREAS),
        )

    def test_exact_normalised_match(self):
        reg_rows = [
            SimpleNamespace(internal_record_id="b1", current_region="Western", current_settlement=" kyaka-ii "),
            SimpleNamespace(internal_record_id="b2", current_region="Northern", current_settlement="Rhino Camp"),
        ]
        res = self._make_resolver(reg_rows).resolve_geo([
            {"disbursement_id": "d1", "beneficiary_id": "b1"},
            {"disbursement_id": "d2", "beneficiary_id": "b2"},
        ])
        self.assertEqual(res[0]["administrative_zone_mnemonic_small"], "KYAKA_II")
        self.assertEqual(res[0]["administrative_zone_id_small"], 2)
        self.assertEqual(res[1]["administrative_zone_mnemonic_small"], "RHINO_CAMP")
        self.assertEqual(res[1]["administrative_zone_id_large"], 2)
        for row in res:
            self.assertNotIn("beneficiary_name", row)
            self.assertNotIn("beneficiary_email", row)
            self.assertNotIn("beneficiary_phone", row)

    def test_alias_mapping(self):
        reg_rows = [
            SimpleNamespace(internal_record_id="b1", current_region="NORTHERN", current_settlement="OBONGI"),
            SimpleNamespace(internal_record_id="b2", current_region="WESTERN", current_settlement="KYEGEGWA"),
            SimpleNamespace(internal_record_id="b3", current_region="NORTHERN", current_settlement="ARUA_CITY"),
        ]
        res = self._make_resolver(reg_rows).resolve_geo([
            {"disbursement_id": "d1", "beneficiary_id": "b1"},
            {"disbursement_id": "d2", "beneficiary_id": "b2"},
            {"disbursement_id": "d3", "beneficiary_id": "b3"},
        ])
        self.assertEqual(res[0]["administrative_zone_mnemonic_small"], "BIDI_BIDI")
        self.assertEqual(res[1]["administrative_zone_mnemonic_small"], "KYAKA_II")
        self.assertEqual(res[2]["administrative_zone_mnemonic_small"], "BIDI_BIDI")

    def test_region_fallback(self):
        reg_rows = [
            SimpleNamespace(internal_record_id="b1", current_region="EASTERN", current_settlement="MBALE"),
            SimpleNamespace(internal_record_id="b2", current_region="WESTERN", current_settlement="HOIMA"),
            SimpleNamespace(internal_record_id="b3", current_region="NORTHERN", current_settlement="GULU"),
            SimpleNamespace(internal_record_id="b4", current_region="CENTRAL", current_settlement="WAKISO"),
        ]
        res = self._make_resolver(reg_rows).resolve_geo([
            {"disbursement_id": "d1", "beneficiary_id": "b1"},
            {"disbursement_id": "d2", "beneficiary_id": "b2"},
            {"disbursement_id": "d3", "beneficiary_id": "b3"},
            {"disbursement_id": "d4", "beneficiary_id": "b4"},
        ])
        self.assertEqual(res[0]["administrative_zone_mnemonic_small"], "KAMPALA")
        self.assertEqual(res[1]["administrative_zone_mnemonic_small"], "NAKIVALE")
        self.assertEqual(res[2]["administrative_zone_mnemonic_small"], "BIDI_BIDI")
        self.assertEqual(res[3]["administrative_zone_mnemonic_small"], "KAMPALA")

    def test_missing_region_and_settlement_default_hub(self):
        reg_rows = [
            SimpleNamespace(internal_record_id="b1", current_region=None, current_settlement=None),
        ]
        res = self._make_resolver(reg_rows).resolve_geo([
            {"disbursement_id": "d1", "beneficiary_id": "b1"},
            {"disbursement_id": "d2", "beneficiary_id": "missing_in_registry"},
        ])
        self.assertEqual(res[0]["administrative_zone_mnemonic_small"], "KAMPALA")
        self.assertEqual(res[1]["administrative_zone_mnemonic_small"], "KAMPALA")


if __name__ == "__main__":
    unittest.main()
