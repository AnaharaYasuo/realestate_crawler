"""
Issue #2732: ViewerActiveProperty の is_site_pickup フラグ・複合インデックス最適化、
巨大 LOB (.defer) 除外、および GET /api/viewer/properties ゼロ COUNT(*) 設計の TDD テスト
"""

from __future__ import annotations

import datetime
import importlib

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from package.ml import recommendation_filter_config as rfc
from package.ml.site_pickup_selector import refresh_site_pickup_tracks
from package.ml.viewer_active_sync import sync_viewer_active_property_for_evaluation
from package.ml.viewer_service import (
    VIEWER_READ_SOURCE_ACTIVE,
    clear_viewer_summary_cache,
    count_properties_for_profile,
    query_viewer_properties_indexed,
)
from package.models.evaluation import PropertyEvaluation
from package.models.viewer import ViewerActiveProperty, ViewerPropertyTriage


@pytest.fixture(autouse=True)
def _clean_tables():
    clear_viewer_summary_cache()
    ViewerPropertyTriage.objects.all().delete()
    ViewerActiveProperty.objects.all().delete()
    PropertyEvaluation.objects.all().delete()
    yield
    clear_viewer_summary_cache()
    ViewerPropertyTriage.objects.all().delete()
    ViewerActiveProperty.objects.all().delete()
    PropertyEvaluation.objects.all().delete()


def test_viewer_active_property_has_is_site_pickup_and_strictly_3_indexes():
    """ViewerActiveProperty に is_site_pickup があり、インデックスは PK + 複合 2 本の計 3 本厳守。"""
    field_names = {f.name for f in ViewerActiveProperty._meta.fields}
    assert "is_site_pickup" in field_names

    for field in ViewerActiveProperty._meta.fields:
        if field.primary_key:
            continue
        assert field.db_index is False, f"{field.name} must not define db_index=True"

    idx_map = {idx.name: tuple(idx.fields) for idx in ViewerActiveProperty._meta.indexes}
    assert idx_map == {
        "vap_daily_picks_idx": (
            "is_anomaly",
            "is_site_pickup",
            "is_slack_notified",
            "slack_notified_at",
            "total_investment_score",
        ),
        "vap_score_idx": ("is_anomaly", "total_investment_score"),
    }


def test_migration_0086_is_idempotent_and_backfills_is_site_pickup():
    """Migration 0086 の forwards を連続 2 回実行しても冪等に完走し、is_site_pickup がバックフィルされること。"""
    now = datetime.datetime.now(datetime.UTC)
    ev = PropertyEvaluation.objects.create(
        company="kenbiya",
        property_type="investmentapartment",
        property_id=273201,
        property_url="https://example.com/2732/mig-1",
        is_published=True,
        is_slack_notified=True,
        primary_pickup_track="asset_bargain",
        analyzed_at=now,
    )
    ViewerActiveProperty.objects.create(
        evaluation=ev,
        company="kenbiya",
        property_type="invest_apartment",
        property_id=273201,
        property_name="バックフィル確認物件",
        page_url=ev.property_url,
        price_man=5000,
        is_slack_notified=True,
        primary_pickup_track="asset_bargain",
        is_site_pickup=False,
    )

    mig = importlib.import_module("package.migrations.0086_add_viewer_active_is_site_pickup")
    with connection.schema_editor() as schema_editor:
        mig.apply_issue_2732_schema_forwards(None, schema_editor)
        mig.apply_issue_2732_schema_forwards(None, schema_editor)

    refreshed = ViewerActiveProperty.objects.get(evaluation_id=ev.id)
    assert refreshed.is_site_pickup is True


def test_sync_and_site_pickup_selector_maintain_is_site_pickup_flag():
    """sync_viewer_active_property_for_evaluation と refresh_site_pickup_tracks が is_site_pickup を維持すること。"""
    now = datetime.datetime.now(datetime.UTC)
    ev_slack = PropertyEvaluation.objects.create(
        company="mitsui",
        property_type="mansion",
        property_id=273210,
        property_url="https://example.com/2732/slack",
        is_published=True,
        first_seen_at=now,
        is_slack_notified=True,
        slack_notified_at=now,
        pickup_tracks=["asset_bargain"],
        primary_pickup_track="asset_bargain",
        analyzed_at=now,
    )
    row_slack = sync_viewer_active_property_for_evaluation(
        ev_slack, compute_dcf_breakdown=False, now_utc=now
    )
    assert row_slack is not None
    assert row_slack.is_site_pickup is True

    ev_plain = PropertyEvaluation.objects.create(
        company="kenbiya",
        property_type="investmentapartment",
        property_id=273211,
        property_url="https://example.com/2732/plain",
        is_published=True,
        first_seen_at=now,
        is_slack_notified=False,
        analyzed_at=now,
    )
    row_plain = sync_viewer_active_property_for_evaluation(
        ev_plain, compute_dcf_breakdown=False, now_utc=now
    )
    assert row_plain is not None
    assert row_plain.is_site_pickup is False

    # サイト用ピックアップ該当行（高CF上位）に更新されたら is_site_pickup=True になること
    ViewerActiveProperty.objects.filter(evaluation_id=ev_plain.id).update(
        price_man=5000,
        prefecture="神奈川県",
        city="横浜市",
        expected_net_yield_pct=15.0,
        dscr=1.60,
        annual_cf_man=200.0,
        total_investment_score=85.0,
    )
    cfg = rfc.validate_and_build_filter_config({"tracks": {"high_cf": {"site_top_percentile": 50.0}}})
    refresh_site_pickup_tracks(model_cls=ViewerActiveProperty, filter_config=cfg)

    refreshed_plain = ViewerActiveProperty.objects.get(evaluation_id=ev_plain.id)
    assert refreshed_plain.primary_pickup_track == "high_cf"
    assert refreshed_plain.is_site_pickup is True


def test_query_viewer_properties_active_issues_zero_count_sql_and_defers_lobs():
    """
    ViewerActiveProperty 参照時:
      1. tab='all' および tab='daily_picks' で COUNT(*) SQL を一切発行しない（0 回）
      2. tab='daily_picks' は is_site_pickup=1 の等価条件を使い OR NOT (primary_pickup_track) を使わない
      3. 一覧クエリで dcf_breakdown_json を除外し、tab='all' では AI レポート 10 列も除外する
    """
    now = datetime.datetime.now(datetime.UTC)
    ev1 = PropertyEvaluation.objects.create(
        company="kenbiya",
        property_type="investmentapartment",
        property_id=273220,
        property_url="https://example.com/2732/q-1",
        is_published=True,
        analyzed_at=now,
    )
    ViewerActiveProperty.objects.create(
        evaluation=ev1,
        company="kenbiya",
        property_type="invest_apartment",
        property_id=273220,
        property_name="ピックアップ物件",
        page_url=ev1.property_url,
        price_man=5000,
        total_investment_score=90.0,
        price_drop_count=1,
        is_published=True,
        is_anomaly=False,
        is_slack_notified=True,
        slack_notified_at=now,
        pickup_tracks=["asset_bargain"],
        primary_pickup_track="asset_bargain",
        is_site_pickup=True,
        dcf_breakdown_json={"dcf_theoretical_price_man": 6000},
        ai_evaluation_summary="優良サマリー",
        danchou_comment="団長コメント",
    )

    ev2 = PropertyEvaluation.objects.create(
        company="kenbiya",
        property_type="investmentapartment",
        property_id=273221,
        property_url="https://example.com/2732/q-2",
        is_published=True,
        analyzed_at=now,
    )
    ViewerActiveProperty.objects.create(
        evaluation=ev2,
        company="kenbiya",
        property_type="invest_apartment",
        property_id=273221,
        property_name="通常物件",
        page_url=ev2.property_url,
        price_man=4800,
        total_investment_score=75.0,
        is_published=True,
        is_anomaly=False,
        is_slack_notified=False,
        is_site_pickup=False,
        dcf_breakdown_json={"dcf_theoretical_price_man": 4900},
        ai_evaluation_summary="通常サマリー",
    )

    # 1. 通常一覧 (limit=200)
    with CaptureQueriesContext(connection) as ctx_all:
        res_all = query_viewer_properties_indexed(
            user_email="",
            limit=200,
            tab="all",
            read_source=VIEWER_READ_SOURCE_ACTIVE,
        )
    sqls_all = [q["sql"] for q in ctx_all.captured_queries]
    assert not any("COUNT(" in s.upper() for s in sqls_all), f"Unexpected COUNT(*) SQL: {sqls_all}"
    vap_sqls_all = [s for s in sqls_all if "viewer_active_property" in s]
    assert vap_sqls_all
    assert all("dcf_breakdown_json" not in s for s in vap_sqls_all)
    assert all("ai_evaluation_summary" not in s for s in vap_sqls_all)
    assert all("danchou_comment" not in s for s in vap_sqls_all)
    assert len(res_all["items"]) == 2
    assert res_all["summary"]["dailyPicksCount"] == 1
    assert res_all["summary"]["todayDailyPicksCount"] == 1
    assert res_all["summary"]["latestSlackNotifiedAt"] is not None
    assert res_all["summary"]["priceDroppedCount"] == 1

    # 2. ピックアップ一覧 (recommended_only=True)
    with CaptureQueriesContext(connection) as ctx_picks:
        res_picks = query_viewer_properties_indexed(
            user_email="",
            limit=100,
            recommended_only=True,
            read_source=VIEWER_READ_SOURCE_ACTIVE,
        )
    sqls_picks = [q["sql"] for q in ctx_picks.captured_queries]
    assert not any("COUNT(" in s.upper() for s in sqls_picks), f"Unexpected COUNT(*) SQL: {sqls_picks}"
    vap_sqls_picks = [s for s in sqls_picks if "viewer_active_property" in s]
    assert vap_sqls_picks
    assert all("dcf_breakdown_json" not in s for s in vap_sqls_picks)
    assert any("is_site_pickup" in s for s in vap_sqls_picks)
    assert not any("primary_pickup_track" in s.split("WHERE", 1)[-1] for s in vap_sqls_picks if "WHERE" in s)
    assert len(res_picks["items"]) == 1
    assert res_picks["items"][0]["id"] == ev1.id
    assert res_picks["items"][0]["aiReport"]["summary"] == "優良サマリー"
    assert res_picks["summary"]["dailyPicksCount"] == 1


def test_count_properties_for_profile_defers_heavy_lobs():
    """POST /api/viewer/properties/count でも dcf_breakdown_json / AI レポート列を読み込まないこと。"""
    now = datetime.datetime.now(datetime.UTC)
    ev = PropertyEvaluation.objects.create(
        company="kenbiya",
        property_type="investmentapartment",
        property_id=273230,
        property_url="https://example.com/2732/count-1",
        is_published=True,
        analyzed_at=now,
    )
    ViewerActiveProperty.objects.create(
        evaluation=ev,
        company="kenbiya",
        property_type="invest_apartment",
        property_id=273230,
        property_name="シミュレーション物件",
        page_url=ev.property_url,
        price_man=5000,
        prefecture="東京都",
        expected_net_yield_pct=9.0,
        dscr=1.4,
        is_published=True,
        is_anomaly=False,
        dcf_breakdown_json={"dcf_theoretical_price_man": 5500},
        ai_evaluation_summary="不要な長文",
    )

    with CaptureQueriesContext(connection) as ctx:
        res = count_properties_for_profile({"constraints": {}, "criteria": {}})
    sqls = [q["sql"] for q in ctx.captured_queries if "viewer_active_property" in q["sql"]]
    assert sqls
    assert all("dcf_breakdown_json" not in s for s in sqls)
    assert all("ai_evaluation_summary" not in s for s in sqls)
    assert res["totalActiveMarketCount"] == 1
