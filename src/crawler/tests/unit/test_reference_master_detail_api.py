"""Unit tests for GET /api/viewer/reference-masters/<master_key> (Issue #2603)."""

from __future__ import annotations

import datetime
import os
import sys
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, patch

CRAWLER_ROOT = Path(__file__).resolve().parents[2]
if str(CRAWLER_ROOT) not in sys.path:
    sys.path.insert(0, str(CRAWLER_ROOT))


def test_all_11_reference_masters_have_valid_model_columns_and_search_fields() -> None:
    """Every whitelisted master spec must match _REFERENCE_MASTER_SPECS and reference real Django model fields."""
    from routes.reference_master_viewer import REFERENCE_MASTER_DETAIL_SPECS, _resolve_model_class
    from routes.viewer_api_routes import _REFERENCE_MASTER_SPECS

    summary_keys = {spec[0] for spec in _REFERENCE_MASTER_SPECS}
    assert set(REFERENCE_MASTER_DETAIL_SPECS.keys()) == summary_keys
    assert len(REFERENCE_MASTER_DETAIL_SPECS) == 11

    for key, spec in REFERENCE_MASTER_DETAIL_SPECS.items():
        model_cls = _resolve_model_class(spec)
        model_field_names = {f.name for f in model_cls._meta.get_fields()}
        for col in spec.columns:
            assert col.key in model_field_names, f"{key}: column '{col.key}' not on {model_cls.__name__}"
        for sf in spec.search_fields:
            assert sf in model_field_names, f"{key}: search_field '{sf}' not on {model_cls.__name__}"
        for order_expr in spec.order_by:
            field_name = order_expr.lstrip("-")
            assert field_name in model_field_names, f"{key}: order_by '{field_name}' not on {model_cls.__name__}"


def test_parse_detail_pagination_clamps_bounds() -> None:
    from routes.reference_master_viewer import DEFAULT_DETAIL_LIMIT, MAX_DETAIL_LIMIT, parse_detail_pagination

    assert parse_detail_pagination(None, None) == (DEFAULT_DETAIL_LIMIT, 0)
    assert parse_detail_pagination("invalid", "-5") == (DEFAULT_DETAIL_LIMIT, 0)
    assert parse_detail_pagination("0", "10") == (1, 10)
    assert parse_detail_pagination("9999", "25") == (MAX_DETAIL_LIMIT, 25)


def test_build_reference_master_detail_payload_with_search_and_serialization() -> None:
    from routes import reference_master_viewer

    updated = datetime.datetime(2026, 12, 28, 12, 0, tzinfo=datetime.timezone.utc)
    fake_rows = [
        {
            "prefecture": "東京都",
            "city": "渋谷区",
            "station_name": "渋谷",
            "town_name": "宇田川町",
            "building_type": "mansion",
            "layout_type": "1LDK",
            "age_band": "10-20",
            "monthly_rent_yen": Decimal("185000"),
            "standard_area_sqm": 40.5,
            "rent_per_sqm": 4567.9,
            "sample_count": 32,
            "source": "internal_db",
            "updated_at": updated,
        }
    ]

    mock_ordered_qs = MagicMock()
    mock_ordered_qs.values.return_value = fake_rows

    mock_filtered_qs = MagicMock()
    mock_filtered_qs.count.return_value = 1
    mock_filtered_qs.order_by.return_value = mock_ordered_qs

    mock_base_qs = MagicMock()
    mock_base_qs.count.return_value = 500
    mock_base_qs.filter.return_value = mock_filtered_qs

    mock_model = MagicMock()
    mock_model.objects.all.return_value = mock_base_qs

    meta = {
        "rent_market_potential": {
            "key": "rent_market_potential",
            "label": "周辺賃料相場マスタ",
            "category": "賃料・収益",
            "table": "rent_market_potential",
            "schedule": "日次",
            "usage": "テスト",
            "last_synced_at": updated.isoformat(),
        }
    }

    with patch.object(reference_master_viewer, "_resolve_model_class", return_value=mock_model):
        payload = reference_master_viewer.build_reference_master_detail_payload(
            "rent_market_potential",
            meta,
            q="渋谷",
            limit=25,
            offset=0,
        )

    assert payload is not None
    assert payload["total_count"] == 500
    assert payload["filtered_count"] == 1
    assert payload["q"] == "渋谷"
    assert payload["limit"] == 25
    assert payload["offset"] == 0
    assert len(payload["rows"]) == 1
    assert payload["rows"][0]["monthly_rent_yen"] == 185000.0
    assert payload["rows"][0]["updated_at"] == updated.isoformat()
    mock_base_qs.filter.assert_called_once()


def test_reference_master_detail_http_endpoint_auth_404_and_200() -> None:
    from flask import Flask
    from routes import reference_master_viewer
    from routes.viewer_api_routes import viewer_api_bp

    app = Flask(__name__)
    app.register_blueprint(viewer_api_bp)
    client = app.test_client()

    with patch.dict(os.environ, {"ESTIMATION_API_KEY": "test-secret"}):
        # 401 without API key
        unauth = client.get("/api/viewer/reference-masters/rent_market_potential")
        assert unauth.status_code == 401

        # 404 for unknown master key
        not_found = client.get(
            "/api/viewer/reference-masters/nonexistent_table",
            headers={"X-API-KEY": "test-secret"},
        )
        assert not_found.status_code == 404

        # 200 for valid master key
        sample_payload = {
            "master": {"key": "station_potential", "label": "駅別 1日乗降客数（S12）"},
            "columns": [{"key": "station_name", "label": "駅名", "align": "left", "format": "text"}],
            "search_hint": "駅名・路線名で検索",
            "total_count": 9000,
            "filtered_count": 1,
            "limit": 50,
            "offset": 0,
            "q": "新宿",
            "rows": [{"station_name": "新宿"}],
        }
        with patch.object(
            reference_master_viewer,
            "build_reference_master_detail_payload",
            return_value=sample_payload,
        ):
            res = client.get(
                "/api/viewer/reference-masters/station_potential?q=%E6%96%B0%E5%AE%BF&limit=50&offset=0",
                headers={"X-API-KEY": "test-secret"},
            )
            assert res.status_code == 200
            body = res.get_json()
            assert body["master"]["key"] == "station_potential"
            assert body["filtered_count"] == 1
            assert body["rows"][0]["station_name"] == "新宿"
