# -*- coding: utf-8 -*-
"""
TDD tests for Issue #2279:
1. Investment-focused recommendation quotas (invest_apartment=5, invest_kodate=5, mansion/kodate/tochi=1)
2. Missing road frontage exclusion (both code screening and AI report_generator)
3. Retaining wall exclusion (both code screening and AI report_generator)
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

from package.ml import report_generator
from scripts.ops import send_recommendations as sr


def _make_valid_prop(**overrides):
    defaults = {
        "pageUrl": "https://example.com/prop/valid",
        "price": 30000000,
        "soukosu": 8,
        "propertyName": "テスト一棟アパート",
        "address": "東京都世田谷区三軒茶屋1-1-1",
        "prefecture": "東京都",
        "city": "世田谷区",
        "setsudou": "南 4.5m 公道 接面8.0m",
        "tochiKenri": "所有権",
        "other": "",
        "biko": "",
        "chisei": "平坦",
        "station1": "三軒茶屋駅",
        "railwayWalkMinute1": 8,
        "busUse1": 0,
        "busWalkMinute1": 0,
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def _make_valid_eval(**overrides):
    defaults = {
        "property_type": "investmentapartment",
        "first_stage_predicted_price": 5000.0,
        "second_stage_predicted_price": None,
        "total_investment_score": 80.0,
        "investment_score": 80.0,
        "estimated_sekisan_price": None,
        "dcf_theoretical_price": None,
        "first_stage_p10_price": None,
        "retaining_wall_risk": "none",
        "ai_evaluation_summary": None,
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


# ---------------------------------------------------------------------------
# 1. Missing road frontage exclusion (code)
# ---------------------------------------------------------------------------


def test_is_missing_road_frontage_excludes_blank_and_placeholder_for_land_types():
    """戸建・土地・投資系で接道が空欄またはプレースホルダの場合は除外(True)となること"""
    for ptype in ("kodate", "tochi", "investmentapartment", "investmentkodate", "investment"):
        for blank_val in ("", None, "-", "－", "なし", "不明", "未記載", "確認中", "お問い合わせください"):
            prop = _make_valid_prop(setsudou=blank_val)
            assert sr.is_missing_road_frontage(prop, property_type=ptype) is True, (
                f"Expected missing road frontage for ptype={ptype}, setsudou={blank_val!r}"
            )


def test_is_missing_road_frontage_allows_mansion_and_valid_road_fields():
    """区分マンションは対象外(False)。また setsudou / roadStructure / roadWidth 等があれば通過(False)"""
    # 区分マンションは接道未記載でも除外しない
    mansion_prop = _make_valid_prop(setsudou="")
    assert sr.is_missing_road_frontage(mansion_prop, property_type="mansion") is False

    # setsudou に有効な記載あり
    assert sr.is_missing_road_frontage(_make_valid_prop(setsudou="東 4.0m 公道"), property_type="kodate") is False
    # setsudou が空でも roadStructure / roadWidthStr / roadWidth に有効値があれば通過
    assert sr.is_missing_road_frontage(
        _make_valid_prop(setsudou="", roadStructure="一方道路 南"), property_type="tochi"
    ) is False
    assert sr.is_missing_road_frontage(
        _make_valid_prop(setsudou="", roadWidth=4.2), property_type="tochi"
    ) is False


def test_evaluate_candidate_excludes_missing_road_frontage():
    """_evaluate_candidate が接道未記載の投資アパートを除外し、接道ありは通過させること"""
    eval_rec = _make_valid_eval(property_type="investmentapartment")
    prop_missing = _make_valid_prop(setsudou="")
    prop_valid = _make_valid_prop(setsudou="南 5.0m 公道")

    with patch("scripts.ops.send_recommendations.query_station_volume", return_value=100000):
        is_rec_miss, _, _ = sr._evaluate_candidate(eval_rec, prop_missing)
        is_rec_ok, _, _ = sr._evaluate_candidate(eval_rec, prop_valid)

    assert is_rec_miss is False
    assert is_rec_ok is True


# ---------------------------------------------------------------------------
# 2. Retaining wall exclusion (code)
# ---------------------------------------------------------------------------


def test_is_retaining_wall_property_detects_text_and_eval_flag_but_allows_negation():
    """擁壁キーワード・retaining_wall_risk フラグを検出し、擁壁なし等の否定表現は除外しないこと"""
    for text in (
        "南側にRC擁壁あり（高さ2.5m）",
        "間知ブロック積の段差あり",
        "二段擁壁のため建替時要注意",
        "がけ条例の適用区域内",
        "大谷石擁壁の補修必要",
        "よう壁あり",
    ):
        assert sr.is_retaining_wall_property(_make_valid_prop(biko=text)) is True, f"Should detect: {text}"

    # PropertyEvaluation.retaining_wall_risk が none 以外なら除外
    assert sr.is_retaining_wall_property(
        _make_valid_prop(), eval_rec=_make_valid_eval(retaining_wall_risk="two_tier_illegal")
    ) is True
    assert sr.is_retaining_wall_property(
        _make_valid_prop(), eval_rec=_make_valid_eval(retaining_wall_risk="rc_legal")
    ) is True
    assert sr.is_retaining_wall_property(
        _make_valid_prop(), eval_rec=_make_valid_eval(retaining_wall_risk="none")
    ) is False

    # 否定表現は除外しない
    for safe_text in (
        "平坦地・擁壁なし",
        "擁壁無し、造成不要",
        "擁壁不要の整形地",
        "擁壁はありません",
    ):
        assert sr.is_retaining_wall_property(_make_valid_prop(biko=safe_text)) is False, (
            f"Should NOT exclude negation: {safe_text}"
        )


def test_evaluate_candidate_excludes_retaining_wall_property():
    """_evaluate_candidate が擁壁あり物件を除外すること"""
    eval_rec = _make_valid_eval(property_type="investmentkodate")
    prop_wall = _make_valid_prop(biko="敷地北側に高さ2mの擁壁あり")

    with patch("scripts.ops.send_recommendations.query_station_volume", return_value=100000):
        is_rec, _, _ = sr._evaluate_candidate(eval_rec, prop_wall)

    assert is_rec is False


def test_saved_ai_exclusion_reason_detects_retaining_wall():
    """既保存AI評価サマリーに擁壁記載がある場合も配信スキップ対象として検出すること"""
    ev_wall = SimpleNamespace(ai_evaluation_summary="前面に古い擁壁があり再構築リスクが高い。")
    ev_safe = SimpleNamespace(ai_evaluation_summary="平坦整形地で擁壁なし。良好な立地。")

    assert sr._get_saved_ai_exclusion_reason(ev_wall) is not None
    assert sr._get_saved_ai_exclusion_reason(ev_safe) is None


# ---------------------------------------------------------------------------
# 3. AI prompt & report_generator guard (AI + code dual defense)
# ---------------------------------------------------------------------------


def test_report_generator_detect_unsuitable_text_reason_retaining_wall():
    """Web本文の擁壁記載を検出し、擁壁なし等の否定表現は誤検出しないこと"""
    reason = report_generator.detect_unsuitable_text_reason("備考：敷地南側に高さ3mの擁壁あり。")
    assert reason is not None
    assert "擁壁" in reason

    reason_gake = report_generator.detect_unsuitable_text_reason("法令上の制限：がけ条例適用あり")
    assert reason_gake is not None
    assert "擁壁" in reason_gake

    assert report_generator.detect_unsuitable_text_reason("平坦地で擁壁なし。所有権・公道6m接道。") is None


def test_report_generator_prompt_includes_missing_road_and_retaining_wall_exclusions():
    """AIプロンプトに接道未記載および擁壁物件のピックアップ除外ルールが明記されていること"""
    prop = _make_valid_prop(setsudou="南 4m 公道")
    eval_rec = _make_valid_eval()
    prompt = report_generator._build_rag_prompt(
        eval_rec=eval_rec,
        prop=prop,
        ptype_jp="一棟アパート",
        asking_price_man=3000,
        address="東京都世田谷区",
        access="三軒茶屋駅 徒歩8分",
        far_slack=10.0,
        matched_kb=[],
        matched_laws=[],
    )
    assert "接道" in prompt
    assert "擁壁" in prompt
    assert "exclude_from_pickup" in prompt


def test_apply_pickup_exclusion_guard_enforces_retaining_wall_and_missing_road():
    """_apply_pickup_exclusion_guard が擁壁（Web本文・物件属性）と接道未記載で除外フラグを強制すること"""
    # 1. Web本文に擁壁記載
    rep_wall = {"exclude_from_pickup": False, "investment_rating": "AAA", "capital_gain_score": 90}
    report_generator._apply_pickup_exclusion_guard(
        rep_wall, site_text="特記事項：古擁壁あり（要補修）", address="東京都世田谷区"
    )
    assert rep_wall["exclude_from_pickup"] is True
    assert rep_wall["investment_rating"] == "B"
    assert rep_wall["capital_gain_score"] <= 20

    # 2. 物件属性で接道未記載（戸建）
    rep_road = {"exclude_from_pickup": False, "investment_rating": "AA", "capital_gain_score": 85}
    report_generator._apply_pickup_exclusion_guard(
        rep_road,
        site_text="",
        address="東京都世田谷区",
        prop=_make_valid_prop(setsudou=""),
        property_type="kodate",
    )
    assert rep_road["exclude_from_pickup"] is True
    assert rep_road["investment_rating"] == "B"
    assert rep_road["capital_gain_score"] <= 20

    # 3. 区分マンションは接道未記載でも除外されない
    rep_mansion = {"exclude_from_pickup": False, "investment_rating": "AA", "capital_gain_score": 85}
    report_generator._apply_pickup_exclusion_guard(
        rep_mansion,
        site_text="",
        address="東京都世田谷区",
        prop=_make_valid_prop(setsudou=""),
        property_type="mansion",
    )
    assert rep_mansion["exclude_from_pickup"] is False
