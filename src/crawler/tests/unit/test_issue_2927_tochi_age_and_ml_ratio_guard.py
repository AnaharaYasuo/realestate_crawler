"""Issue #2927 regression tests: tochi age_years suppression & extreme ML overestimate (>2.0x) guard."""

from __future__ import annotations

import datetime
from types import SimpleNamespace

from package.ml.pickup_quality_guard import (
    detect_extreme_ml_overestimate_risk,
    detect_pickup_quality_exclusion,
    has_anomalous_dscr_or_area,
)
from package.ml.teacher_feedback import build_spec_and_notes_digest
from package.ml.viewer_active_sync import build_active_property_defaults


def _make_eval(**overrides):
    base = {
        "id": 101,
        "company": "sumifu",
        "property_type": "tochi",
        "property_id": 999,
        "property_name": "テスト土地",
        "property_url": "https://example.com/tochi/999",
        "price_man": 3000,
        "prefecture": "東京都",
        "city": "杉並区",
        "address": "東京都杉並区阿佐谷1-1-1",
        "station_name": "阿佐ヶ谷",
        "railway_line": "中央線",
        "walk_min": 8,
        "station_passenger_volume": 45000,
        "structure": "",
        "age_years": 20,
        "units": None,
        "land_area_m2": 120.0,
        "building_area_m2": None,
        "gross_yield_pct": None,
        "expected_gross_yield": None,
        "annual_rent_man": None,
        "current_status": "販売中",
        "first_stage_predicted_price": 4500,
        "second_stage_predicted_price": None,
        "first_stage_p10_price": 4000,
        "prediction_uncertainty_ratio": 0.1,
        "p10_discount_pct": 25.0,
        "estimated_sekisan_price": 3500,
        "sekisan_ratio": 116.7,
        "land_sekisan_ratio_pct": 116.7,
        "expected_net_yield": None,
        "dscr": None,
        "total_investment_score": 70.0,
        "investment_rating": "A",
        "first_seen_at": datetime.datetime(2027, 1, 1, tzinfo=datetime.UTC),
        "latest_price_changed_at": None,
        "days_on_market": 10,
        "price_drop_count": 0,
        "latest_price_drop_man": None,
        "is_slack_notified": False,
        "slack_notified_at": None,
        "recommendation_reason": "",
        "pickup_tracks": [],
        "primary_pickup_track": "",
        "is_anomaly": False,
        "anomaly_reason": "",
        "has_major_risk": False,
        "is_unbuildable": False,
        "is_urbanization_control_area": False,
        "is_leasehold": False,
        "retaining_wall_risk": "none",
        "road_width_est": 4.0,
        "is_psychological_defect": False,
        "is_as_is_condition": False,
        "is_sublease": False,
        "renovation_budget_tier": "tier_medium",
        "analyzed_at": datetime.datetime(2027, 1, 2, tzinfo=datetime.UTC),
        "ai_negative_points": "",
        "ai_summary": "",
        "ai_positive_points": "",
        "analysis_status": "pending",
        "visual_extended_attributes": None,
        "monthly_cashflow": None,
        "cash_flow": None,
        "estimated_annual_rent": None,
        "estimated_dcf_price": None,
        "dcf_theoretical_price": None,
        "dcf_breakdown_json": None,
        "yield_net_pct": None,
        "is_first_stage_passed": True,
    }
    base.update(overrides)
    return SimpleNamespace(**base)


def test_viewer_active_sync_suppresses_stale_age_years_for_tochi():
    ev = _make_eval(property_type="tochi", age_years=20)
    defaults, _ = build_active_property_defaults(ev, None, compute_dcf_breakdown=False)
    assert defaults["property_type"] == "tochi"
    assert defaults["age_years"] is None


def test_viewer_active_sync_preserves_age_years_for_building_types():
    ev = _make_eval(property_type="kodate", age_years=15)
    defaults, _ = build_active_property_defaults(ev, None, compute_dcf_breakdown=False)
    assert defaults["property_type"] == "kodate"
    assert defaults["age_years"] == 15


def test_teacher_digest_omits_age_for_tochi_even_if_stale_row_has_20():
    tochi_row = SimpleNamespace(
        property_type="tochi",
        structure="",
        age_years=20,
        land_area_m2=129.3,
        building_area_m2=None,
        gross_yield_pct=9.86,
        units=None,
    )
    digest = build_spec_and_notes_digest(tochi_row)
    assert "築20年" not in digest
    assert "土地129.3m2" in digest

    kodate_row = SimpleNamespace(
        property_type="kodate",
        structure="W",
        age_years=14,
        land_area_m2=120.0,
        building_area_m2=92.7,
        gross_yield_pct=8.82,
        units=None,
    )
    assert "築14年" in build_spec_and_notes_digest(kodate_row)


def test_extreme_ml_overestimate_guard_blocks_buildings_above_2x():
    kodate_runaway = SimpleNamespace(
        property_type="kodate",
        property_name="北国分戸建",
        address="千葉県市川市北国分",
        price_man=5090,
        predicted_price_man=12839,
    )
    reason = detect_extreme_ml_overestimate_risk(kodate_runaway)
    assert reason is not None
    assert "extreme_ml_overestimate" in reason
    assert "extreme_ml_overestimate" in (detect_pickup_quality_exclusion(kodate_runaway) or "")

    # 2.0x ちょうどは許可
    boundary_ok = SimpleNamespace(
        property_type="mansion",
        property_name="境界マンション",
        address="東京都新宿区",
        price_man=4000,
        predicted_price_man=8000,
    )
    assert detect_extreme_ml_overestimate_risk(boundary_ok) is None

    # WATCH 3件 (tochi 2.59x / invest_apartment 1.52x / 1.56x) は誤遮断しない
    watch_tochi = SimpleNamespace(
        property_type="tochi",
        property_name="WATCH土地",
        address="東京都",
        price_man=4499,
        predicted_price_man=11650,
    )
    watch_apt_1 = SimpleNamespace(
        property_type="invest_apartment",
        property_name="WATCHアパート1",
        address="埼玉県",
        price_man=3493,
        predicted_price_man=5305,
    )
    watch_apt_2 = SimpleNamespace(
        property_type="invest_apartment",
        property_name="WATCHアパート2",
        address="千葉県",
        price_man=2347,
        predicted_price_man=3661,
    )
    assert detect_extreme_ml_overestimate_risk(watch_tochi) is None
    assert detect_extreme_ml_overestimate_risk(watch_apt_1) is None
    assert detect_extreme_ml_overestimate_risk(watch_apt_2) is None


def test_mansion_wood_structure_anomaly_is_blocked():
    bad_mansion = SimpleNamespace(
        property_type="mansion",
        property_name="誤パース区分",
        address="東京都葛飾区",
        structure="W",
        price_man=2000,
        predicted_price_man=2500,
    )
    assert has_anomalous_dscr_or_area(bad_mansion) == "anomalous_mansion_wood_structure"
    assert detect_pickup_quality_exclusion(bad_mansion) == "anomalous_mansion_wood_structure"

    ok_mansion = SimpleNamespace(
        property_type="mansion",
        property_name="正常RC区分",
        address="東京都葛飾区",
        structure="RC",
        price_man=2000,
        predicted_price_man=2500,
    )
    assert has_anomalous_dscr_or_area(ok_mansion) is None
