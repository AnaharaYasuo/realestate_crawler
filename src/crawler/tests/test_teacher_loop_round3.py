"""
Round 3 全面根本修正 (Issue #2791) のユニットテスト:
- 楽観デフォルト補完 6 箇所の撤廃・保守化
- バス停徒歩誤パース修正 & 座標距離物理検算ガード
- 見落とし借地権/再建築不可 & 積算25%未満激安ワケあり疑いガード
- 教師妥当価格ベース Empirical-Bayes ML バイアス補正テーブル算出
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from package.ml.dcf_valuation import _resolve_opex_and_vacancy
from package.ml.features.parsers import calculate_chikunen, extract_traffic_and_walk_min
from package.ml.features.plot_shape import _build_fallback_shape_features
from package.ml.investment_evaluator import calculate_loan_term, get_average_land_price
from package.ml.pickup_quality_guard import (
    detect_extreme_below_sekisan_risk,
    detect_hidden_legal_risk_in_text,
    detect_pickup_quality_exclusion,
    detect_walk_distance_mismatch,
)
from package.ml.training.daily_feedback import (
    compute_teacher_price_bias_table,
    resolve_residual_bias_factor,
)


def test_extract_traffic_and_walk_min_does_not_misparse_bus_stop_walk():
    prop = SimpleNamespace(
        railwayWalkMinute1=None,
        traffic="相鉄本線 三ツ境駅 バス12分 停歩4分",
        busUse1=0,
        busWalkMinute1=None,
    )
    walk_min, bus_min, bus_walk, bus_use = extract_traffic_and_walk_min(prop)
    assert bus_use == 1
    assert bus_min == 12.0
    assert bus_walk == 4.0
    # 停歩4分を駅徒歩4分と誤パースせず、等価徒歩 (12*2 + 4 = 28分) になること
    assert walk_min >= 20
    assert walk_min == 28


def test_calculate_chikunen_supports_explicit_none_default():
    assert calculate_chikunen("", default=None) is None
    assert calculate_chikunen("不明", default=None) is None


def test_mansion_missing_hoa_uses_conservative_estimate_not_zero():
    prop = SimpleNamespace(kanrihi=0, syuzenTsumitate=0)
    ctx = SimpleNamespace(
        norm_type="mansion",
        chikunen=20.0,
        senyu_area=60.0,
        tatemono_area=60.0,
        effective_walk_min=8.0,
    )
    _, dcf_opex, yield_opex = _resolve_opex_and_vacancy(
        prop, ctx, estimated_annual_rent=1_800_000, std_opex=0.15, vac_base=0.05
    )
    # 60m2 * 400円 = 24,000円/月 = 288,000円/年 -> hoa_ratio = 0.16 -> dcf_opex >= 0.21
    assert dcf_opex >= 0.20
    assert yield_opex >= 0.17


def test_loan_term_and_land_price_fallback_are_conservative():
    assert calculate_loan_term("W", 45) == 10
    assert calculate_loan_term("W", 30) == 15
    assert calculate_loan_term("RC", 10) == 35
    assert get_average_land_price("", "") == 30000


def test_pickup_quality_guard_round3_rules():
    # 直線 3,000m なのに徒歩 4 分 -> 物理不整合で遮断
    assert detect_walk_distance_mismatch(4, 3000) is not None
    # 直線 600m で徒歩 8 分 -> 正常
    assert detect_walk_distance_mismatch(8, 600) is None

    # シティタワー品川 (一般定期借地権) -> 遮断
    row_lease = SimpleNamespace(property_name="シティタワー品川 25階", address="東京都港区港南")
    assert detect_hidden_legal_risk_in_text(row_lease) is not None

    # 笹塚 2,980万 / 積算 1.52億 (0.20x < 0.25x) -> 激安ワケあり疑いで遮断
    row_cheap = SimpleNamespace(
        property_type="kodate",
        property_name="渋谷区笹塚 戸建",
        address="東京都渋谷区笹塚",
        price_man=2980,
        sekisan_price_man=15200,
    )
    assert detect_extreme_below_sekisan_risk(row_cheap) is not None
    assert "extreme_below_sekisan" in (detect_pickup_quality_exclusion(row_cheap) or "")


def test_compute_teacher_price_bias_table_from_teacher_feedback():
    records = [
        {"property_type": "invest_apartment", "ml_predicted_price_man": 10000, "teacher_fair_price_man": 5800}
        for _ in range(20)
    ] + [
        {"property_type": "mansion", "ml_predicted_price_man": 6000, "teacher_fair_price_man": 5100}
        for _ in range(20)
    ]
    table = compute_teacher_price_bias_table(records, min_samples=5, shrinkage=15.0)
    apt_factor = resolve_residual_bias_factor(table, "invest_apartment")
    mansion_factor = resolve_residual_bias_factor(table, "mansion")
    # invest_apartment (0.58x) は shrinkage 込みで約 0.76x、mansion (0.85x) は約 0.91x
    assert 0.65 <= apt_factor <= 0.85
    assert 0.85 <= mansion_factor <= 0.95
    assert apt_factor == pytest.approx((20 * 0.58 + 15 * 1.0) / 35, abs=0.01)


def test_plot_shape_unknown_fallback_is_conservative_not_perfect():
    feats, penalty = _build_fallback_shape_features(is_hatasao=False, is_fuseigei=False, kagechi_ratio=0.0)
    assert penalty < 1.0
    assert feats["plot_shape_grade_num"] < 5.0
    assert feats["plot_shape_score_100"] < 100.0
    assert feats["is_regular_shape"] == 0.0
