"""
Issue #2665: ViewerPropertyIndex の index_merge 誤爆解消・複合インデックス最適化・
事前計算サマリースナップショット (ViewerSummarySnapshot)・single-flight キャッシュのユニットテスト (TDD)
"""

from __future__ import annotations

import datetime
import importlib
import threading
import time
from unittest.mock import patch

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from package.ml.viewer_service import (
    _get_global_viewer_summary,
    _get_summary_cache_ttl_seconds,
    clear_viewer_summary_cache,
    query_viewer_properties_indexed,
    refresh_viewer_summary_snapshot,
)
from package.models.evaluation import PropertyEvaluation
from package.models.viewer import ViewerPropertyIndex, ViewerSummarySnapshot


@pytest.fixture(autouse=True)
def _clean_viewer_tables(monkeypatch):
    monkeypatch.delenv("VIEWER_SUMMARY_CACHE_TTL_SECONDS", raising=False)
    clear_viewer_summary_cache()
    ViewerSummarySnapshot.objects.all().delete()
    ViewerPropertyIndex.objects.all().delete()
    PropertyEvaluation.objects.all().delete()
    yield
    clear_viewer_summary_cache()
    ViewerSummarySnapshot.objects.all().delete()


def _make_index_row(
    idx_num: int,
    *,
    score: float | None = 80.0,
    is_anomaly: bool = False,
    is_slack_notified: bool = False,
    slack_notified_at: datetime.datetime | None = None,
    pickup_tracks: list[str] | None = None,
    primary_pickup_track: str = "",
) -> ViewerPropertyIndex:
    ev = PropertyEvaluation.objects.create(
        company="kenbiya",
        property_type="invest_apartment",
        property_id=950000 + idx_num,
        property_url=f"https://example.com/issue-2665/{idx_num}",
        is_published=True,
        total_investment_score=score,
        is_slack_notified=is_slack_notified,
        slack_notified_at=slack_notified_at,
        pickup_tracks=pickup_tracks if pickup_tracks is not None else [],
        primary_pickup_track=primary_pickup_track,
    )
    return ViewerPropertyIndex.objects.create(
        evaluation=ev,
        company="kenbiya",
        property_type="invest_apartment",
        property_id=ev.property_id,
        property_name=f"最適化テスト物件{idx_num}",
        page_url=ev.property_url,
        price_man=5000,
        total_investment_score=score,
        is_published=True,
        is_anomaly=is_anomaly,
        is_slack_notified=is_slack_notified,
        slack_notified_at=slack_notified_at,
        pickup_tracks=pickup_tracks if pickup_tracks is not None else [],
        primary_pickup_track=primary_pickup_track,
    )


def test_viewer_property_index_removes_redundant_boolean_single_indexes_and_adds_score_idx():
    """単一 Boolean インデックス 3 本が削除され、全種別スコア複合インデックスが追加されていること。"""
    for field_name in ("is_published", "is_anomaly", "is_slack_notified"):
        field = ViewerPropertyIndex._meta.get_field(field_name)
        assert field.db_index is False, f"{field_name} should not have db_index=True"

    idx_map = {idx.name: list(idx.fields) for idx in ViewerPropertyIndex._meta.indexes}
    assert idx_map.get("vpi_pub_anom_score_idx") == [
        "is_published",
        "is_anomaly",
        "total_investment_score",
    ]
    assert idx_map.get("vpi_pub_anom_type_score_idx") == [
        "is_published",
        "is_anomaly",
        "property_type",
        "total_investment_score",
    ]
    assert idx_map.get("vpi_daily_picks_idx") == [
        "is_published",
        "is_anomaly",
        "is_slack_notified",
        "slack_notified_at",
    ]
    assert ViewerSummarySnapshot._meta.db_table == "viewer_summary_snapshot"


def test_migration_0081_is_idempotent_on_sqlite():
    """Migration 0081 の forwards を複数回実行してもエラーにならず冪等に完走すること。"""
    mig = importlib.import_module(
        "package.migrations.0081_optimize_viewer_indexes_and_summary_snapshot"
    )
    with connection.schema_editor() as schema_editor:
        mig.apply_issue_2665_schema_forwards(None, schema_editor)
        mig.apply_issue_2665_schema_forwards(None, schema_editor)

    with connection.cursor() as cursor:
        constraints = connection.introspection.get_constraints(cursor, "viewer_property_index")
        tables = {t.name for t in connection.introspection.get_table_list(cursor)}

    assert "viewer_summary_snapshot" in tables
    assert "vpi_pub_anom_score_idx" in constraints
    single_bool_indexes = [
        name
        for name, info in constraints.items()
        if info.get("index")
        and not info.get("primary_key")
        and info.get("columns") in (["is_published"], ["is_anomaly"], ["is_slack_notified"])
    ]
    assert single_bool_indexes == []


def test_refresh_viewer_summary_snapshot_and_zero_scan_read():
    """スナップショット更新後の API 読み出しは 1 行 SELECT のみで COUNT(*)/pickup_tracks 走査ゼロであること。"""
    now_utc = datetime.datetime.now(datetime.UTC)
    yesterday = now_utc - datetime.timedelta(days=2)
    _make_index_row(
        1,
        is_slack_notified=True,
        slack_notified_at=now_utc,
        pickup_tracks=["asset_bargain", "high_cf"],
        primary_pickup_track="asset_bargain",
    )
    _make_index_row(
        2,
        is_slack_notified=True,
        slack_notified_at=yesterday,
        pickup_tracks=["sekisan_over"],
        primary_pickup_track="sekisan_over",
    )
    _make_index_row(3, is_anomaly=True)

    saved = refresh_viewer_summary_snapshot()
    assert saved["quarantined_count"] == 1
    assert saved["daily_picks_count"] == 2
    assert saved["today_daily_picks_count"] == 1
    assert saved["pickup_track_counts"] == {
        "asset_bargain": 1,
        "high_cf": 1,
        "sekisan_over": 1,
        "price_drop": 0,
    }

    clear_viewer_summary_cache()
    with CaptureQueriesContext(connection) as ctx:
        res = query_viewer_properties_indexed(user_email="", limit=10)

    sqls = [q["sql"] for q in ctx.captured_queries]
    assert any("viewer_summary_snapshot" in s for s in sqls)
    assert not any("COUNT(" in s.upper() and "viewer_property_index" in s for s in sqls)
    assert not any("pickup_tracks" in s and "viewer_property_index" in s and "LIMIT" not in s.upper() for s in sqls)
    assert res["summary"]["dailyPicksCount"] == 2
    assert res["summary"]["todayDailyPicksCount"] == 1
    assert res["summary"]["quarantinedAnomalyCount"] == 1
    assert res["summary"]["pickupTrackCounts"] == {
        "asset_bargain": 1,
        "high_cf": 1,
        "sekisan_over": 1,
        "price_drop": 0,
    }


def test_snapshot_resets_today_count_on_jst_date_rollover():
    """前日 JST のスナップショットを翌日読み出した場合、DB再集計なしで today_daily_picks_count が 0 になること。"""
    ViewerSummarySnapshot.objects.update_or_create(
        id=1,
        defaults={
            "quarantined_count": 5,
            "daily_picks_count": 120,
            "today_daily_picks_count": 8,
            "latest_notified_at": datetime.datetime(2026, 12, 29, 10, 0, tzinfo=datetime.UTC),
            "pickup_track_counts_json": {
                "asset_bargain": 100,
                "high_cf": 15,
                "sekisan_over": 3,
                "price_drop": 2,
            },
            "snapshot_jst_date": "2020-01-01",
        },
    )
    summary = _get_global_viewer_summary(ViewerPropertyIndex.objects.filter(is_published=True))
    assert summary["daily_picks_count"] == 120
    assert summary["today_daily_picks_count"] == 0
    assert summary["pickup_track_counts"]["high_cf"] == 15


def test_global_viewer_summary_single_flight_prevents_thundering_herd(monkeypatch):
    """キャッシュミス時に複数スレッドが同時到着しても DB 読み込みが 1 回のみ実行されること。"""
    monkeypatch.setenv("VIEWER_SUMMARY_CACHE_TTL_SECONDS", "60")
    clear_viewer_summary_cache()

    call_count = 0
    entered = threading.Event()

    def slow_loader(_base_published):
        nonlocal call_count
        call_count += 1
        entered.set()
        time.sleep(0.15)
        return {
            "quarantined_count": 1,
            "daily_picks_count": 2,
            "today_daily_picks_count": 1,
            "latest_notified_at": None,
            "pickup_track_counts": {
                "asset_bargain": 2,
                "high_cf": 0,
                "sekisan_over": 0,
                "price_drop": 0,
            },
        }

    results = []
    barrier = threading.Barrier(2)

    def worker():
        barrier.wait()
        results.append(_get_global_viewer_summary(ViewerPropertyIndex.objects.filter(is_published=True)))

    with patch("package.ml.viewer_service._load_or_compute_global_summary", side_effect=slow_loader):
        t1 = threading.Thread(target=worker)
        t2 = threading.Thread(target=worker)
        t1.start()
        t2.start()
        t1.join(timeout=5)
        t2.join(timeout=5)

    assert len(results) == 2
    assert call_count == 1
    assert results[0]["daily_picks_count"] == 2
    assert results[1]["daily_picks_count"] == 2


def test_summary_cache_ttl_uses_pytest_current_test_env_not_sys_modules(monkeypatch):
    """本番相当 (PYTEST_CURRENT_TEST 未設定) では sys.modules に pytest があっても 300 秒 TTL が有効なこと。"""
    monkeypatch.delenv("VIEWER_SUMMARY_CACHE_TTL_SECONDS", raising=False)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    assert _get_summary_cache_ttl_seconds() == 300.0

    monkeypatch.setenv("PYTEST_CURRENT_TEST", "tests/unit/test_dummy.py::test_x")
    assert _get_summary_cache_ttl_seconds() == 0.0


def test_run_daily_delta_sync_triggers_summary_snapshot_refresh():
    """run_daily_delta_sync 完了時に ViewerSummarySnapshot リフレッシュが呼ばれること。"""
    from scripts.maintenance import backfill_viewer_property_index as bf

    with (
        patch.object(bf, "reconcile_delisted_viewer_index", return_value=0),
        patch.object(bf, "sync_missing_or_revived_viewer_index", return_value=0),
        patch.object(bf, "sync_delta_viewer_index", return_value=0),
        patch.object(bf, "increment_stale_days_on_market", return_value=0),
        patch("package.ml.viewer_service.refresh_viewer_summary_snapshot") as mock_refresh,
    ):
        mock_refresh.return_value = {"daily_picks_count": 0, "today_daily_picks_count": 0}
        bf.run_daily_delta_sync()

    mock_refresh.assert_called_once()


def test_send_recommendations_snapshot_refresh_helper():
    """send_recommendations バッチ完了ヘルパーは sent_count>0 かつ index 存在時のみ更新すること。"""
    from scripts.ops import send_recommendations as sr

    assert sr._refresh_viewer_summary_snapshot_after_batch(0) is False
    assert sr._refresh_viewer_summary_snapshot_after_batch(1) is False  # index empty

    _make_index_row(10, is_slack_notified=True)
    assert sr._refresh_viewer_summary_snapshot_after_batch(1) is True
    snap = ViewerSummarySnapshot.objects.get(id=1)
    assert snap.daily_picks_count == 1


