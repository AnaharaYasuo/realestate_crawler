# -*- coding: utf-8 -*-
"""
Unit tests for Issue #2599:
1. Fix demolition cost unit bug in 10-year DCF residual valuation (structural unit costs in 万円/㎡).
2. Provide SSOT structured DCF calculation breakdown (`calculate_dcf_breakdown`, `evaluate_dcf_with_breakdown`).
3. Expose `GET /api/viewer/properties/<evaluation_id>/dcf-breakdown` and include `dcf_breakdown` in evaluation APIs.
4. Expose `demolition_unit_cost_man` in `/api/viewer/valuation-model-config`.
"""

import json
from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest

from package.ml import constants as ml_constants
from package.ml.dcf_valuation import (
    DCFBreakdown,
    DCFYearlyCashFlow,
    calculate_dcf_breakdown,
    calculate_dcf_theoretical_price,
    evaluate_dcf_and_yields,
    evaluate_dcf_with_breakdown,
)


class DummyProp:
    def __init__(self, **kwargs):
        for k, v in kwargs.items():
            setattr(self, k, v)


def test_demolition_unit_cost_constants_defined_in_ssot():
    costs = ml_constants.DCF_DEMOLITION_UNIT_COST_MAN
    assert costs["W"] >= 1.2
    assert costs["RC"] >= 2.5
    assert costs["SRC"] >= costs["RC"] > costs["S"] > costs["W"]
    assert "default" in costs


def test_over_lifespan_rc_building_deducts_realistic_demolition_cost():
    """
    耐用年数超過の大型RC一棟マンション（500㎡）で、解体費が従来のバグ値（80万円固定）ではなく
    構造別単価（RC: 3.0万円/㎡ => 1,500万円）で正しく控除されること。
    """
    aged_rc_apt = DummyProp(
        address="東京都世田谷区桜丘1-1",
        station1="経堂",
        railwayWalkMinute1=8,
        tochiMenseki=350.0,
        tatemonoMenseki=500.0,
        soukosu=12,
        kouzou="RC造",
        chikunen=45.0,  # 10年後=55年 >= RC耐用47年 -> 解体費計上
    )
    res, breakdown = evaluate_dcf_with_breakdown(aged_rc_apt, "apartment")

    assert isinstance(breakdown, DCFBreakdown)
    assert res.dcf_theoretical_price == breakdown.dcf_theoretical_price_man
    tv = breakdown.terminal_value
    expected_demo = round(500.0 * ml_constants.DCF_DEMOLITION_UNIT_COST_MAN["RC"], 1)
    assert tv.demolition_cost_man == pytest.approx(expected_demo, rel=0.05)
    assert tv.demolition_cost_man >= 1000.0
    assert tv.bldg_residual_y10_man == pytest.approx(-tv.demolition_cost_man, rel=0.05)


def test_small_wooden_kodate_respects_minimum_demolition_floor():
    """極小木造戸建（40㎡）でも解体費の下限80万円が維持されること。"""
    tiny_wood = DummyProp(
        address="東京都世田谷区桜丘1-1",
        station1="経堂",
        railwayWalkMinute1=10,
        tochiMenseki=60.0,
        tatemonoMenseki=40.0,
        kouzou="木造",
        chikunen=25.0,  # 10年後=35年 >= 木造耐用22年
    )
    _, breakdown = evaluate_dcf_with_breakdown(tiny_wood, "kodate")
    assert breakdown.terminal_value.demolition_cost_man == pytest.approx(80.0, abs=0.5)
    assert breakdown.terminal_value.bldg_residual_y10_man == pytest.approx(-80.0, abs=0.5)


def test_mansion_over_lifespan_has_zero_demolition_cost():
    """区分マンションは単独解体しないため耐用年数超過でも解体費は0万円であること。"""
    old_mansion = DummyProp(
        address="東京都世田谷区桜丘1-1",
        station1="経堂",
        railwayWalkMinute1=6,
        senyuMenseki=55.0,
        kouzou="RC造",
        chikunen=42.0,  # 10年後=52年 >= 47年
    )
    _, breakdown = evaluate_dcf_with_breakdown(old_mansion, "mansion")
    assert breakdown.terminal_value.demolition_cost_man == 0.0
    assert breakdown.terminal_value.bldg_residual_y10_man == 0.0


def test_calculate_dcf_breakdown_matches_theoretical_price_and_sums_accurately():
    """
    SSOT検証: calculate_dcf_breakdown と calculate_dcf_theoretical_price が完全一致し、
    10年次CF合計 + 出口PV - 初期CapEx が理論価格と整合すること。
    """
    kwargs = dict(
        estimated_annual_rent=3_600_000,
        expected_net_yield=5.5,
        vacancy_rate=0.05,
        opex_ratio=0.18,
        annual_land_rent_yen=0,
        land_residual_man=4500.0,
        bldg_residual_y10_man=-150.0,
        initial_capex_man=220.0,
        rent_decay_rate=0.007,
        capex_ratio=0.045,
        exit_spread_pct=0.75,
    )
    price = calculate_dcf_theoretical_price(**kwargs)
    bd = calculate_dcf_breakdown(**kwargs)

    assert bd.dcf_theoretical_price_man == price
    assert len(bd.yearly_cash_flows) == 10
    assert all(isinstance(row, DCFYearlyCashFlow) for row in bd.yearly_cash_flows)
    assert bd.yearly_cash_flows[0].year == 1
    assert bd.yearly_cash_flows[-1].year == 10
    # 賃料下落・空室上昇が年次推移に反映されていること
    assert bd.yearly_cash_flows[-1].gross_rent_man < bd.yearly_cash_flows[0].gross_rent_man
    assert bd.yearly_cash_flows[-1].vacancy_rate_pct > bd.yearly_cash_flows[0].vacancy_rate_pct
    # 合計一致: PV(NCF) + PV(TV) - initial_capex ~= dcf_theoretical_price_man
    raw_sum = bd.pv_ncf_total_man + bd.pv_terminal_man - bd.initial_capex_man
    assert round(raw_sum) == pytest.approx(bd.dcf_theoretical_price_man, abs=1)

    payload = bd.to_dict()
    assert payload["dcf_theoretical_price_man"] == price
    assert payload["terminal_value"]["adopted_basis"] in ("income", "physical_floor")
    assert len(payload["yearly_cash_flows"]) == 10


def test_land_floor_dominant_property_reports_physical_floor_adopted_basis():
    """土地残存価値が収益復帰価格を上回る物件では adopted_basis == 'physical_floor' となること。"""
    bd = calculate_dcf_breakdown(
        estimated_annual_rent=1_440_000,
        expected_net_yield=7.5,
        vacancy_rate=0.07,
        opex_ratio=0.18,
        annual_land_rent_yen=0,
        land_residual_man=4500.0,
        bldg_residual_y10_man=-150.0,
        initial_capex_man=220.0,
        rent_decay_rate=0.007,
        capex_ratio=0.045,
        exit_spread_pct=0.75,
    )
    assert bd.terminal_value.adopted_basis == "physical_floor"
    assert bd.terminal_value.physical_floor_haircut_tv_man > bd.terminal_value.income_tv_net_man
    assert bd.pv_terminal_man > bd.pv_ncf_total_man


def test_viewer_api_dcf_breakdown_endpoint_returns_live_breakdown():
    """GET /api/viewer/properties/<id>/dcf-breakdown が完全計算内訳を返却すること。"""
    from main import app

    app.config["TESTING"] = True
    fake_eval = MagicMock()
    fake_eval.id = 9001
    fake_eval.company = "mitsui"
    fake_eval.property_type = "kodate"
    fake_eval.property_id = 555
    fake_eval.property_url = "https://example.com/kodate/555"
    fake_eval.dcf_theoretical_price = 2800
    fake_eval.interior_score = 3.5
    fake_eval.layout_score = 3.2

    fake_prop = DummyProp(
        id=555,
        propertyName="世田谷テスト戸建",
        address="東京都世田谷区桜丘1-1",
        station1="経堂",
        railwayWalkMinute1=8,
        tochiMenseki=120.0,
        tatemonoMenseki=95.0,
        kouzou="木造",
        chikunen=22.0,
        price=35_000_000,
    )

    with (
        patch("routes.viewer_api_routes.close_old_connections"),
        patch("routes.viewer_api_routes._check_viewer_auth", return_value=None),
        patch("routes.viewer_api_routes.PropertyEvaluation.objects.filter") as mock_filter,
        patch("routes.viewer_api_routes._batch_fetch_properties", return_value={9001: fake_prop}),
        app.test_client() as client,
    ):
        mock_filter.return_value.first.return_value = fake_eval
        resp = client.get("/api/viewer/properties/9001/dcf-breakdown")

    assert resp.status_code == 200
    body = resp.get_json()
    assert body["success"] is True
    assert body["evaluation_id"] == 9001
    assert body["stored_dcf_theoretical_price_man"] == 2800
    bd = body["breakdown"]
    assert bd["dcf_theoretical_price_man"] > 0
    assert bd["pv_ncf_total_man"] > 0
    assert bd["pv_terminal_man"] > 0
    assert len(bd["yearly_cash_flows"]) == 10
    assert bd["terminal_value"]["adopted_basis"] in ("income", "physical_floor")


def test_viewer_api_dcf_breakdown_returns_404_when_missing():
    from main import app

    app.config["TESTING"] = True
    with (
        patch("routes.viewer_api_routes.close_old_connections"),
        patch("routes.viewer_api_routes._check_viewer_auth", return_value=None),
        patch("routes.viewer_api_routes.PropertyEvaluation.objects.filter") as mock_filter,
        app.test_client() as client,
    ):
        mock_filter.return_value.first.return_value = None
        resp = client.get("/api/viewer/properties/999999/dcf-breakdown")
    assert resp.status_code == 404


def test_valuation_model_config_includes_demolition_unit_costs():
    from routes.viewer_api_routes import _build_valuation_model_config_payload

    with patch("routes.viewer_api_routes._collect_reference_masters_summary", return_value=[]):
        payload = _build_valuation_model_config_payload()
    demo_costs = payload["dcf"]["demolition_unit_cost_man"]
    assert demo_costs["W"] == ml_constants.DCF_DEMOLITION_UNIT_COST_MAN["W"]
    assert demo_costs["RC"] == ml_constants.DCF_DEMOLITION_UNIT_COST_MAN["RC"]


def test_evaluation_predict_api_includes_dcf_breakdown():
    from main import app

    app.config["TESTING"] = True
    payload = {
        "property_data": {
            "price": 45_000_000,
            "address": "東京都世田谷区桜丘1-1",
            "station1": "経堂",
            "senyuMenseki": 60.0,
            "chikunengetsuStr": "平成22年5月",
            "railwayWalkMinute1": 8,
            "kouzou": "RC",
        },
        "interior_score": 4.0,
        "layout_score": 3.5,
    }
    with (
        patch("routes.evaluation_routes.predict_first_stage_local", return_value=4700),
        patch("routes.evaluation_routes.predict_second_stage_local", return_value=4850),
        app.test_client() as client,
    ):
        resp = client.post(
            "/api/evaluation/predict/mansion",
            data=json.dumps(payload),
            content_type="application/json",
        )
    assert resp.status_code == 200
    body = resp.get_json()
    assert "dcf_breakdown" in body
    assert body["dcf_breakdown"]["dcf_theoretical_price_man"] == body["dcf_theoretical_price"]
    assert len(body["dcf_breakdown"]["yearly_cash_flows"]) == 10
