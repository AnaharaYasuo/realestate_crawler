# -*- coding: utf-8 -*-
"""
TDD tests for Issue #2653:
4大投資家ペルソナ・マルチトラック日次目玉ピックアップ基盤
(asset_bargain / high_cf / sekisan_over / price_drop)
"""

from __future__ import annotations

import datetime
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from package.ml import recommendation_filter_config as rfc
from package.ml.evaluation_ssot import populate_evaluation_ssot_fields
from package.ml.viewer_active_sync import sync_viewer_active_property_for_evaluation
from package.ml.viewer_service import clear_viewer_summary_cache, query_viewer_properties_indexed
from package.models.evaluation import PropertyEvaluation
from package.models.viewer import ViewerActiveProperty
from scripts.ops import send_recommendations as sr


def _make_prop(idx: int = 0, **overrides):
    defaults = {
        "pageUrl": f"https://example.com/multi/{idx}",
        "price": 50_000_000,  # 5,000万円
        "soukosu": 8,
        "soukosuStr": "8戸",
        "propertyName": f"マルチトラック検証物件_{idx}",
        "address": "東京都世田谷区三軒茶屋1-1-1",
        "prefecture": "東京都",
        "city": "世田谷区",
        "setsudou": "南 4.5m 公道 接面8.0m",
        "roadWidth": 4.5,
        "tochiKenri": "所有権",
        "other": "",
        "biko": "",
        "chisei": "平坦",
        "station1": "三軒茶屋駅",
        "railway1": "東急田園都市線",
        "railwayWalkMinute1": 8,
        "busUse1": 0,
        "busWalkMinute1": 0,
        "kouzou": "木造2階建",
        "tochiMenseki": 180.0,
        "tatemonoMenseki": 220.0,
        "grossYield": 9.5,
        "annualRent": 4_750_000,
        "inputDate": datetime.date.today() - datetime.timedelta(days=90),
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def _make_eval(idx: int = 0, **overrides):
    defaults = {
        "id": 900000 + idx,
        "company": "kenbiya",
        "property_id": idx,
        "property_url": f"https://example.com/multi/{idx}",
        "property_type": "investmentapartment",
        "first_stage_predicted_price": 5000.0,  # 相場並み（割安0%）
        "second_stage_predicted_price": None,
        "first_stage_p10_price": 4600.0,
        "total_investment_score": 78.0,
        "investment_score": 78.0,
        "estimated_sekisan_price": 4200.0,
        "sekisan_ratio": 84.0,
        "dcf_theoretical_price": 5200,
        "expected_gross_yield": 9.5,
        "expected_net_yield": 6.0,
        "cash_flow": 50.0,
        "dscr": 1.15,
        "plot_shape_type": "regular",
        "retaining_wall_risk": "none",
        "road_width_est": 4.5,
        "is_unbuildable": False,
        "is_urbanization_control_area": False,
        "is_psychological_defect": False,
        "is_sublease": False,
        "is_as_is_condition": False,
        "monthly_land_rent": None,
        "investment_rating": "",
        "ai_evaluation_summary": "",
        "capital_gain_score": None,
        "is_slack_notified": False,
        "slack_notified_at": None,
        "recommendation_reason": "",
        "pickup_tracks": [],
        "primary_pickup_track": "",
        "is_published": True,
        "needs_recrawl": False,
        "needs_parser_fix": False,
        "duplicate_of_id": None,
        "analyzed_at": datetime.datetime.now(datetime.UTC),
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


@pytest.fixture
def viewer_client(monkeypatch):
    import main

    monkeypatch.setenv("ESTIMATION_API_KEY", "test-api-key")
    monkeypatch.setenv("VIEWER_ALLOWED_EMAILS", "admin@example.com")
    monkeypatch.delenv("IS_CLOUD", raising=False)
    monkeypatch.delenv("K_SERVICE", raising=False)
    main.app.config["TESTING"] = True
    with main.app.test_client() as client:
        yield client


# ---------------------------------------------------------------------------
# 1. recommendation_filter_config: tracks セクション設定・バリデーション・後方互換
# ---------------------------------------------------------------------------


def test_default_config_includes_four_volume_zone_tracks():
    cfg = rfc.get_default_recommendation_filter_config()
    assert rfc.TRACK_ORDER == (
        "asset_bargain",
        "high_cf",
        "sekisan_over",
        "price_drop",
    )
    assert set(cfg.tracks.keys()) == set(rfc.TRACK_ORDER)

    assert cfg.tracks["asset_bargain"].enabled is True

    hc = cfg.tracks["high_cf"]
    assert hc.enabled is True
    assert hc.stage1_quota == 20
    assert hc.stage2_quota == 2
    assert hc.min_net_yield_apartment_pct == pytest.approx(7.5)
    assert hc.min_net_yield_kodate_pct == pytest.approx(9.0)
    assert hc.max_realistic_net_yield_pct == pytest.approx(35.0)
    assert hc.min_dscr == pytest.approx(1.30)
    assert hc.min_dcf_discount_pct == pytest.approx(15.0)

    sk = cfg.tracks["sekisan_over"]
    assert sk.enabled is True
    assert sk.stage1_quota == 20
    assert sk.stage2_quota == 2
    assert sk.min_sekisan_ratio_pct == pytest.approx(100.0)
    assert sk.exclude_flagpole is True

    pd = cfg.tracks["price_drop"]
    assert pd.enabled is True
    assert pd.stage1_quota == 20
    assert pd.stage2_quota == 2
    assert pd.min_price_drop_count == 2
    assert pd.min_latest_drop_pct == pytest.approx(5.0)
    assert pd.min_latest_drop_man == 200
    assert pd.hypothetical_bid_discount_pct == pytest.approx(10.0)
    assert pd.min_hypothetical_discount_pct == pytest.approx(10.0)
    assert pd.min_hypothetical_net_yield_pct == pytest.approx(6.5)
    assert pd.min_hypothetical_dscr == pytest.approx(1.20)


def test_legacy_payload_without_tracks_merges_default_tracks():
    legacy_payload = {
        "common": {"min_discount_pct": 18.0},
        "categories": {"mansion": {"stage2_quota": 2}},
    }
    cfg = rfc.validate_and_build_filter_config(legacy_payload)
    assert cfg.common.min_discount_pct == pytest.approx(18.0)
    assert cfg.categories["mansion"].stage2_quota == 2
    assert cfg.tracks["high_cf"].enabled is True
    assert cfg.tracks["sekisan_over"].min_sekisan_ratio_pct == pytest.approx(100.0)
    assert cfg.tracks["price_drop"].min_price_drop_count == 2


def test_tracks_validation_rejects_invalid_track_or_out_of_range():
    with pytest.raises(rfc.FilterConfigValidationError):
        rfc.validate_and_build_filter_config({"tracks": {"unknown_track": {"enabled": True}}})

    with pytest.raises(rfc.FilterConfigValidationError):
        rfc.validate_and_build_filter_config({"tracks": {"high_cf": {"unknown_key": 1}}})

    with pytest.raises(rfc.FilterConfigValidationError):
        rfc.validate_and_build_filter_config({"tracks": {"high_cf": {"min_dscr": 0.1}}})

    with pytest.raises(rfc.FilterConfigValidationError):
        rfc.validate_and_build_filter_config({"tracks": {"sekisan_over": {"min_sekisan_ratio_pct": 30.0}}})

    updated = rfc.validate_and_build_filter_config(
        {
            "tracks": {
                "high_cf": {"stage2_quota": 3, "min_dscr": 1.4},
                "price_drop": {"enabled": False},
            }
        }
    )
    assert updated.tracks["high_cf"].stage2_quota == 3
    assert updated.tracks["high_cf"].min_dscr == pytest.approx(1.4)
    assert updated.tracks["price_drop"].enabled is False
    assert updated.tracks["sekisan_over"].enabled is True


def test_schema_exposes_tracks_metadata():
    schema = rfc.get_recommendation_filter_schema()
    assert "tracks" in schema
    assert "track_fields" in schema
    for tid in rfc.TRACK_ORDER:
        assert tid in schema["tracks"]
        assert schema["tracks"][tid]["label"]
        assert schema["tracks"][tid]["description"]


# ---------------------------------------------------------------------------
# 2. send_recommendations: 4トラック並列評価 ＆ 誤爆防止ガード
# ---------------------------------------------------------------------------


@patch.object(sr, "is_depopulated_station_area", return_value=False)
def test_high_cf_track_picks_market_priced_high_yield_apartment(_mock_station):
    cfg = rfc.get_default_recommendation_filter_config()
    prop = _make_prop(1, price=50_000_000)
    # 市場予測価格5000万（割安0%）だが、実質利回り8.2%・DSCR 1.42・年間CF 140万
    ev = _make_eval(
        1,
        first_stage_predicted_price=5000.0,
        expected_net_yield=8.2,
        dscr=1.42,
        cash_flow=140.0,
        dcf_theoretical_price=5400,
    )
    res = sr._evaluate_candidate_tracks(ev, prop, filter_config=cfg)
    assert res["matched_tracks"] == ["high_cf"]
    assert res["primary_track"] == "high_cf"
    assert "高CF" in res["reason"]


@patch.object(sr, "is_depopulated_station_area", return_value=False)
def test_high_cf_track_guards_sublease_psych_and_unrealistic_yield(_mock_station):
    cfg = rfc.get_default_recommendation_filter_config()
    prop = _make_prop(2, price=50_000_000)

    # サブリース除外
    ev_sublease = _make_eval(2, expected_net_yield=8.5, dscr=1.4, cash_flow=120.0, is_sublease=True)
    assert "high_cf" not in sr._evaluate_candidate_tracks(ev_sublease, prop, filter_config=cfg)["matched_tracks"]

    # 心理的瑕疵除外
    ev_psych = _make_eval(2, expected_net_yield=8.5, dscr=1.4, cash_flow=120.0, is_psychological_defect=True)
    assert "high_cf" not in sr._evaluate_candidate_tracks(ev_psych, prop, filter_config=cfg)["matched_tracks"]

    # 非現実的な異常利回り除外 (> 35%)
    ev_outlier = _make_eval(2, expected_net_yield=45.0, dscr=2.5, cash_flow=800.0)
    assert "high_cf" not in sr._evaluate_candidate_tracks(ev_outlier, prop, filter_config=cfg)["matched_tracks"]

    # 居住用マンションは high_cf 非対象
    ev_mansion = _make_eval(2, property_type="mansion", expected_net_yield=9.0, dscr=1.5, cash_flow=100.0)
    assert "high_cf" not in sr._evaluate_candidate_tracks(ev_mansion, prop, filter_config=cfg)["matched_tracks"]


@patch.object(sr, "is_depopulated_station_area", return_value=False)
def test_high_cf_track_dcf_discount_and_invest_kodate_threshold(_mock_station):
    cfg = rfc.get_default_recommendation_filter_config()
    prop_kodate = _make_prop(3, price=15_000_000, soukosu=1, soukosuStr="1戸")

    # 投資戸建: 8.5% は 9.0% 未満で非ヒット
    ev_low = _make_eval(
        3,
        property_type="investmentkodate",
        first_stage_predicted_price=1500.0,
        expected_net_yield=8.5,
        dscr=1.35,
        cash_flow=40.0,
        dcf_theoretical_price=1600,
    )
    assert "high_cf" not in sr._evaluate_candidate_tracks(ev_low, prop_kodate, filter_config=cfg)["matched_tracks"]

    # 投資戸建: 9.2% + DSCR 1.35 + CF > 0 でヒット
    ev_ok = _make_eval(
        3,
        property_type="investmentkodate",
        first_stage_predicted_price=1500.0,
        expected_net_yield=9.2,
        dscr=1.35,
        cash_flow=40.0,
        dcf_theoretical_price=1600,
    )
    assert "high_cf" in sr._evaluate_candidate_tracks(ev_ok, prop_kodate, filter_config=cfg)["matched_tracks"]

    # DCF 理論価格が売出の +20%（>= 15%）でもヒット
    ev_dcf = _make_eval(
        3,
        property_type="investmentkodate",
        first_stage_predicted_price=1500.0,
        expected_net_yield=7.0,
        dscr=1.20,
        cash_flow=20.0,
        dcf_theoretical_price=1900,  # (1900-1500)/1900 = 21.1%
    )
    assert "high_cf" in sr._evaluate_candidate_tracks(ev_dcf, prop_kodate, filter_config=cfg)["matched_tracks"]


@patch.object(sr, "is_depopulated_station_area", return_value=False)
def test_sekisan_over_track_and_guards(_mock_station):
    cfg = rfc.get_default_recommendation_filter_config()
    prop = _make_prop(4, price=50_000_000)

    # 積算比率 112% → ヒット
    ev_ok = _make_eval(4, estimated_sekisan_price=5600.0, sekisan_ratio=112.0)
    res = sr._evaluate_candidate_tracks(ev_ok, prop, filter_config=cfg)
    assert res["matched_tracks"] == ["sekisan_over"]
    assert "積算" in res["reason"]

    # 99.5% → 非ヒット
    ev_low = _make_eval(4, estimated_sekisan_price=4975.0, sekisan_ratio=99.5)
    assert "sekisan_over" not in sr._evaluate_candidate_tracks(ev_low, prop, filter_config=cfg)["matched_tracks"]

    # 旗竿地 → 除外
    ev_flag = _make_eval(4, estimated_sekisan_price=5600.0, sekisan_ratio=112.0, plot_shape_type="flagpole")
    assert "sekisan_over" not in sr._evaluate_candidate_tracks(ev_flag, prop, filter_config=cfg)["matched_tracks"]

    # 区分マンション → 除外
    ev_mansion = _make_eval(4, property_type="mansion", estimated_sekisan_price=5600.0, sekisan_ratio=112.0)
    assert "sekisan_over" not in sr._evaluate_candidate_tracks(ev_mansion, prop, filter_config=cfg)["matched_tracks"]

    # 積算倍率上限超（外れ値） → 除外
    ev_huge = _make_eval(4, estimated_sekisan_price=35000.0, sekisan_ratio=700.0)
    assert "sekisan_over" not in sr._evaluate_candidate_tracks(ev_huge, prop, filter_config=cfg)["matched_tracks"]


@patch.object(sr, "is_depopulated_station_area", return_value=False)
def test_price_drop_track_negotiation_and_guards(_mock_station):
    cfg = rfc.get_default_recommendation_filter_config()
    prop = _make_prop(5, price=50_000_000)

    # 相場予測5200万（現状割安3.8%なので asset_bargain 非ヒット）だが、
    # 2回値下げ済み＋仮指値-10%(4500万)で割安13.5%(>=10%) → price_drop ヒット
    ev_drop = _make_eval(5, first_stage_predicted_price=5200.0, expected_net_yield=5.5, dscr=1.10)
    drop_stats = {"price_drop_count": 2, "latest_drop_man": -150, "latest_drop_pct": 2.9}
    res = sr._evaluate_candidate_tracks(ev_drop, prop, filter_config=cfg, price_drop_stats=drop_stats)
    assert res["matched_tracks"] == ["price_drop"]
    assert "値下げ" in res["reason"]

    # 値下げ1回のみだが直近値下げ額 300万円（>=200万）＋ 仮指値で高CF準合格（dscr>=1.20 & yield>=6.5%） → ヒット
    ev_big_drop = _make_eval(5, first_stage_predicted_price=4800.0, expected_net_yield=6.8, dscr=1.25)
    big_drop_stats = {"price_drop_count": 1, "latest_drop_man": -300, "latest_drop_pct": 5.66}
    res2 = sr._evaluate_candidate_tracks(ev_big_drop, prop, filter_config=cfg, price_drop_stats=big_drop_stats)
    assert res2["matched_tracks"] == ["price_drop"]

    # 心理的瑕疵あり → 除外
    ev_psych = _make_eval(5, first_stage_predicted_price=5200.0, is_psychological_defect=True)
    assert "price_drop" not in sr._evaluate_candidate_tracks(
        ev_psych, prop, filter_config=cfg, price_drop_stats=drop_stats
    )["matched_tracks"]

    # 値下げ履歴なし → 非ヒット
    assert "price_drop" not in sr._evaluate_candidate_tracks(
        ev_drop, prop, filter_config=cfg, price_drop_stats={"price_drop_count": 0, "latest_drop_man": 0, "latest_drop_pct": 0.0}
    )["matched_tracks"]


@patch.object(sr, "is_depopulated_station_area", return_value=False)
def test_multi_track_overlap_and_deduplicated_selection(_mock_station):
    cfg = rfc.get_default_recommendation_filter_config()
    prop_multi = _make_prop(10, price=50_000_000)
    # 資産割安（予測6500万: 23%割安）＋ 高CF（8.5%, DSCR 1.45, CF 160）＋ 積算オーバー（115%）のトリプル該当
    ev_multi = _make_eval(
        10,
        first_stage_predicted_price=6500.0,
        expected_net_yield=8.5,
        dscr=1.45,
        cash_flow=160.0,
        estimated_sekisan_price=5750.0,
        sekisan_ratio=115.0,
    )
    res_multi = sr._evaluate_candidate_tracks(ev_multi, prop_multi, filter_config=cfg)
    assert res_multi["matched_tracks"] == ["asset_bargain", "high_cf", "sekisan_over"]
    assert res_multi["primary_track"] == "asset_bargain"

    # 別物件（高CF単独）
    prop_cf = _make_prop(11, price=50_000_000)
    ev_cf = _make_eval(11, first_stage_predicted_price=5000.0, expected_net_yield=8.8, dscr=1.50, cash_flow=180.0)
    res_cf = sr._evaluate_candidate_tracks(ev_cf, prop_cf, filter_config=cfg)
    assert res_cf["matched_tracks"] == ["high_cf"]

    # マルチトラック選抜で同一URLは重複せず1件に統合され、全トラックタグを保持する
    track_entries = [
        (res_multi["priority"], ev_multi, prop_multi, res_multi["reason"], res_multi),
        (res_cf["priority"], ev_cf, prop_cf, res_cf["reason"], res_cf),
    ]
    selected = sr._select_multi_track_recommendations(track_entries, filter_config=cfg)
    urls = [item[1].property_url for item in selected]
    assert len(urls) == len(set(urls)) == 2
    by_url = {item[1].property_url: item for item in selected}
    assert by_url[ev_multi.property_url][4]["matched_tracks"] == ["asset_bargain", "high_cf", "sekisan_over"]
    assert by_url[ev_cf.property_url][4]["matched_tracks"] == ["high_cf"]


def test_build_candidate_exclude_q_relaxes_first_stage_gate_when_non_bargain_tracks_enabled():
    cfg_default = rfc.get_default_recommendation_filter_config()
    q_default = sr._build_candidate_exclude_q(cfg_default)
    assert "is_first_stage_passed" not in str(q_default)

    cfg_bargain_only = rfc.validate_and_build_filter_config(
        {
            "tracks": {
                "high_cf": {"enabled": False},
                "sekisan_over": {"enabled": False},
                "price_drop": {"enabled": False},
            }
        }
    )
    q_only = sr._build_candidate_exclude_q(cfg_bargain_only)
    assert "is_first_stage_passed" in str(q_only)


def test_fetch_recommendation_candidates_includes_non_bargain_track_candidates_only():
    from package.models.evaluation import PropertyPriceHistory

    now = datetime.datetime.now(datetime.UTC)
    PropertyEvaluation.objects.filter(property_url__startswith="https://example.com/fetch2653/").delete()
    PropertyPriceHistory.objects.filter(property_url__startswith="https://example.com/fetch2653/").delete()
    try:
        ev_unqualified = PropertyEvaluation.objects.create(
            company="homes",
            property_type="investmentapartment",
            property_id=9101,
            property_url="https://example.com/fetch2653/unqualified",
            is_published=True,
            is_slack_notified=False,
            needs_recrawl=False,
            is_first_stage_passed=False,
            first_stage_predicted_price=4000,
            analyzed_at=now,
        )
        ev_high_cf = PropertyEvaluation.objects.create(
            company="kenbiya",
            property_type="investmentapartment",
            property_id=9102,
            property_url="https://example.com/fetch2653/high-cf",
            is_published=True,
            is_slack_notified=False,
            needs_recrawl=False,
            is_first_stage_passed=False,
            first_stage_predicted_price=5000,
            expected_net_yield=9.2,
            dscr=1.55,
            analyzed_at=now,
        )
        ev_sekisan = PropertyEvaluation.objects.create(
            company="rakumachi",
            property_type="investmentapartment",
            property_id=9103,
            property_url="https://example.com/fetch2653/sekisan",
            is_published=True,
            is_slack_notified=False,
            needs_recrawl=False,
            is_first_stage_passed=False,
            first_stage_predicted_price=6000,
            sekisan_ratio=128.0,
            analyzed_at=now,
        )
        ev_drop = PropertyEvaluation.objects.create(
            company="homes",
            property_type="mansion",
            property_id=9104,
            property_url="https://example.com/fetch2653/price-drop",
            is_published=True,
            is_slack_notified=False,
            needs_recrawl=False,
            is_first_stage_passed=False,
            first_stage_predicted_price=4800,
            analyzed_at=now,
        )
        PropertyPriceHistory.objects.create(
            property_url=ev_drop.property_url,
            company="homes",
            property_type="mansion",
            old_price=5200,
            new_price=4800,
            price_diff=-400,
        )
        cands = sr._fetch_recommendation_candidates(limit=500)
        urls = {c.property_url for c in cands}
        assert ev_unqualified.property_url not in urls
        assert ev_high_cf.property_url in urls
        assert ev_sekisan.property_url in urls
        assert ev_drop.property_url in urls
    finally:
        PropertyPriceHistory.objects.filter(property_url__startswith="https://example.com/fetch2653/").delete()
        PropertyEvaluation.objects.filter(property_url__startswith="https://example.com/fetch2653/").delete()


# ---------------------------------------------------------------------------
# 3. DB 永続化・ViewerPropertyIndex 同期・Viewer API 絞り込み＆集計
# ---------------------------------------------------------------------------


def test_viewer_index_sync_and_api_multi_track_filtering(viewer_client):
    clear_viewer_summary_cache()
    ViewerActiveProperty.objects.filter(page_url__startswith="https://example.com/vpi/").delete()
    PropertyEvaluation.objects.filter(property_url__startswith="https://example.com/vpi/").delete()
    now = datetime.datetime.now(datetime.UTC)

    try:
        # 1) 過去互換レコード（is_slack_notified=True だが pickup_tracks=[]）→ ["asset_bargain"] へ自動補完
        ev_legacy = PropertyEvaluation.objects.create(
            company="kenbiya",
            property_type="investmentapartment",
            property_id=1001,
            property_url="https://example.com/vpi/legacy",
            first_stage_predicted_price=6500,
            first_stage_p10_price=5800,
            total_investment_score=85.0,
            is_published=True,
            first_seen_at=now,
            is_slack_notified=True,
            slack_notified_at=now - datetime.timedelta(hours=2),
            recommendation_reason="【市場予測価格より 23.0% 割安】",
            pickup_tracks=[],
            primary_pickup_track="",
            analyzed_at=now,
        )
        prop_legacy = _make_prop(1001, pageUrl=ev_legacy.property_url)
        populate_evaluation_ssot_fields(ev_legacy, prop_legacy, now_utc=now)
        ev_legacy.save()
        sync_viewer_active_property_for_evaluation(ev_legacy, prop_legacy, now_utc=now)

        # 2) マルチトラック該当レコード（high_cf + sekisan_over）
        ev_multi = PropertyEvaluation.objects.create(
            company="kenbiya",
            property_type="investmentapartment",
            property_id=1002,
            property_url="https://example.com/vpi/multi",
            first_stage_predicted_price=5200,
            first_stage_p10_price=4800,
            expected_net_yield=8.6,
            dscr=1.45,
            cash_flow=150,
            sekisan_ratio=112.0,
            total_investment_score=88.0,
            is_published=True,
            first_seen_at=now,
            is_slack_notified=True,
            slack_notified_at=now - datetime.timedelta(hours=1),
            recommendation_reason="【💰高CF・高利回り / 🏦積算オーバー】",
            pickup_tracks=["high_cf", "sekisan_over"],
            primary_pickup_track="high_cf",
            analyzed_at=now,
        )
        prop_multi = _make_prop(1002, pageUrl=ev_multi.property_url)
        populate_evaluation_ssot_fields(ev_multi, prop_multi, now_utc=now)
        ev_multi.save()
        sync_viewer_active_property_for_evaluation(ev_multi, prop_multi, now_utc=now)

        idx_legacy = ViewerActiveProperty.objects.get(evaluation=ev_legacy)
        assert idx_legacy.pickup_tracks == ["asset_bargain"]
        assert idx_legacy.primary_pickup_track == "asset_bargain"

        idx_multi = ViewerActiveProperty.objects.get(evaluation=ev_multi)
        assert idx_multi.pickup_tracks == ["high_cf", "sekisan_over"]
        assert idx_multi.primary_pickup_track == "high_cf"

        # 全日次ピックアップ取得（未使用の summary.pickupTrackCounts 全件集計は Issue #2665 で廃止）
        clear_viewer_summary_cache()
        res_all = query_viewer_properties_indexed(
            user_email="admin@example.com",
            recommended_only=True,
            limit=50,
        )
        assert "pickupTrackCounts" not in res_all["summary"]
        assert res_all["summary"]["dailyPicksCount"] >= 2

        # sekisan_over（副タグ）指定でも ev_multi がヒットすること
        res_sekisan = query_viewer_properties_indexed(
            user_email="admin@example.com",
            recommended_only=True,
            pickup_track="sekisan_over",
            limit=50,
        )
        hit_urls = [it["pageUrl"] for it in res_sekisan["items"]]
        assert ev_multi.property_url in hit_urls
        assert ev_legacy.property_url not in hit_urls

        # Flask HTTP API 経由の検証
        headers = {"X-API-KEY": "test-api-key", "X-Viewer-User-Email": "admin@example.com"}
        resp = viewer_client.get(
            "/api/viewer/properties?recommended_only=true&pickup_track=high_cf",
            headers=headers,
        )
        assert resp.status_code == 200
        body = resp.get_json()
        assert any(
            it["pageUrl"] == ev_multi.property_url and it["pickupTracks"] == ["high_cf", "sekisan_over"]
            for it in body["items"]
        )
        assert "pickupTrackCounts" not in body["summary"]

        # Recommendation Filters API 経由での tracks 取得・保存検証
        f_get = viewer_client.get("/api/viewer/recommendation-filters", headers=headers)
        assert f_get.status_code == 200
        f_body = f_get.get_json()
        assert "tracks" in f_body["config"]
        assert "tracks" in f_body["schema"]
        assert "track_fields" in f_body["schema"]

        f_patch = viewer_client.patch(
            "/api/viewer/recommendation-filters",
            headers=headers,
            json={
                "config": {"tracks": {"high_cf": {"stage2_quota": 3, "min_dscr": 1.35}}},
                "expected_version": f_body["version"],
                "note": "Issue #2653 track tuning",
            },
        )
        assert f_patch.status_code == 200
        p_body = f_patch.get_json()
        assert p_body["config"]["tracks"]["high_cf"]["stage2_quota"] == 3
        assert p_body["config"]["tracks"]["high_cf"]["min_dscr"] == pytest.approx(1.35)
    finally:
        PropertyEvaluation.objects.filter(property_url__startswith="https://example.com/vpi/").delete()
        from package.models.recommendation_filter_config import RecommendationFilterConfig

        RecommendationFilterConfig.objects.all().delete()
        clear_viewer_summary_cache()
