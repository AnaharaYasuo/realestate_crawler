# -*- coding: utf-8 -*-
"""
TDD tests for Issue #2386:
Exclude narrow-road properties (< 3.0m) from bargain property pickup at the earliest possible filters:
1. DB pre-filter (_build_base_qs in _fetch_recommendation_candidates)
2. Stage 1 primary filter (_evaluate_candidate / is_narrow_road_property)
3. Stage 2 AI report dual defense (report_generator prompt & _apply_pickup_exclusion_guard)
"""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from package.ml import report_generator
from scripts.ops import send_recommendations as sr


def _make_valid_prop(**overrides):
    defaults = {
        "pageUrl": "https://www.kenbiya.com/pp2/s/kanagawa/yokohama-shi/8/re_4849732fa2/",
        "price": 20000000,
        "soukosu": 8,
        "propertyName": "上大岡★一棟売アパート",
        "address": "神奈川県横浜市港南区大久保2丁目",
        "prefecture": "神奈川県",
        "city": "横浜市港南区",
        "setsudou": "東側4.50m公道 接面8.0m",
        "tochiKenri": "所有権",
        "other": "",
        "biko": "",
        "chisei": "平坦",
        "station1": "上大岡駅",
        "railwayWalkMinute1": 11,
        "busUse1": 0,
        "busWalkMinute1": 0,
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def _make_valid_eval(**overrides):
    defaults = {
        "property_type": "investmentapartment",
        "first_stage_predicted_price": 3963.0,
        "second_stage_predicted_price": None,
        "total_investment_score": 85.0,
        "investment_score": 85.0,
        "estimated_sekisan_price": 4553.0,
        "dcf_theoretical_price": 2693.0,
        "first_stage_p10_price": 2998.0,
        "retaining_wall_risk": "none",
        "road_width_est": None,
        "ai_evaluation_summary": None,
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


# ---------------------------------------------------------------------------
# 1. Stage 1 primary filter: is_narrow_road_property
# ---------------------------------------------------------------------------


def test_min_recommend_road_width_constant():
    assert sr.MIN_RECOMMEND_ROAD_WIDTH_M == 3.0


def test_is_narrow_road_property_numeric_fields_and_boundaries():
    """数値フィールド (roadWidth / douroHaba / road_width_est) の 3.0m 未満判定と境界値"""
    # 3.0m 未満は除外 (True)
    assert sr.is_narrow_road_property(_make_valid_prop(setsudou="", roadWidth=1.8), property_type="investmentapartment") is True
    assert sr.is_narrow_road_property(_make_valid_prop(setsudou="", roadWidth=Decimal("2.99")), property_type="kodate") is True
    assert sr.is_narrow_road_property(_make_valid_prop(setsudou="", douroHaba=2.5), property_type="tochi") is True

    # 境界値 3.0m 以上は通過 (False)
    assert sr.is_narrow_road_property(_make_valid_prop(setsudou="", roadWidth=3.0), property_type="kodate") is False
    assert sr.is_narrow_road_property(_make_valid_prop(setsudou="", roadWidth=Decimal("4.2")), property_type="tochi") is False

    # 0 / None / MagicMock は未記載扱いとして本フィルタでは除外しない (False)
    assert sr.is_narrow_road_property(_make_valid_prop(setsudou="", roadWidth=0), property_type="kodate") is False
    assert sr.is_narrow_road_property(_make_valid_prop(setsudou="", roadWidth=None), property_type="kodate") is False
    assert sr.is_narrow_road_property(MagicMock(), property_type="kodate") is False

    # eval_rec.road_width_est のフォールバック判定
    assert sr.is_narrow_road_property(
        _make_valid_prop(setsudou="東側公道"),
        eval_rec=_make_valid_eval(road_width_est=Decimal("1.80")),
        property_type="investmentapartment",
    ) is True
    assert sr.is_narrow_road_property(
        _make_valid_prop(setsudou="東側公道"),
        eval_rec=_make_valid_eval(road_width_est=Decimal("3.00")),
        property_type="investmentapartment",
    ) is False


def test_is_narrow_road_property_string_and_setsudou_texts():
    """文字列フィールド (roadWidthStr / douroHabaStr / setsudou / douro / roadStructure) からの幅員抽出"""
    narrow_cases = [
        {"setsudou": "東側1.80m公道"},
        {"setsudou": "東 1.8m 公道 接面8.0m"},
        {"setsudou": "北西 2.5m 私道 間口10.5m"},
        {"setsudou": "幅員2.7m公道"},
        {"setsudou": "一方道路 南西 ２．２ｍ 公道"},
        {"setsudou": "", "roadWidthStr": "1.80m"},
        {"setsudou": "", "roadWidthStr": "２．５ｍ"},
        {"setsudou": "", "douroHabaStr": "約2.8m"},
        {"setsudou": "", "roadStructure": "北側幅員2.4m私道"},
    ]
    for kwargs in narrow_cases:
        prop = _make_valid_prop(**kwargs)
        assert sr.is_narrow_road_property(prop, property_type="investmentapartment") is True, (
            f"Expected narrow road exclusion for {kwargs}"
        )

    wide_cases = [
        {"setsudou": "東側3.00m公道"},
        {"setsudou": "南 4.5m 公道 接面8.0m"},
        {"setsudou": "", "roadWidthStr": "3.0m"},
        {"setsudou": "", "roadWidthStr": "6.0m"},
    ]
    for kwargs in wide_cases:
        prop = _make_valid_prop(**kwargs)
        assert sr.is_narrow_road_property(prop, property_type="investmentapartment") is False, (
            f"Expected pass for {kwargs}"
        )


def test_is_narrow_road_property_avoids_false_positives_for_maguchi_setback_corner_and_mansion():
    """間口・セットバック誤検出防止、角地（最大幅員採用）、区分マンション除外対象外"""
    # 間口やセットバックの数値を道路幅員と誤認しない
    for safe_setsudou in (
        "南 4.5m 公道 間口2.2m",
        "間口2.0m 道路幅員4.0m 公道",
        "南 4.0m 公道 セットバック0.5m",
        "接面2.0m 東側公道",
        "セットバック0.6m要",
    ):
        assert sr.is_narrow_road_property(
            _make_valid_prop(setsudou=safe_setsudou), property_type="kodate"
        ) is False, f"False positive for: {safe_setsudou}"

    # 角地・二方道路：いずれかの接道が 3.0m 以上なら通過、すべて 3.0m 未満なら除外
    assert sr.is_narrow_road_property(
        _make_valid_prop(setsudou="角地 南4.0m公道 / 東2.2m公道"), property_type="kodate"
    ) is False
    assert sr.is_narrow_road_property(
        _make_valid_prop(setsudou="角地 南2.5m公道 / 東1.8m私道"), property_type="kodate"
    ) is True

    # 区分マンションは対象外 (False)
    assert sr.is_narrow_road_property(
        _make_valid_prop(setsudou="東側1.80m公道", roadWidth=1.8),
        eval_rec=_make_valid_eval(property_type="mansion", road_width_est=Decimal("1.80")),
        property_type="mansion",
    ) is False


def test_evaluate_candidate_excludes_narrow_road_at_stage1():
    """_evaluate_candidate（Stage 1 一次フィルタ）で東側1.80m公道の一棟アパートが即座に除外されること"""
    eval_rec = _make_valid_eval(property_type="investmentapartment")
    prop_narrow = _make_valid_prop(setsudou="東側1.80m公道", roadWidth=Decimal("1.80"))
    prop_border = _make_valid_prop(setsudou="東側3.00m公道", roadWidth=Decimal("3.00"))
    prop_wide = _make_valid_prop(setsudou="東側4.50m公道", roadWidth=Decimal("4.50"))

    with patch("scripts.ops.send_recommendations.query_station_volume", return_value=140000):
        is_rec_narrow, _, _ = sr._evaluate_candidate(eval_rec, prop_narrow)
        is_rec_border, _, _ = sr._evaluate_candidate(eval_rec, prop_border)
        is_rec_wide, _, _ = sr._evaluate_candidate(eval_rec, prop_wide)

    assert is_rec_narrow is False
    assert is_rec_border is True
    assert is_rec_wide is True


# ---------------------------------------------------------------------------
# 2. DB pre-filter: _fetch_recommendation_candidates (_build_base_qs)
# ---------------------------------------------------------------------------


def test_fetch_recommendation_candidates_db_prefilter_excludes_narrow_road_est():
    """_fetch_recommendation_candidates の DB 事前ハードフィルタに road_width_est < 3.0 除外が含まれること"""
    captured_exclude_q = []

    class _FakeQS:
        def exclude(self, *args, **kwargs):
            captured_exclude_q.extend(args)
            return self

        def filter(self, *args, **kwargs):
            return self

        def order_by(self, *args, **kwargs):
            return self

        def __getitem__(self, item):
            return []

    with patch.object(sr.PropertyEvaluation.objects, "filter", return_value=_FakeQS()):
        sr._fetch_recommendation_candidates(limit=10)

    assert captured_exclude_q, "Expected exclude() to be called on PropertyEvaluation queryset"
    q_repr = " ".join(repr(q) for q in captured_exclude_q)
    assert "road_width_est__gt" in q_repr
    assert "road_width_est__lt" in q_repr
    assert "3.0" in q_repr


# ---------------------------------------------------------------------------
# 3. Stage 2 AI report dual defense (report_generator)
# ---------------------------------------------------------------------------


def test_report_generator_prompt_includes_narrow_road_exclusion():
    """AIプロンプトに前面道路幅員3m未満のピックアップ除外ルールが明記されていること"""
    prop = _make_valid_prop(setsudou="東側4.5m公道")
    eval_rec = _make_valid_eval()
    prompt = report_generator._build_rag_prompt(
        eval_rec=eval_rec,
        prop=prop,
        ptype_jp="一棟アパート",
        asking_price_man=2000,
        address="神奈川県横浜市港南区大久保2丁目",
        access="上大岡駅 徒歩11分",
        far_slack=80.7,
        matched_kb=[],
        matched_laws=[],
    )
    assert "3m未満" in prompt
    assert "exclude_from_pickup" in prompt


def test_report_generator_detect_unsuitable_text_reason_narrow_road():
    """Web本文の前面道路幅員3m未満を検出し、3m以上や間口のみは誤検出しないこと"""
    for narrow_text in (
        "接道状況：東側1.80m公道に接道",
        "前面道路幅員2.5mの私道です",
        "道路幅員：約2.8m（セットバック要）",
    ):
        reason = report_generator.detect_unsuitable_text_reason(narrow_text)
        assert reason is not None, f"Should detect narrow road in: {narrow_text}"
        assert "3m未満" in reason or "幅員" in reason or "狭小" in reason

    for safe_text in (
        "接道状況：南側4.0m公道に接道、間口2.2m",
        "前面道路幅員3.0m公道",
        "間口2.0m、前面道路幅員4.5mの整形地",
    ):
        assert report_generator.detect_unsuitable_text_reason(safe_text) is None, (
            f"Should NOT detect narrow road in: {safe_text}"
        )


def test_apply_pickup_exclusion_guard_enforces_narrow_road():
    """_apply_pickup_exclusion_guard が物件属性・Web本文の狭小道路(3m未満)で除外フラグを強制すること"""
    # 1. 物件属性（東側1.80m公道）
    rep_prop = {"exclude_from_pickup": False, "investment_rating": "AA", "capital_gain_score": 85}
    report_generator._apply_pickup_exclusion_guard(
        rep_prop,
        site_text="",
        address="神奈川県横浜市港南区大久保2丁目",
        prop=_make_valid_prop(setsudou="東側1.80m公道", roadWidth=Decimal("1.80")),
        property_type="investmentapartment",
    )
    assert rep_prop["exclude_from_pickup"] is True
    assert rep_prop["investment_rating"] == "B"
    assert rep_prop["capital_gain_score"] <= 20

    # 2. Web本文（前面道路幅員2.4m）
    rep_web = {"exclude_from_pickup": False, "investment_rating": "AA", "capital_gain_score": 80}
    report_generator._apply_pickup_exclusion_guard(
        rep_web,
        site_text="備考：前面道路幅員2.4mの公道に接道。",
        address="神奈川県横浜市港南区",
        prop=_make_valid_prop(setsudou="東側公道"),
        property_type="investmentapartment",
    )
    assert rep_web["exclude_from_pickup"] is True
    assert rep_web["investment_rating"] == "B"
    assert rep_web["capital_gain_score"] <= 20

    # 3. 区分マンションは除外されない
    rep_mansion = {"exclude_from_pickup": False, "investment_rating": "AA", "capital_gain_score": 85}
    report_generator._apply_pickup_exclusion_guard(
        rep_mansion,
        site_text="",
        address="神奈川県横浜市港南区",
        prop=_make_valid_prop(setsudou="東側1.80m公道", roadWidth=Decimal("1.80")),
        property_type="mansion",
    )
    assert rep_mansion["exclude_from_pickup"] is False
