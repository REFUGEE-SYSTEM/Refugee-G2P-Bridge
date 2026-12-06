import logging
from typing import Callable, Dict, List, Optional

from openg2p_g2p_bridge_geo_resolver.interface.geo_resolver_interface import GeoResolver
from sqlalchemy import text

_logger = logging.getLogger("refugee_geo_resolver_impl")

SETTLEMENT_ALIASES: Dict[str, str] = {
    "KYEGEGWA": "KYAKA_II",
    "OBONGI": "BIDI_BIDI",
    "ARUA_CITY": "BIDI_BIDI",
    "KAMWENGE": "RWAMWANJA",
    "KIKUUBE": "KYANGWALI",
    "LAMWO": "PALABEK",
    "TEREGO": "RHINO_CAMP",
    "MADI_OKOLLO": "RHINO_CAMP",
    "ISINGIRO": "NAKIVALE",
    "YUMBE": "BIDI_BIDI",
}

REGION_FALLBACKS: Dict[str, str] = {
    "CENTRAL": "KAMPALA",
    "EASTERN": "KAMPALA",
    "WESTERN": "NAKIVALE",
    "NORTHERN": "BIDI_BIDI",
}

DEFAULT_HUB_MNEMONIC = "KAMPALA"


def _normalise_token(value: Optional[str]) -> str:
    if not value:
        return ""
    return str(value).strip().upper().replace(" ", "_").replace("-", "_")


class RefugeeGeoResolverImpl(GeoResolver):
    """Resolve refugee beneficiaries to PBMS Uganda administrative areas."""

    def __init__(
        self,
        name: str = "",
        registry_session_factory: Optional[Callable] = None,
        pbms_session_factory: Optional[Callable] = None,
        **kwargs,
    ):
        super().__init__(name=name, **kwargs)
        self._registry_session_factory = registry_session_factory
        self._pbms_session_factory = pbms_session_factory

    def _get_registry_session(self):
        if self._registry_session_factory is not None:
            return self._registry_session_factory()
        from openg2p_g2p_bridge_geo_resolver.engine import get_engine as get_geo_engine
        from sqlalchemy.orm import sessionmaker

        engine = get_geo_engine().get("db_engine_registry")
        return sessionmaker(bind=engine, expire_on_commit=False)()

    def _get_pbms_session(self):
        if self._pbms_session_factory is not None:
            return self._pbms_session_factory()
        from openg2p_g2p_bridge_celery_workers.engine import get_engine as get_worker_engine
        from sqlalchemy.orm import sessionmaker

        engine = get_worker_engine().get("db_engine_pbms")
        return sessionmaker(bind=engine, expire_on_commit=False)()

    def _load_pbms_areas(self) -> Dict[str, Dict]:
        with self._get_pbms_session() as pbms_session:
            rows = pbms_session.execute(
                text(
                    "SELECT id, area_mnemonic, administrative_area_large_id, "
                    "administrative_area_large_mnemonic "
                    "FROM g2p_administrative_area_small"
                )
            ).fetchall()
        areas: Dict[str, Dict] = {}
        for row in rows:
            mnemonic = _normalise_token(row.area_mnemonic)
            if mnemonic:
                areas[mnemonic] = {
                    "administrative_zone_id_small": row.id,
                    "administrative_zone_mnemonic_small": row.area_mnemonic,
                    "administrative_zone_id_large": row.administrative_area_large_id,
                    "administrative_zone_mnemonic_large": row.administrative_area_large_mnemonic,
                }
        return areas

    def _load_registrant_locations(self, beneficiary_ids: List[str]) -> Dict[str, tuple]:
        if not beneficiary_ids:
            return {}
        with self._get_registry_session() as registry_session:
            rows = registry_session.execute(
                text(
                    "SELECT internal_record_id, current_region, current_settlement "
                    "FROM g2p_register_refugees "
                    "WHERE internal_record_id = ANY(:ids)"
                ),
                {"ids": list(beneficiary_ids)},
            ).fetchall()
        return {row.internal_record_id: (row.current_region, row.current_settlement) for row in rows}

    def resolve_geo(self, batch_beneficiary_list: List[Dict[str, str]]) -> List[Dict[str, str]]:
        if not batch_beneficiary_list:
            return []

        areas = self._load_pbms_areas()
        if DEFAULT_HUB_MNEMONIC not in areas:
            raise ValueError(f"Default PBMS small area '{DEFAULT_HUB_MNEMONIC}' not found")

        beneficiary_ids = [item["beneficiary_id"] for item in batch_beneficiary_list]
        loc_map = self._load_registrant_locations(beneficiary_ids)

        counts = {"exact": 0, "alias": 0, "region_fallback": 0, "default_hub": 0}
        results: List[Dict[str, str]] = []

        for item in batch_beneficiary_list:
            bid = item["beneficiary_id"]
            region_raw, settlement_raw = loc_map.get(bid, (None, None))
            settlement = _normalise_token(settlement_raw)
            region = _normalise_token(region_raw)

            area = None
            if settlement and settlement in areas:
                area = areas[settlement]
                counts["exact"] += 1
            elif settlement and settlement in SETTLEMENT_ALIASES:
                alias_target = SETTLEMENT_ALIASES[settlement]
                if alias_target in areas:
                    area = areas[alias_target]
                    counts["alias"] += 1

            if area is None and region and region in REGION_FALLBACKS:
                region_target = REGION_FALLBACKS[region]
                if region_target in areas:
                    area = areas[region_target]
                    counts["region_fallback"] += 1

            if area is None:
                area = areas[DEFAULT_HUB_MNEMONIC]
                counts["default_hub"] += 1

            results.append(
                {
                    "disbursement_id": item["disbursement_id"],
                    "beneficiary_id": bid,
                    "administrative_zone_id_large": area["administrative_zone_id_large"],
                    "administrative_zone_mnemonic_large": area["administrative_zone_mnemonic_large"],
                    "administrative_zone_id_small": area["administrative_zone_id_small"],
                    "administrative_zone_mnemonic_small": area["administrative_zone_mnemonic_small"],
                }
            )

        _logger.info(
            "Resolved geo for %d beneficiaries (exact=%d, alias=%d, region_fallback=%d, default_hub=%d)",
            len(results),
            counts["exact"],
            counts["alias"],
            counts["region_fallback"],
            counts["default_hub"],
        )
        return results
