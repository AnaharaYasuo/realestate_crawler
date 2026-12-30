"""Issue #2696: サイト用ピックアップ上限撤廃（絶対品質ライン × トラック内上位 P%）と Slack 2 層分離テスト"""

from __future__ import annotations

import datetime

import pytest
from package.ml import recommendation_filter_config as rfc
from package.ml.site_pickup_selector import (
    refresh_site_pickup_tracks,
    select_top_percentile_ids,
)
from package.ml.viewer_service import (
    VIEWER_READ_SOURCE_ACTIVE,
    clear_viewer_summary_cache,
    query_viewer_properties_indexed,
)
from package.models.evaluation import PropertyEvaluation
from package.models.viewer import ViewerActiveProperty


def test_site_top_percentile_config_defaults_and_validation():
    cfg = rfc.get_default_recommendation_filter_config()
    for tid in rfc.TRACK_ORDER:
        tcfg = cfg.get_track(tid)
        assert tcfg is not None
        assert tcfg.site_top_percentile == pytest.approx(5.0)

    updated = rfc.validate_and_build_filter_config(
        {"tracks": {"high_cf": {"site_top_percentile": 10.0}}}
    )
    assert updated.get_track("high_cf").site_top_percentile == pytest.approx(10.0)
    assert updated.get_track("asset_bargain").site_top_percentile == pytest.approx(5.0)

    with pytest.raises(rfc.FilterConfigValidationError):
        rfc.validate_and_build_filter_config({"tracks": {"high_cf": {"site_top_percentile": 0.1}}})

    with pytest.raises(rfc.FilterConfigValidationError):
        rfc.validate_and_build_filter_config({"tracks": {"high_cf": {"site_top_percentile": 80.0}}})

    schema = rfc.get_recommendation_filter_schema()
    track_field_keys = [f["key"] for f in schema["track_fields"]]
    assert "site_top_percentile" in track_field_keys


def test_select_top_percentile_ids_has_no_fixed_cap_and_includes_ties():
    # 100件の母集団で上位 5% -> 5件（同点含む）
    items_100 = [(i, float(i)) for i in range(1, 101)]
    sel_5, cutoff = select_top_percentile_ids(items_100, 5.0)
    assert sel_5 == {96, 97, 98, 99, 100}
    assert cutoff == pytest.approx(96.0)

    # 200件の母集団で上位 5% -> 10件（Stage 2 の 2件上限に縛られない）
    items_200 = [(i, float(i)) for i in range(1, 201)]
    sel_200, _ = select_top_percentile_ids(items_200, 5.0)
    assert len(sel_200) == 10

    # タイ（同点）は全員含める
    tied = [(1, 10.0), (2, 10.0), (3, 10.0), (4, 5.0)]
    sel_tied, cutoff_tied = select_top_percentile_ids(tied, 25.0)
    assert cutoff_tied == pytest.approx(10.0)
    assert sel_tied == {1, 2, 3}


def test_refresh_site_pickup_tracks_hybrid_absolute_and_percentile_and_viewer_api():
    clear_viewer_summary_cache()
    prefix = "https://example.com/site2696/"
    ViewerActiveProperty.objects.filter(page_url__startswith=prefix).delete()
    PropertyEvaluation.objects.filter(property_url__startswith=prefix).delete()
    now = datetime.datetime.now(datetime.UTC)

    try:
        # 20件の「絶対品質ライン通過・高CF物件」を作成（上位 10% = 上位2件だけ選ばれる想定）
        created_high_cf_ids: list[int] = []
        for idx in range(20):
            ev = PropertyEvaluation.objects.create(
                company="kenbiya",
                property_type="investmentapartment",
                property_id=9600 + idx,
                property_url=f"{prefix}cf-{idx}",
                first_stage_predicted_price=5000,
                is_published=True,
                is_slack_notified=False,
                analyzed_at=now,
            )
            ViewerActiveProperty.objects.create(
                evaluation=ev,
                company="kenbiya",
                property_type="invest_apartment",
                property_id=9600 + idx,
                property_name=f"高CFアパート{idx}",
                page_url=ev.property_url,
                price_man=5000,
                prefecture="神奈川県",
                city="横浜市",
                expected_net_yield_pct=8.0 + idx * 0.5,  # 8.0% .. 17.5%
                dscr=1.40,
                annual_cf_man=120.0,
                total_investment_score=70.0 + idx,
                is_published=True,
                is_anomaly=False,
                is_slack_notified=False,
            )
            created_high_cf_ids.append(ev.id)

        # 重大リスクありの高利回り物件は絶対品質ガードで除外されること
        ev_risky = PropertyEvaluation.objects.create(
            company="kenbiya",
            property_type="investmentapartment",
            property_id=9690,
            property_url=f"{prefix}cf-risky",
            first_stage_predicted_price=5000,
            is_published=True,
            is_slack_notified=False,
            analyzed_at=now,
        )
        ViewerActiveProperty.objects.create(
            evaluation=ev_risky,
            company="kenbiya",
            property_type="invest_apartment",
            property_id=9690,
            property_name="再建築不可アパート",
            page_url=ev_risky.property_url,
            price_man=5000,
            prefecture="神奈川県",
            city="横浜市",
            expected_net_yield_pct=25.0,
            dscr=2.50,
            annual_cf_man=500.0,
            is_published=True,
            is_anomaly=False,
            is_unbuildable=True,
            is_slack_notified=False,
        )

        # 既存の Slack 厳選物件（is_slack_notified=True）は必ず保持されること
        ev_slack = PropertyEvaluation.objects.create(
            company="mitsui",
            property_type="mansion",
            property_id=9691,
            property_url=f"{prefix}slack-picked",
            first_stage_predicted_price=6000,
            is_published=True,
            is_slack_notified=True,
            slack_notified_at=now,
            pickup_tracks=["asset_bargain"],
            primary_pickup_track="asset_bargain",
            analyzed_at=now,
        )
        ViewerActiveProperty.objects.create(
            evaluation=ev_slack,
            company="mitsui",
            property_type="mansion",
            property_id=9691,
            property_name="Slack厳選マンション",
            page_url=ev_slack.property_url,
            price_man=4800,
            prefecture="東京都",
            city="港区",
            p10_discount_pct=20.0,
            total_investment_score=88.0,
            is_published=True,
            is_anomaly=False,
            is_slack_notified=True,
            slack_notified_at=now,
            pickup_tracks=["asset_bargain"],
            primary_pickup_track="asset_bargain",
        )

        cfg = rfc.validate_and_build_filter_config(
            {"tracks": {"high_cf": {"site_top_percentile": 10.0}}}
        )
        res = refresh_site_pickup_tracks(model_cls=ViewerActiveProperty, filter_config=cfg)
        assert res["tracks"]["high_cf"]["qualified_count"] == 20
        assert res["tracks"]["high_cf"]["selected_count"] == 2

        top_two_ids = set(created_high_cf_ids[-2:])
        for eid in created_high_cf_ids:
            row = ViewerActiveProperty.objects.get(evaluation_id=eid)
            if eid in top_two_ids:
                assert "high_cf" in (row.pickup_tracks or [])
                assert row.primary_pickup_track == "high_cf"
            else:
                assert row.pickup_tracks == []
                assert row.primary_pickup_track == ""

        # 再建築不可物件は除外されていること
        risky_row = ViewerActiveProperty.objects.get(evaluation_id=ev_risky.id)
        assert risky_row.pickup_tracks == []

        # Viewer API の daily_picks タブで Slack 厳選 + サイト上位 P% の両方が取得でき、
        # Slack 厳選物件が先頭・isSlackNotified=True で区別できること
        api_res = query_viewer_properties_indexed(
            user_email="owner@example.com",
            tab="daily_picks",
            limit=50,
            read_source=VIEWER_READ_SOURCE_ACTIVE,
        )
        items = api_res["items"]
        urls = [it["pageUrl"] for it in items]
        assert ev_slack.property_url in urls
        assert f"{prefix}cf-19" in urls
        assert f"{prefix}cf-18" in urls
        assert f"{prefix}cf-0" not in urls

        by_url = {it["pageUrl"]: it for it in items}
        assert by_url[ev_slack.property_url]["isSlackNotified"] is True
        assert by_url[ev_slack.property_url]["isDailyPick"] is True
        assert by_url[f"{prefix}cf-19"]["isSlackNotified"] is False
        assert by_url[f"{prefix}cf-19"]["isDailyPick"] is True
        assert "high_cf" in by_url[f"{prefix}cf-19"]["pickupTracks"]

        # Slack 厳選物件がサイトピックアップより先頭に並ぶこと
        assert urls.index(ev_slack.property_url) < urls.index(f"{prefix}cf-19")
    finally:
        ViewerActiveProperty.objects.filter(page_url__startswith=prefix).delete()
        PropertyEvaluation.objects.filter(property_url__startswith=prefix).delete()
