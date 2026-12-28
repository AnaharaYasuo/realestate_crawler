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
