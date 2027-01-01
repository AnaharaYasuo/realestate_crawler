"""
Issue #2665: 未使用 pickupTrackCounts 集計廃止・冗長単一 Boolean インデックス 3 本削除・
single-flight TTL キャッシュ堅牢化のユニットテスト
"""

from __future__ import annotations

import datetime
import threading
import time
from unittest.mock import patch

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from package.ml import viewer_service
from package.ml.viewer_service import (
    _get_global_viewer_summary,
    _get_summary_cache_ttl_seconds,
    clear_viewer_summary_cache,
    query_viewer_properties_indexed,
)
from package.models.evaluation import PropertyEvaluation
from package.models.viewer import ViewerActiveProperty


@pytest.fixture(autouse=True)
def _clean_viewer_tables(monkeypatch):
    monkeypatch.delenv("VIEWER_SUMMARY_CACHE_TTL_SECONDS", raising=False)
    clear_viewer_summary_cache()
    ViewerActiveProperty.objects.all().delete()
    PropertyEvaluation.objects.all().delete()
    yield
    clear_viewer_summary_cache()


def _make_active_row(
    idx_num: int,
    *,
    score: float | None = 80.0,
    is_anomaly: bool = False,
    is_slack_notified: bool = False,
    slack_notified_at: datetime.datetime | None = None,
    pickup_tracks: list[str] | None = None,
    primary_pickup_track: str = "",
) -> ViewerActiveProperty:
    now = datetime.datetime.now(datetime.UTC)
    ev = PropertyEvaluation.objects.create(
        company="kenbiya",
        property_type="invest_apartment",
        property_id=955000 + idx_num,
        property_url=f"https://example.com/issue-2665/{idx_num}",
        is_published=True,
        first_seen_at=now,
        total_investment_score=score,
        is_slack_notified=is_slack_notified,
        slack_notified_at=slack_notified_at,
        pickup_tracks=pickup_tracks if pickup_tracks is not None else [],
        primary_pickup_track=primary_pickup_track,
    )
    return ViewerActiveProperty.objects.create(
        evaluation=ev,
        company="kenbiya",
        property_type="invest_apartment",
        property_id=ev.property_id,
        property_name=f"最適化テスト物件{idx_num}",
        page_url=ev.property_url,
        price_man=5000,
        total_investment_score=score,
        is_published=True,
        first_seen_at=now,
        is_anomaly=is_anomaly,
        is_slack_notified=is_slack_notified,
        slack_notified_at=slack_notified_at,
        pickup_tracks=pickup_tracks if pickup_tracks is not None else [],
        primary_pickup_track=primary_pickup_track,
        is_site_pickup=bool(is_slack_notified or primary_pickup_track),
    )


def test_pickup_track_counts_and_full_scan_query_are_removed():
    """未使用の pickupTrackCounts 変数と 11,000 行全件取得クエリが完全に廃止されていること。"""
    assert not hasattr(viewer_service, "_compute_pickup_track_counts")

    now_utc = datetime.datetime.now(datetime.UTC)
    _make_active_row(
        1,
        is_slack_notified=True,
        slack_notified_at=now_utc,
        pickup_tracks=["asset_bargain", "high_cf"],
        primary_pickup_track="asset_bargain",
    )

    with CaptureQueriesContext(connection) as ctx:
        res = query_viewer_properties_indexed(user_email="", limit=10)

    sqls = [q["sql"] for q in ctx.captured_queries]
    assert "pickupTrackCounts" not in res["summary"]
    assert res["summary"]["dailyPicksCount"] == 1
    assert not any(
        "pickup_tracks" in s and "viewer_active_property" in s and "LIMIT" not in s.upper()
        for s in sqls
    )


def test_global_viewer_summary_single_flight_prevents_thundering_herd(monkeypatch):
    """キャッシュミス時に複数スレッドが同時到着しても DB 集計が 1 回のみ実行されること。"""
    monkeypatch.setenv("VIEWER_SUMMARY_CACHE_TTL_SECONDS", "60")
    clear_viewer_summary_cache()

    call_count = 0

    def slow_compute(_base_published):
        nonlocal call_count
        call_count += 1
        time.sleep(0.15)
        return {
            "quarantined_count": 1,
            "daily_picks_count": 2,
            "today_daily_picks_count": 1,
            "latest_notified_at": None,
        }

    results = []
    barrier = threading.Barrier(2)

    def worker():
        barrier.wait()
        results.append(_get_global_viewer_summary(ViewerActiveProperty.objects.filter(is_published=True)))

    with patch("package.ml.viewer_service._compute_global_viewer_summary", side_effect=slow_compute):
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
