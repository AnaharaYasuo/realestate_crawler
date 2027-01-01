"""
Issue #2607: GET /api/viewer/properties タイムアウト対策（複合インデックス・MySQL最適化・サマリーTTLキャッシュ）のユニットテスト
"""

from __future__ import annotations

import datetime
from unittest.mock import patch

import pytest
from package.ml.viewer_service import (
    _compute_daily_picks_summary,
    _get_global_viewer_summary,
    _order_by_desc_nulls_last,
    clear_viewer_summary_cache,
    query_viewer_properties_indexed,
)
from package.models.evaluation import PropertyEvaluation
from package.models.viewer import ViewerActiveProperty


@pytest.fixture(autouse=True)
def clean_db_and_cache(monkeypatch):
    monkeypatch.delenv("VIEWER_SUMMARY_CACHE_TTL_SECONDS", raising=False)
    clear_viewer_summary_cache()
    ViewerActiveProperty.objects.all().delete()
    PropertyEvaluation.objects.all().delete()
    yield
    clear_viewer_summary_cache()


def _create_index_row(
    idx_num: int,
    *,
    score: float | None = 80.0,
    price_drop_count: int = 0,
    is_anomaly: bool = False,
    is_slack_notified: bool = False,
    slack_notified_at: datetime.datetime | None = None,
) -> ViewerActiveProperty:
    now = datetime.datetime.now(datetime.UTC)
    ev = PropertyEvaluation.objects.create(
        company="kenbiya",
        property_type="invest_apartment",
        property_id=900000 + idx_num,
        property_url=f"https://example.com/perf-test/{idx_num}",
        is_published=True,
        first_seen_at=now,
        total_investment_score=score,
        is_slack_notified=is_slack_notified,
        slack_notified_at=slack_notified_at,
    )
    return ViewerActiveProperty.objects.create(
        evaluation=ev,
        company="kenbiya",
        property_type="invest_apartment",
        property_id=ev.property_id,
        property_name=f"テスト物件{idx_num}",
        page_url=ev.property_url,
        price_man=5000,
        total_investment_score=score,
        price_drop_count=price_drop_count,
        is_published=True,
        first_seen_at=now,
        is_anomaly=is_anomaly,
        is_slack_notified=is_slack_notified,
        slack_notified_at=slack_notified_at,
        is_site_pickup=is_slack_notified,
    )


def test_order_by_desc_nulls_last_avoids_is_null_sort_on_mysql():
    """MySQL 環境では複合インデックスを活かすため IS NULL ソートを生成しないこと。"""
    qs = ViewerActiveProperty.objects.filter(is_published=True, is_anomaly=False)
    with patch("package.ml.viewer_service.connection") as mock_conn:
        mock_conn.vendor = "mysql"
        ordered = _order_by_desc_nulls_last(qs, "total_investment_score", "-evaluation_id")
    assert ordered.query.order_by == ("-total_investment_score", "-evaluation_id")


def test_query_viewer_properties_indexed_places_null_scores_last_on_sqlite():
    """SQLite テスト環境でも score=None のレコードが末尾に並ぶこと。"""
    _create_index_row(1, score=None)
    _create_index_row(2, score=95.0)
    _create_index_row(3, score=70.0)

    res = query_viewer_properties_indexed(user_email="test@example.com", limit=10)
    scores = [item["evaluation"]["totalInvestmentScore"] for item in res["items"]]
    assert scores == [95.0, 70.0, None]


def test_compute_daily_picks_summary_ignores_null_notified_at():
    """slack_notified_at=None が混在しても最新の通知日時を正しく取得すること。"""
    t1 = datetime.datetime(2026, 12, 27, 10, 0, tzinfo=datetime.UTC)
    t2 = datetime.datetime(2026, 12, 28, 12, 30, tzinfo=datetime.UTC)
    _create_index_row(1, is_slack_notified=True, slack_notified_at=None)
    _create_index_row(2, is_slack_notified=True, slack_notified_at=t1)
    _create_index_row(3, is_slack_notified=True, slack_notified_at=t2)

    daily_count, _, latest_iso = _compute_daily_picks_summary(
        ViewerActiveProperty.objects.filter(is_published=True)
    )
    assert daily_count == 3
    assert latest_iso == t2.isoformat()


def test_global_viewer_summary_ttl_cache_reuses_and_clears(monkeypatch):
    """TTL 有効時はサマリー集計がキャッシュされ、clear_viewer_summary_cache で再集計されること。"""
    monkeypatch.setenv("VIEWER_SUMMARY_CACHE_TTL_SECONDS", "60")
    _create_index_row(1, is_slack_notified=True)

    base_qs = ViewerActiveProperty.objects.filter(is_published=True)
    first = _get_global_viewer_summary(base_qs)
    assert first["daily_picks_count"] == 1
    assert first["quarantined_count"] == 0

    # Add a second row while cache is warm -> cached value should be returned
    _create_index_row(2, is_slack_notified=True)
    cached = _get_global_viewer_summary(base_qs)
    assert cached["daily_picks_count"] == 1

    # After clearing cache, fresh counts are returned
    clear_viewer_summary_cache()
    refreshed = _get_global_viewer_summary(base_qs)
    assert refreshed["daily_picks_count"] == 2


def test_query_viewer_properties_indexed_avoids_full_table_counts():
    """Issue #2612: query_viewer_properties_indexed が全件 price_drop_count>0 の COUNT(*) を発行しないこと。"""
    from django.db import connection
    from django.test.utils import CaptureQueriesContext
    from package.ml.viewer_service import query_viewer_properties_indexed

    _create_index_row(10, price_drop_count=2, is_slack_notified=True)
    _create_index_row(11, price_drop_count=0, is_slack_notified=False)

    with CaptureQueriesContext(connection) as ctx:
        res = query_viewer_properties_indexed(user_email="", limit=10)

    sqls = [q["sql"] for q in ctx.captured_queries]
    assert not any("price_drop_count" in s and "COUNT(" in s.upper() for s in sqls)
    assert res["summary"]["priceDroppedCount"] == 1
    assert res["summary"]["unreviewedCount"] == 2
