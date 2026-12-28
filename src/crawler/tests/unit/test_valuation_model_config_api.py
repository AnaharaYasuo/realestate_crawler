"""Unit tests for GET /api/viewer/valuation-model-config (Issue #2581)."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from unittest.mock import patch

CRAWLER_ROOT = Path(__file__).resolve().parents[2]
if str(CRAWLER_ROOT) not in sys.path:
    sys.path.insert(0, str(CRAWLER_ROOT))


def test_build_valuation_model_config_payload_matches_live_constants() -> None:
    from package.ml import constants as ml_constants
    from routes.viewer_api_routes import _build_valuation_model_config_payload

    payload = _build_valuation_model_config_payload()
    assert payload["dcf"]["holding_years"] == ml_constants.DCF_HOLDING_YEARS
    assert payload["dcf"]["discount_illiquidity_spread_pct"] == ml_constants.DCF_DISCOUNT_ILLIQUIDITY_SPREAD_PCT
    assert payload["dcf"]["selling_cost_ratio"] == ml_constants.DCF_SELLING_COST_RATIO
    assert payload["dcf"]["rentable_ratio_dev"] == ml_constants.DCF_RENTABLE_RATIO_DEV
    assert set(payload["dcf"]["struct_rent_factor"].keys()) == {"SRC", "RC", "S", "LS", "W"}

    assert payload["ml"]["portal_count"] == len(ml_constants.COMPANIES)
    assert set(payload["ml"]["ensemble_weights"].keys()) == {"mansion", "kodate", "apartment", "tochi"}
    for weights in payload["ml"]["ensemble_weights"].values():
        assert abs(sum(weights.values()) - 1.0) < 1e-6


def test_valuation_model_config_http_endpoint() -> None:
    from flask import Flask
    from routes.viewer_api_routes import viewer_api_bp

    app = Flask(__name__)
    app.register_blueprint(viewer_api_bp)
    client = app.test_client()

    with patch.dict(os.environ, {"ESTIMATION_API_KEY": "test-secret"}):
        unauth = client.get("/api/viewer/valuation-model-config")
        assert unauth.status_code == 401

        res = client.get(
            "/api/viewer/valuation-model-config",
            headers={"X-API-KEY": "test-secret"},
        )
        assert res.status_code == 200
        body = res.get_json()
        assert body["dcf"]["holding_years"] == 10
        assert "ensemble_weights" in body["ml"]
        masters = body.get("reference_masters", [])
        assert len(masters) == 11
        master_keys = {m["key"] for m in masters}
        assert {"rent_market_potential", "land_price_point_potential", "hazard_map_potential"}.issubset(master_keys)


def test_reference_master_tables_match_django_models() -> None:
    """Every reference master table in _REFERENCE_MASTER_SPECS must match a real Django model db_table (Issue #2595)."""
    from package.models.building_master import BuildingMaster
    from package.models.evaluation import (
        CapRateBenchmarkPotential,
        HazardMapPotential,
        LandPricePointPotential,
        LandPricePotential,
        MacroEconomicIndex,
        MunicipalFuturePotential,
        MunicipalPotential,
        RentMarketPotential,
        StationPotential,
        UrbanPlanningZonePotential,
    )
    from routes.viewer_api_routes import _REFERENCE_MASTER_COUNT_SQL, _REFERENCE_MASTER_SPECS

    expected_tables = {
        RentMarketPotential._meta.db_table,
        CapRateBenchmarkPotential._meta.db_table,
        LandPricePotential._meta.db_table,
        LandPricePointPotential._meta.db_table,
        HazardMapPotential._meta.db_table,
        UrbanPlanningZonePotential._meta.db_table,
        StationPotential._meta.db_table,
        MunicipalPotential._meta.db_table,
        MunicipalFuturePotential._meta.db_table,
        MacroEconomicIndex._meta.db_table,
        BuildingMaster._meta.db_table,
    }
    spec_tables = {spec[3] for spec in _REFERENCE_MASTER_SPECS}
    assert spec_tables == expected_tables
    assert set(_REFERENCE_MASTER_COUNT_SQL.keys()) == expected_tables


def test_collect_reference_masters_resolves_audit_dataset_keys_and_fallback() -> None:
    """_collect_reference_masters_summary must read ExternalDataSyncAudit.dataset_key and fall back to MAX(updated_at) (Issue #2595)."""
    import datetime
    from unittest.mock import MagicMock

    from routes import viewer_api_routes

    synced_rent = datetime.datetime(2026, 12, 28, 3, 0, tzinfo=datetime.timezone.utc)
    synced_estat = datetime.datetime(2026, 12, 20, 1, 30, tzinfo=datetime.timezone.utc)
    synced_future = datetime.datetime(2026, 11, 15, 0, 0, tzinfo=datetime.timezone.utc)

    mock_qs = MagicMock()
    mock_qs.values.return_value = [
        {"dataset_key": "rent_cap_rates", "last_synced_at": synced_rent},
        {"dataset_key": "estat", "last_synced_at": synced_estat},
        {"dataset_key": "future_pop", "last_synced_at": synced_future},
    ]

    with (
        patch("package.models.external_data_sync_audit.ExternalDataSyncAudit.objects") as mock_objects,
        patch.object(viewer_api_routes, "_query_table_count_safe", return_value=1234),
        patch.object(
            viewer_api_routes,
            "_query_table_max_updated_at_safe",
            side_effect=lambda tbl: "2026-12-27T12:00:00+00:00" if tbl == "building_master" else None,
        ),
    ):
        mock_objects.all.return_value = mock_qs
        masters = viewer_api_routes._collect_reference_masters_summary()

    by_key = {m["key"]: m for m in masters}
    assert by_key["rent_market_potential"]["record_count"] == 1234
    assert by_key["rent_market_potential"]["last_synced_at"] == synced_rent.isoformat()
    assert by_key["cap_rate_benchmark_potential"]["last_synced_at"] == synced_rent.isoformat()
    assert by_key["municipal_potential"]["last_synced_at"] == synced_estat.isoformat()
    assert by_key["future_population_potential"]["table"] == "municipal_future_potential"
    assert by_key["future_population_potential"]["last_synced_at"] == synced_future.isoformat()
    # Falls back to MAX(updated_at) when not present in ExternalDataSyncAudit
    assert by_key["building_master"]["last_synced_at"] == "2026-12-27T12:00:00+00:00"

