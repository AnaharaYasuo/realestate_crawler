# -*- coding: utf-8 -*-
"""
TDD tests for Issue #2302:
1. Exclude already report-generated properties from Stage 1 (DB query, _evaluate_candidate, _select_stage1_candidates, send_recommendations).
2. Stage 1 category quotas: invest_apartment=70, invest_kodate=70, mansion/kodate/tochi=10 each (independent caps, no overflow).
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from scripts.ops import send_recommendations as sr


def _make_valid_prop(idx: int = 0, **overrides):
    defaults = {
        "pageUrl": f"https://example.com/prop/{idx}",
        "price": 30000000,
        "soukosu": 8,
        "propertyName": f"テスト物件_{idx}",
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


def _make_valid_eval(idx: int = 0, **overrides):
    defaults = {
        "id": idx,
        "property_url": f"https://example.com/prop/{idx}",
        "property_type": "investmentapartment",
        "first_stage_predicted_price": 5000.0,
        "second_stage_predicted_price": None,
        "total_investment_score": 80.0,
        "investment_score": 80.0,
        "estimated_sekisan_price": None,
        "dcf_theoretical_price": None,
        "first_stage_p10_price": None,
        "retaining_wall_risk": "none",
        "investment_rating": "",
        "ai_evaluation_summary": "",
        "capital_gain_score": None,
        "is_slack_notified": False,
        "is_published": True,
        "needs_recrawl": False,
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


# ---------------------------------------------------------------------------
# 1. is_report_generated & _evaluate_candidate exclusion
# ---------------------------------------------------------------------------


def test_is_report_generated_detects_rating_or_summary():
    """investment_rating または ai_evaluation_summary が非空文字列の場合に True を返すこと"""
    assert sr.is_report_generated(_make_valid_eval(investment_rating="AA", ai_evaluation_summary="")) is True
    assert sr.is_report_generated(_make_valid_eval(investment_rating="", ai_evaluation_summary="総合査定サマリー")) is True
    assert sr.is_report_generated(_make_valid_eval(investment_rating="A", ai_evaluation_summary="サマリー")) is True

    # 未作成（None / 空文字 / 空白のみ）は False
    assert sr.is_report_generated(_make_valid_eval(investment_rating="", ai_evaluation_summary="")) is False
    assert sr.is_report_generated(_make_valid_eval(investment_rating=None, ai_evaluation_summary=None)) is False
    assert sr.is_report_generated(_make_valid_eval(investment_rating="   ", ai_evaluation_summary="  \n ")) is False

    # 未設定属性を持つ MagicMock は誤って True にならないこと
    assert sr.is_report_generated(MagicMock()) is False


def test_evaluate_candidate_excludes_report_generated_properties():
    """_evaluate_candidate がレポート作成済み物件を除外し、未作成物件のみ通過させること"""
    prop = _make_valid_prop()
    eval_unreported = _make_valid_eval(investment_rating="", ai_evaluation_summary="")
    eval_with_rating = _make_valid_eval(investment_rating="AA", ai_evaluation_summary="")
    eval_with_summary = _make_valid_eval(investment_rating="", ai_evaluation_summary="既生成サマリー")

    with patch("scripts.ops.send_recommendations.query_station_volume", return_value=100000):
        ok_unreported, _, _ = sr._evaluate_candidate(eval_unreported, prop)
        ok_rating, _, _ = sr._evaluate_candidate(eval_with_rating, prop)
        ok_summary, _, _ = sr._evaluate_candidate(eval_with_summary, prop)

    assert ok_unreported is True
    assert ok_rating is False
    assert ok_summary is False


# ---------------------------------------------------------------------------
# 2. Stage 1 category quotas (invest_apartment=70, invest_kodate=70, others=10)
# ---------------------------------------------------------------------------


def test_stage1_category_quotas_constants():
    """STAGE1_CATEGORY_QUOTAS が一棟アパート70件・投資戸建70件・その他各10件であること"""
    assert sr.STAGE1_CATEGORY_QUOTAS == {
        "mansion": 10,
        "kodate": 10,
        "tochi": 10,
        "invest_apartment": 70,
        "invest_kodate": 70,
    }


def test_select_stage1_candidates_respects_quotas_and_priority_order():
    """Stage 1 で一棟アパート70件・投資戸建70件・その他各10件（計170件）が優先度降順で選抜されること"""
    matched = []
    idx = 0
    for ptype in ("mansion", "kodate", "tochi", "investmentapartment", "investmentkodate"):
        for i in range(85):
            idx += 1
            rec = _make_valid_eval(idx=idx, property_type=ptype)
            prop = _make_valid_prop(idx=idx)
            priority = 1000.0 - i
            matched.append((priority, rec, prop, "割安"))

    by_cat = sr._select_stage1_candidates(matched)

    assert len(by_cat["mansion"]) == 10
    assert len(by_cat["kodate"]) == 10
    assert len(by_cat["tochi"]) == 10
    assert len(by_cat["investment"]) == 140

    apt_items = [c for c in by_cat["investment"] if sr._classify_investment_subchannel(c[1], c[2]) == "invest_apartment"]
    kod_items = [c for c in by_cat["investment"] if sr._classify_investment_subchannel(c[1], c[2]) == "invest_kodate"]
    assert len(apt_items) == 70
    assert len(kod_items) == 70

    # 各枠で優先度最上位（priority == 1000.0）が先頭に選出されていること
    assert by_cat["mansion"][0][0] == 1000.0
    assert by_cat["kodate"][0][0] == 1000.0
    assert by_cat["tochi"][0][0] == 1000.0
    assert apt_items[0][0] == 1000.0
    assert kod_items[0][0] == 1000.0


def test_select_stage1_candidates_investment_subchannels_independent_and_excludes_reported():
    """投資サブ種別間で枠の相互侵食がなく、またレポート作成済み物件が Stage 1 で除外されること"""
    matched = []
    # invest_apartment: 80件（うち上位5件はレポート作成済み）
    for i in range(80):
        rec = _make_valid_eval(
            idx=i,
            property_type="investmentapartment",
            investment_rating="AAA" if i < 5 else "",
            ai_evaluation_summary="既作成" if i < 5 else "",
        )
        matched.append((500.0 - i, rec, _make_valid_prop(idx=i), "割安"))

    # invest_kodate: 12件のみ（70件未満）
    for i in range(12):
        rec = _make_valid_eval(idx=1000 + i, property_type="investmentkodate")
        matched.append((400.0 - i, rec, _make_valid_prop(idx=1000 + i), "割安"))

    by_cat = sr._select_stage1_candidates(matched)
    apt_items = [c for c in by_cat["investment"] if sr._classify_investment_subchannel(c[1], c[2]) == "invest_apartment"]
    kod_items = [c for c in by_cat["investment"] if sr._classify_investment_subchannel(c[1], c[2]) == "invest_kodate"]

    # invest_kodate が 12件しかなくても、invest_apartment は 70件上限を超えない
    assert len(apt_items) == 70
    assert len(kod_items) == 12
    # レポート作成済みだった上位5件 (id 0..4) は含まれず、未作成の最上位 (id 5) が先頭になること
    apt_ids = {c[1].id for c in apt_items}
    for reported_id in range(5):
        assert reported_id not in apt_ids
    assert apt_items[0][1].id == 5


# ---------------------------------------------------------------------------
# 3. _fetch_recommendation_candidates DB query exclusion
# ---------------------------------------------------------------------------


def test_fetch_recommendation_candidates_excludes_reported_in_queryset():
    """_fetch_recommendation_candidates が DB クエリ段階でレポート作成済み物件を除外すること"""
    mock_qs = MagicMock()
    mock_qs.exclude.return_value = mock_qs
    mock_qs.filter.return_value = mock_qs
    mock_qs.order_by.return_value = mock_qs
    mock_qs.__getitem__.return_value = []

    with patch.object(sr.PropertyEvaluation.objects, "filter", return_value=mock_qs):
        sr._fetch_recommendation_candidates(limit=100)

    assert mock_qs.exclude.called
    exclude_args = [str(call.args[0]) for call in mock_qs.exclude.call_args_list if call.args]
    combined = " ".join(exclude_args)
    assert "ai_evaluation_summary" in combined
    assert "investment_rating" in combined


# ---------------------------------------------------------------------------
# 4. End-to-end send_recommendations excludes reported properties from Stage 1
# ---------------------------------------------------------------------------


def test_send_recommendations_skips_already_reported_before_stage1():
    """send_recommendations() でレポート作成済み物件が Stage 1 に乗らず配信されないこと"""
    reported_rec = _make_valid_eval(
        idx=1,
        property_type="investmentapartment",
        investment_rating="AAA",
        ai_evaluation_summary="作成済みレポート",
        capital_gain_score=99.0,
    )
    unreported_rec = _make_valid_eval(
        idx=2,
        property_type="investmentapartment",
        investment_rating="",
        ai_evaluation_summary="",
    )
    prop_lookup = {
        reported_rec.property_url: _make_valid_prop(idx=1),
        unreported_rec.property_url: _make_valid_prop(idx=2),
    }

    dispatched_urls: list[str] = []

    def fake_dispatch(eval_rec, prop, reason, report_data=None):
        dispatched_urls.append(eval_rec.property_url)
        return True

    with patch.object(sr, "close_old_connections"), \
         patch.object(sr, "connections"), \
         patch.object(sr, "bound_mysql_timeouts"), \
         patch.object(sr, "_notify_status"), \
         patch.object(sr, "_record_recommendation_heartbeat"), \
         patch.object(sr, "ensure_station_cache"), \
         patch.object(sr, "query_station_volume", return_value=100000), \
         patch.object(sr, "_fetch_recommendation_candidates", return_value=[reported_rec, unreported_rec]), \
         patch.object(sr, "batch_resolve_properties", return_value=prop_lookup), \
         patch.object(sr, "generate_professional_and_danchou_report", return_value={"investment_rating": "AA", "exclude_from_pickup": False}) as mock_gen, \
         patch.object(sr, "_dispatch_single_recommendation", side_effect=fake_dispatch), \
         patch.object(sr.time, "sleep"):
        sr.send_recommendations()

    assert dispatched_urls == [unreported_rec.property_url]
    assert mock_gen.call_count == 1
