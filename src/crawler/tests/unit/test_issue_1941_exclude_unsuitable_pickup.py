from types import SimpleNamespace
from unittest.mock import patch

import pytest

from package.ml import report_generator
from scripts.ops import send_recommendations as sr


def _make_prop(**kwargs):
    defaults = {
        "pageUrl": "https://example.com/prop/1",
        "price": 3000,
        "tochiKenri": "所有権",
        "setsudou": "南東 幅員6.0m 公道",
        "prefecture": "東京都",
        "city": "渋谷区",
        "address": "東京都渋谷区道玄坂1-1-1",
        "station1": "渋谷駅",
        "railwayWalkMinute1": 8,
        "busUse1": 0,
        "other": "",
        "biko": "",
        "title": "渋谷レジデンス",
    }
    defaults.update(kwargs)
    return SimpleNamespace(**defaults)


def _make_eval(**kwargs):
    defaults = {
        "property_url": "https://example.com/prop/1",
        "property_type": "mansion",
        "company": "suumo",
        "first_stage_predicted_price": 4500.0,
        "second_stage_predicted_price": 4500.0,
        "estimated_sekisan_price": 3800.0,
        "p10_predicted_price": 3800.0,
        "investment_rating": None,
        "ai_evaluation_summary": None,
        "capital_gain_score": None,
    }
    defaults.update(kwargs)
    return SimpleNamespace(**defaults)


# =====================================================================
# 1. プログラム側フィルタ（借地・再建築不可・駅遠・田舎）
# =====================================================================


@pytest.mark.parametrize(
    "prop_kwargs,expected",
    [
        ({"tochiKenri": "借地権"}, True),
        ({"tochiKenri": "旧法借地権（賃借権）"}, True),
        ({"tochiKenri": "定期借地権"}, True),
        ({"tochiKenri": "地上権"}, True),
        ({"tochikenri": "定期地上"}, True),
        ({"tochikenri": "普通地上"}, True),
        ({"tochikenri": "定期賃借"}, True),
        ({"tochikenri": "普通賃借"}, True),
        ({"tochikenri": "一般定期"}, True),
        ({"tochikenri": "事業用定期"}, True),
        ({"tochikenri": "建物譲渡特約付"}, True),
        ({"tochiKenri": "所有権", "chidai": 54860}, True),
        ({"tochiKenri": "所有権", "chidai": 0}, False),
        ({"tochiKenri": "所有権", "chidai": None}, False),
        ({"tochiKenri": "所有権", "chidaiStr": "月額54,860円（定期地上）"}, True),
        ({"tochiKenri": "所有権", "propertyName": "銀座タワー（定期借地権）"}, True),
        ({"tochiKenri": "所有権", "other": "※一部借地権あり、月額地代1万円"}, True),
        ({"tochiKenri": "所有権", "title": "【底地】渋谷戸建"}, True),
        ({"tochiKenri": "所有権"}, False),
        ({"tochiKenri": "所有権", "other": "借地権なし・完全所有権"}, False),
    ],
)
def test_is_leasehold_property(prop_kwargs, expected):
    prop = _make_prop(**prop_kwargs)
    assert sr.is_leasehold_property(prop) is expected


@pytest.mark.parametrize(
    "prop_kwargs,expected",
    [
        ({"setsudou": "再建築不可"}, True),
        ({"setsudou": "私道（位置指定なし・建築不可）"}, True),
        ({"other": "本物件は建替不可となります。"}, True),
        ({"biko": "建築基準法43条但し書き道路につき要許可"}, True),
        ({"other": "無道路地のため再建築できません"}, True),
        ({"other": "接道義務を満たさないため再建築不可"}, True),
        ({"setsudou": "南4m公道・再建築可能"}, False),
        ({"setsudou": "東6m公道"}, False),
    ],
)
def test_is_non_rebuildable_property(prop_kwargs, expected):
    prop = _make_prop(**prop_kwargs)
    assert sr.is_non_rebuildable_property(prop) is expected


@pytest.mark.parametrize(
    "prop_kwargs,expected",
    [
        ({"prefecture": "長野県", "city": "北佐久郡軽井沢町", "address": "長野県北佐久郡軽井沢町"}, True),
        ({"prefecture": "東京都", "city": "西多摩郡檜原村", "address": "東京都西多摩郡檜原村"}, True),
        ({"prefecture": "沖縄県", "city": "中頭郡読谷村", "address": "沖縄県中頭郡読谷村"}, True),
        ({"prefecture": "東京都", "city": "渋谷区", "address": "東京都渋谷区道玄坂"}, False),
        ({"prefecture": "東京都", "city": "町田市", "address": "東京都町田市原町田"}, False),
        ({"prefecture": "神奈川県", "city": "横浜市西区", "address": "神奈川県横浜市西区北幸"}, False),
    ],
)
def test_is_rural_area_property(prop_kwargs, expected):
    prop = _make_prop(**prop_kwargs)
    assert sr.is_rural_area_property(prop) is expected


def test_is_excessive_walk_minutes_car_access_excluded():
    prop = _make_prop(station1="軽井沢駅", railwayWalkMinute1=None, railwayWalkMinute1Str="車12分")
    assert sr.is_excessive_walk_minutes(prop) is True


@patch("scripts.ops.send_recommendations.query_station_volume", return_value=50000)
def test_evaluate_candidate_excludes_leasehold_non_rebuildable_and_rural(_mock_vol):
    eval_rec = _make_eval()

    # 正常物件は通過
    ok_prop = _make_prop()
    is_rec, _, _ = sr._evaluate_candidate(eval_rec, ok_prop)
    assert is_rec is True

    # 借地権は除外
    lease_prop = _make_prop(tochiKenri="定期借地権")
    assert sr._evaluate_candidate(eval_rec, lease_prop)[0] is False

    # 再建築不可は除外
    nr_prop = _make_prop(setsudou="再建築不可")
    assert sr._evaluate_candidate(eval_rec, nr_prop)[0] is False

    # 郡部・村は除外
    rural_prop = _make_prop(prefecture="埼玉県", city="比企郡滑川町", address="埼玉県比企郡滑川町")
    assert sr._evaluate_candidate(eval_rec, rural_prop)[0] is False

    # 駅遠（徒歩15分）は除外
    far_prop = _make_prop(railwayWalkMinute1=15)
    assert sr._evaluate_candidate(eval_rec, far_prop)[0] is False


# =====================================================================
# 2. AI側フィルタ（プロンプト制限・Web本文補完・Stage 2 配信スキップ）
# =====================================================================


def test_build_rag_prompt_includes_exclusion_rules_and_json_fields():
    prop = _make_prop()
    eval_rec = _make_eval()
    prompt = report_generator._build_rag_prompt(
        eval_rec=eval_rec,
        prop=prop,
        ptype_jp="マンション",
        asking_price_man=3000,
        address="東京都渋谷区道玄坂1-1-1",
        access="JR山手線 渋谷駅 徒歩8分",
        matched_kb=[],
        far_slack=None,
    )
    assert "exclude_from_pickup" in prompt
    assert "exclude_reason" in prompt
    assert "借地" in prompt
    assert "再建築不可" in prompt
    assert "徒歩15分以上" in prompt
    assert "田舎" in prompt or "過疎" in prompt


def test_detect_unsuitable_text_reason_from_site_text():
    reason_lease = report_generator.detect_unsuitable_text_reason("土地権利：旧法借地権（残存20年）")
    assert reason_lease is not None and "借地" in reason_lease

    reason_nr = report_generator.detect_unsuitable_text_reason("備考：本物件は再建築不可です。")
    assert reason_nr is not None and "再建築不可" in reason_nr

    assert report_generator.detect_unsuitable_text_reason("土地権利：所有権、南公道6m、再建築可能") is None


@patch("package.ml.report_generator._persist_report")
@patch("package.ml.report_generator._execute_gemini_report_call")
@patch("package.ml.report_generator.build_appraisal_context", return_value=None)
@patch("package.ml.report_generator._resolve_property_rent_mesh", return_value=[])
@patch("package.ml.report_generator.search_legal_knowledge", return_value=[])
@patch("package.ml.report_generator.search_danchou_knowledge", return_value=[])
@patch("package.ml.report_generator.fetch_property_page_text", return_value="備考：本物件は旧法借地権・再建築不可です。")
def test_generate_report_enforces_exclude_from_site_text(
    _mock_fetch,
    _mock_kb,
    _mock_law,
    _mock_mesh,
    _mock_ctx,
    mock_gemini,
    _mock_persist,
    monkeypatch,
):
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-key")
    mock_gemini.return_value = {
        "investment_rating": "A",
        "capital_gain_score": 70,
        "exclude_from_pickup": False,
        "exclude_reason": "",
    }
    res = report_generator.generate_professional_and_danchou_report(
        eval_rec=_make_eval(),
        prop=_make_prop(),
        ptype_jp="戸建",
        asking_price_man=3000,
        address="東京都渋谷区",
        access="渋谷駅 徒歩8分",
    )
    assert res is not None
    assert res["exclude_from_pickup"] is True
    assert res["exclude_reason"]
    assert res["investment_rating"] == "B"
    assert res["capital_gain_score"] <= 20


@patch("scripts.ops.send_recommendations._record_recommendation_heartbeat")
@patch("scripts.ops.send_recommendations._notify_status")
@patch("scripts.ops.send_recommendations._dispatch_single_recommendation")
@patch("scripts.ops.send_recommendations.generate_professional_and_danchou_report")
@patch("scripts.ops.send_recommendations._select_two_stage_recommendations")
@patch("scripts.ops.send_recommendations._evaluate_candidate", return_value=(True, "割安", 30.0))
@patch("scripts.ops.send_recommendations.batch_resolve_properties")
@patch("scripts.ops.send_recommendations._fetch_recommendation_candidates")
@patch("scripts.ops.send_recommendations.ensure_station_cache")
@patch("scripts.ops.send_recommendations.bound_mysql_timeouts")
@patch("scripts.ops.send_recommendations.connections")
@patch("scripts.ops.send_recommendations.close_old_connections")
@patch("scripts.ops.send_recommendations.time.sleep")
def test_send_recommendations_skips_ai_excluded_properties(
    _mock_sleep,
    _mock_close,
    _mock_conns,
    _mock_timeouts,
    _mock_station,
    mock_fetch,
    mock_resolve,
    _mock_eval_cand,
    mock_select,
    mock_gen_report,
    mock_dispatch,
    _mock_notify,
    mock_heartbeat,
):
    prop = _make_prop()
    eval_rec = _make_eval()
    mock_fetch.return_value = [eval_rec]
    mock_resolve.return_value = {eval_rec.property_url: prop}
    mock_select.return_value = [(30.0, eval_rec, prop, "割安")]
    mock_gen_report.return_value = {
        "investment_rating": "B",
        "capital_gain_score": 10,
        "exclude_from_pickup": True,
        "exclude_reason": "Web本文に借地権の記載あり",
    }

    # 全件AI除外でも RuntimeError (全件配信失敗アラート) にならず正常終了すること
    sr.send_recommendations()

    mock_dispatch.assert_not_called()
    assert mock_heartbeat.called
    hb_payload = mock_heartbeat.call_args[0][0]
    assert hb_payload["status"] == "ok"
    assert hb_payload["sent_count"] == 0
    assert hb_payload["ai_excluded_count"] == 1


def test_report_generator_detects_abbreviated_fixed_term_leasehold():
    assert "借地権" in (report_generator.detect_unsuitable_text_reason("権利形態: 定期地上（2053年8月まで）") or "")
    assert "借地権" in (report_generator.detect_unsuitable_text_reason("土地権利: 普通賃借") or "")


@patch("scripts.ops.send_recommendations._record_recommendation_heartbeat")
@patch("scripts.ops.send_recommendations._notify_status")
@patch("scripts.ops.send_recommendations._dispatch_single_recommendation")
@patch("scripts.ops.send_recommendations.generate_professional_and_danchou_report")
@patch("scripts.ops.send_recommendations._select_two_stage_recommendations")
@patch("scripts.ops.send_recommendations._evaluate_candidate", return_value=(True, "割安", 30.0))
@patch("scripts.ops.send_recommendations.batch_resolve_properties")
@patch("scripts.ops.send_recommendations._fetch_recommendation_candidates")
@patch("scripts.ops.send_recommendations.ensure_station_cache")
@patch("scripts.ops.send_recommendations.bound_mysql_timeouts")
@patch("scripts.ops.send_recommendations.connections")
@patch("scripts.ops.send_recommendations.close_old_connections")
@patch("scripts.ops.send_recommendations.time.sleep")
def test_send_recommendations_skips_saved_ai_summary_with_leasehold(
    _mock_sleep,
    _mock_close,
    _mock_conns,
    _mock_timeouts,
    _mock_station,
    mock_fetch,
    mock_resolve,
    _mock_eval_cand,
    mock_select,
    mock_gen_report,
    mock_dispatch,
    _mock_notify,
    mock_heartbeat,
):
    prop = _make_prop()
    eval_rec = _make_eval(
        investment_rating="B",
        ai_evaluation_summary="定期借地権（残存期間2053年8月まで）であり、借地権物件はルール違反の除外対象だ。",
    )
    mock_fetch.return_value = [eval_rec]
    mock_resolve.return_value = {eval_rec.property_url: prop}
    mock_select.return_value = [(30.0, eval_rec, prop, "割安")]

    sr.send_recommendations()

    mock_gen_report.assert_not_called()
    mock_dispatch.assert_not_called()
    assert mock_heartbeat.called
    hb_payload = mock_heartbeat.call_args[0][0]
    assert hb_payload["status"] == "ok"
    assert hb_payload["sent_count"] == 0
    assert hb_payload["ai_excluded_count"] == 1
