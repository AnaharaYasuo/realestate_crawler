# -*- coding: utf-8 -*-
"""
Unit tests for Issue #2625:
Expose structured 10-year land & building exit valuation bases (`land_basis`, `building_basis`)
inside `DCFTerminalValueBreakdown` and `GET /api/viewer/properties/<id>/dcf-breakdown`.
"""

from unittest.mock import MagicMock, patch

import pytest

from package.ml import constants as ml_constants
from package.ml.dcf_valuation import (
    DCFBuildingResidualBasis,
    DCFLandResidualBasis,
    evaluate_dcf_with_breakdown,
)
from package.ml.features.constants import LIFESPAN, REPLACEMENT_COSTS


class DummyProp:
    def __init__(self, **kwargs):
        for k, v in kwargs.items():
            setattr(self, k, v)


def test_kodate_remaining_life_returns_land_and_building_basis_matching_formula():
    """残存耐用年数がある木造戸建で、土地・建物双方の算出根拠と計算結果が完全一致すること。"""
    prop = DummyProp(
        address="東京都世田谷区桜丘1-1",
        station1="経堂",
        railwayWalkMinute1=8,
        tochiMenseki=120.0,
        tatemonoMenseki=95.0,
        kouzou="木造",
        chikunen=5.0,  # 10年後=15年 < 木造耐用22年 -> 残存7年
    )
    _, breakdown = evaluate_dcf_with_breakdown(prop, "kodate")
    tv = breakdown.terminal_value

    assert isinstance(tv.land_basis, DCFLandResidualBasis)
    assert isinstance(tv.building_basis, DCFBuildingResidualBasis)

    lb = tv.land_basis
    assert lb.valuation_mode == "direct_land_appraisal"
    assert lb.area_m2 == pytest.approx(120.0, abs=0.1)
    assert lb.area_is_estimated is False
    assert lb.mansion_land_share_ratio == pytest.approx(1.0)
    assert lb.effective_land_area_m2 == pytest.approx(120.0, abs=0.1)
    assert lb.avg_land_price_yen_m2 > 0
    assert lb.rights_label == "所有権"
    assert lb.rights_ratio == pytest.approx(1.0)
    assert lb.unbuildable_discount == pytest.approx(1.0)
    recomputed_land = (
        lb.effective_land_area_m2
        * lb.land_unit_price_man_per_m2
        * lb.scale_discount
        * lb.road_frontage_mult
        * lb.rights_ratio
        * lb.unbuildable_discount
        * lb.effective_land_price_multiplier
    )
    assert lb.land_residual_man == pytest.approx(recomputed_land, rel=0.01, abs=0.5)
    assert tv.land_residual_man == pytest.approx(lb.land_residual_man, abs=0.2)

    bb = tv.building_basis
    assert bb.valuation_mode == "depreciated_replacement"
    assert bb.structure == "W"
    assert bb.lifespan_years == LIFESPAN["W"]
    assert bb.current_age_years == pytest.approx(5.0)
    assert bb.age_at_year10_years == pytest.approx(15.0)
    assert bb.remaining_life_y10_years == pytest.approx(7.0)
    assert bb.remaining_ratio_y10 == pytest.approx(7.0 / 22.0, rel=1e-3)
    assert bb.area_m2 == pytest.approx(95.0)
    assert bb.area_is_estimated is False
    assert bb.replacement_unit_cost_man_per_m2 == pytest.approx(REPLACEMENT_COSTS["W"])
    assert bb.min_demolition_floor_applied is False
    assert bb.demolition_cost_man == 0.0
    expected_bldg = 95.0 * REPLACEMENT_COSTS["W"] * (7.0 / 22.0)
    assert bb.bldg_residual_y10_man == pytest.approx(expected_bldg, abs=0.5)
    assert tv.bldg_residual_y10_man == pytest.approx(bb.bldg_residual_y10_man, abs=0.2)


def test_over_lifespan_rc_and_tiny_wood_building_basis_demolition_modes():
    """耐用年数超過時の解体費計上モード（通常・下限80万円適用）が正確に記録されること。"""
    aged_rc = DummyProp(
        address="東京都世田谷区桜丘1-1",
        station1="経堂",
        railwayWalkMinute1=8,
        tochiMenseki=350.0,
        tatemonoMenseki=500.0,
        soukosu=12,
        kouzou="RC造",
        chikunen=45.0,  # 10年後=55年 >= 47年
    )
    _, bd_rc = evaluate_dcf_with_breakdown(aged_rc, "apartment")
    bb_rc = bd_rc.terminal_value.building_basis
    assert bb_rc is not None
    assert bb_rc.valuation_mode == "demolition_cost"
    assert bb_rc.min_demolition_floor_applied is False
    assert bb_rc.demolition_unit_cost_man_per_m2 == pytest.approx(ml_constants.DCF_DEMOLITION_UNIT_COST_MAN["RC"])
    assert bb_rc.demolition_cost_man == pytest.approx(500.0 * ml_constants.DCF_DEMOLITION_UNIT_COST_MAN["RC"], rel=0.02)
    assert bb_rc.bldg_residual_y10_man == pytest.approx(-bb_rc.demolition_cost_man, abs=0.2)
    # 土地 350㎡ > 300㎡ 基準のため規模減価が効いていること
    lb_rc = bd_rc.terminal_value.land_basis
    assert lb_rc is not None
    assert lb_rc.scale_discount < 1.0

    tiny_wood = DummyProp(
        address="東京都世田谷区桜丘1-1",
        station1="経堂",
        railwayWalkMinute1=10,
        tochiMenseki=60.0,
        tatemonoMenseki=40.0,
        kouzou="木造",
        chikunen=25.0,  # 10年後=35年 >= 22年, 40 * 1.5 = 60 < 80 -> 下限適用
    )
    _, bd_tiny = evaluate_dcf_with_breakdown(tiny_wood, "kodate")
    bb_tiny = bd_tiny.terminal_value.building_basis
    assert bb_tiny is not None
    assert bb_tiny.valuation_mode == "demolition_cost"
    assert bb_tiny.min_demolition_floor_applied is True
    assert bb_tiny.min_demolition_cost_man == pytest.approx(ml_constants.DCF_MIN_DEMOLITION_COST_MAN)
    assert bb_tiny.demolition_cost_man == pytest.approx(80.0, abs=0.2)


def test_mansion_and_tochi_basis_modes():
    """区分マンション（敷地権20%・単独解体なし）と土地（更地開発前提）の算出根拠が正しいこと。"""
    old_mansion = DummyProp(
        address="東京都世田谷区桜丘1-1",
        station1="経堂",
        railwayWalkMinute1=6,
        senyuMenseki=60.0,
        kouzou="RC造",
        chikunen=42.0,  # 10年後=52年 >= 47年
    )
    _, bd_m = evaluate_dcf_with_breakdown(old_mansion, "mansion")
    lb_m = bd_m.terminal_value.land_basis
    bb_m = bd_m.terminal_value.building_basis
    assert lb_m is not None and bb_m is not None
    assert lb_m.valuation_mode == "mansion_land_share"
    assert lb_m.area_m2 == pytest.approx(60.0)
    assert lb_m.mansion_land_share_ratio == pytest.approx(0.20)
    assert lb_m.effective_land_area_m2 == pytest.approx(12.0)
    assert bb_m.valuation_mode == "mansion_zero_residual"
    assert bb_m.bldg_residual_y10_man == 0.0
    assert bb_m.demolition_cost_man == 0.0

    land_prop = DummyProp(
        address="東京都世田谷区桜丘1-1",
        station1="経堂",
        railwayWalkMinute1=8,
        tochiMenseki=150.0,
        yousekiritsu=200,
    )
    _, bd_t = evaluate_dcf_with_breakdown(land_prop, "tochi")
    bb_t = bd_t.terminal_value.building_basis
    assert bb_t is not None
    assert bb_t.valuation_mode == "tochi_dev_new_build"
    assert bb_t.age_at_year10_years == pytest.approx(10.0)
    assert bb_t.remaining_ratio_y10 >= 0.15
    assert bb_t.bldg_residual_y10_man > 0.0


def test_leasehold_and_unbuildable_land_basis_records_discounts():
    """普通借地・再建築不可の土地補正係数が land_basis に正確に記録されること。"""
    prop = DummyProp(
        address="東京都世田谷区桜丘1-1",
        station1="経堂",
        railwayWalkMinute1=8,
        tochiMenseki=100.0,
        tatemonoMenseki=80.0,
        kouzou="木造",
        chikunen=10.0,
        tochikenri="借地権",
        biko="再建築不可物件",
    )
    _, bd = evaluate_dcf_with_breakdown(prop, "kodate")
    lb = bd.terminal_value.land_basis
    assert lb is not None
    assert lb.rights_label == "普通借地"
    assert lb.rights_ratio == pytest.approx(0.65)
    assert lb.unbuildable_discount == pytest.approx(0.55)


def test_viewer_api_dcf_breakdown_exposes_land_and_building_basis():
    """GET /api/viewer/properties/<id>/dcf-breakdown が land_basis / building_basis を JSON 返却すること。"""
    from main import app

    app.config["TESTING"] = True
    fake_eval = MagicMock()
    fake_eval.id = 9025
    fake_eval.company = "mitsui"
    fake_eval.property_type = "kodate"
    fake_eval.property_id = 777
    fake_eval.property_url = "https://example.com/kodate/777"
    fake_eval.dcf_theoretical_price = 5410
    fake_eval.interior_score = 3.0
    fake_eval.layout_score = 3.0

    fake_prop = DummyProp(
        id=777,
        propertyName="世田谷テスト戸建",
        address="東京都世田谷区桜丘1-1",
        station1="経堂",
        railwayWalkMinute1=8,
        tochiMenseki=120.0,
        tatemonoMenseki=95.0,
        kouzou="木造",
        chikunen=15.0,
        price=50_000_000,
    )

    with (
        patch("routes.viewer_api_routes.close_old_connections"),
        patch("routes.viewer_api_routes._check_viewer_auth", return_value=None),
        patch("routes.viewer_api_routes.PropertyEvaluation.objects.filter") as mock_filter,
        patch("routes.viewer_api_routes._batch_fetch_properties", return_value={9025: fake_prop}),
        app.test_client() as client,
    ):
        mock_filter.return_value.first.return_value = fake_eval
        resp = client.get("/api/viewer/properties/9025/dcf-breakdown")

    assert resp.status_code == 200
    tv = resp.get_json()["breakdown"]["terminal_value"]
    assert "land_basis" in tv and tv["land_basis"] is not None
    assert "building_basis" in tv and tv["building_basis"] is not None
    assert tv["land_basis"]["valuation_mode"] == "direct_land_appraisal"
    assert tv["building_basis"]["valuation_mode"] == "demolition_cost"
