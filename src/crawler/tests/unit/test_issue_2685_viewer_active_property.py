"""
Issue #2685: Phase 2 - 1 ヶ月限定フロント専用テーブル viewer_active_property
（最小 3 インデックス・AI レポートコピー・DCF 理論価格＆内訳ペア保存・期限切れパージ）の TDD テスト
"""

from __future__ import annotations

import datetime
import importlib
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.db import connection

from package.ml.viewer_active_sync import (
    ACTIVE_WINDOW_DAYS,
    is_evaluation_active,
    sync_viewer_active_properties,
    sync_viewer_active_property_for_evaluation,
)
from package.ml.viewer_service import serialize_ai_report
from package.models.evaluation import PropertyEvaluation
from package.models.viewer import ViewerActiveProperty, ViewerPropertyIndex, ViewerPropertyTriage


@pytest.fixture(autouse=True)
def _clean_tables():
    ViewerPropertyTriage.objects.all().delete()
    ViewerActiveProperty.objects.all().delete()
    ViewerPropertyIndex.objects.all().delete()
    PropertyEvaluation.objects.all().delete()
    yield
    ViewerPropertyTriage.objects.all().delete()
    ViewerActiveProperty.objects.all().delete()
    ViewerPropertyIndex.objects.all().delete()
    PropertyEvaluation.objects.all().delete()


def test_viewer_active_property_has_strictly_3_indexes():
    """ViewerActiveProperty のインデックスは PK + 複合 2 本の計 3 本のみ（単一 db_index=True ゼロ）。"""
    for field in ViewerActiveProperty._meta.fields:
        if field.primary_key:
            continue
        assert field.db_index is False, f"{field.name} must not define db_index=True"

    idx_map = {idx.name: tuple(idx.fields) for idx in ViewerActiveProperty._meta.indexes}
    assert idx_map == {
        "vap_daily_picks_idx": ("is_anomaly", "is_slack_notified", "slack_notified_at"),
        "vap_score_idx": ("is_anomaly", "total_investment_score"),
    }


def test_migration_0083_is_idempotent_on_sqlite():
    """Migration 0083 の forwards を連続実行してもエラーにならず冪等に完走すること。"""
    mig = importlib.import_module("package.migrations.0083_add_viewer_active_property")
    with connection.schema_editor() as schema_editor:
        mig.apply_issue_2685_schema_forwards(None, schema_editor)
        mig.apply_issue_2685_schema_forwards(None, schema_editor)

    with connection.cursor() as cursor:
        tables = {t.name for t in connection.introspection.get_table_list(cursor)}
        cols = {
            c.name
            for c in connection.introspection.get_table_description(cursor, "viewer_active_property")
        }
    assert "viewer_active_property" in tables
    assert "dcf_breakdown_json" in cols
    assert "ai_evaluation_summary" in cols
    assert "first_seen_at" in cols
    assert "latest_price_changed_at" in cols


def test_sync_viewer_active_properties_enforces_30d_window_and_purges_expired_even_triaged():
    """
    1 ヶ月以内（初取得 OR 最新価格変更）かつ公開中・非重複の行のみ同期され、
    1 ヶ月超過（仕分け済み含む）・非公開・重複行がパージされること。
    旧 viewer_property_index は一切変更されないこと。
    """
    now = datetime.datetime(2026, 12, 30, 12, 0, tzinfo=datetime.UTC)
    within_10d = now - datetime.timedelta(days=10)
    within_5d = now - datetime.timedelta(days=5)
    old_45d = now - datetime.timedelta(days=45)

    # 1. 初取得 10 日前・公開中 -> 対象
    ev_new = PropertyEvaluation.objects.create(
        company="kenbiya",
        property_type="invest_apartment",
        property_id=1001,
        property_url="https://example.com/vap/1001",
        property_name="新着アパート",
        price_man=5000,
        prefecture="東京都",
        city="港区",
        is_published=True,
        first_seen_at=within_10d,
        dcf_theoretical_price=5400,
        total_investment_score=85.5,
        ai_evaluation_summary="好立地の優良アパート",
        danchou_comment="買い推奨",
    )

    # 2. 初取得 45 日前だが 5 日前に価格変更・公開中 -> 対象
    ev_repriced = PropertyEvaluation.objects.create(
        company="kenbiya",
        property_type="invest_apartment",
        property_id=1002,
        property_url="https://example.com/vap/1002",
        property_name="値下げ再浮上アパート",
        price_man=4600,
        prefecture="神奈川県",
        city="横浜市",
        is_published=True,
        first_seen_at=old_45d,
        latest_price_changed_at=within_5d,
        price_drop_count=1,
        latest_price_drop_man=-400,
        total_investment_score=82.0,
    )

    # 3. 初取得 45 日前・価格変更なし・仕分け(shortlisted)済み -> 期限切れでパージ対象
    ev_expired = PropertyEvaluation.objects.create(
        company="sumifu",
        property_type="mansion",
        property_id=1003,
        property_url="https://example.com/vap/1003",
        property_name="期限切れ物件",
        price_man=4000,
        is_published=True,
        first_seen_at=old_45d,
    )
    ViewerPropertyTriage.objects.create(
        user_email="user@example.com",
        evaluation=ev_expired,
        status="shortlisted",
    )
    ViewerActiveProperty.objects.create(
        evaluation=ev_expired,
        company="sumifu",
        property_type="mansion",
        page_url=ev_expired.property_url,
        price_man=4000,
    )

    # 4. 初取得 10 日前だが非公開 -> 対象外・パージ対象
    ev_delisted = PropertyEvaluation.objects.create(
        company="sumifu",
        property_type="mansion",
        property_id=1004,
        property_url="https://example.com/vap/1004",
        property_name="掲載終了物件",
        price_man=3800,
        is_published=False,
        first_seen_at=within_10d,
    )
    ViewerActiveProperty.objects.create(
        evaluation=ev_delisted,
        company="sumifu",
        property_type="mansion",
        page_url=ev_delisted.property_url,
        price_man=3800,
    )

    # 5. 初取得 10 日前だが重複子レコード -> 対象外
    ev_dup = PropertyEvaluation.objects.create(
        company="athome",
        property_type="invest_apartment",
        property_id=1005,
        property_url="https://example.com/vap/1005",
        property_name="重複物件",
        price_man=5000,
        is_published=True,
        duplicate_of=ev_new,
        first_seen_at=within_10d,
    )

    # 旧 viewer_property_index の無変更確認用ダミー
    ViewerPropertyIndex.objects.create(
        evaluation=ev_expired,
        company="sumifu",
        property_type="mansion",
        page_url=ev_expired.property_url,
        price_man=4000,
    )

    assert is_evaluation_active(ev_new, now - datetime.timedelta(days=ACTIVE_WINDOW_DAYS)) is True
    assert is_evaluation_active(ev_repriced, now - datetime.timedelta(days=ACTIVE_WINDOW_DAYS)) is True
    assert is_evaluation_active(ev_expired, now - datetime.timedelta(days=ACTIVE_WINDOW_DAYS)) is False
    assert is_evaluation_active(ev_delisted, now - datetime.timedelta(days=ACTIVE_WINDOW_DAYS)) is False
    assert is_evaluation_active(ev_dup, now - datetime.timedelta(days=ACTIVE_WINDOW_DAYS)) is False

    stats = sync_viewer_active_properties(
        window_days=30,
        batch_size=100,
        with_dcf_breakdown=False,
        now_utc=now,
    )
    assert stats["upserted"] == 2
    assert stats["purged"] == 2
    assert set(ViewerActiveProperty.objects.values_list("evaluation_id", flat=True)) == {
        ev_new.id,
        ev_repriced.id,
    }

    # AI レポートが PropertyEvaluation へ JOIN せず ViewerActiveProperty 単体で取得できること
    active_new = ViewerActiveProperty.objects.get(evaluation=ev_new)
    report = serialize_ai_report(active_new)
    assert report is not None
    assert report["summary"] == "好立地の優良アパート"
    assert report["danchouComment"] == "買い推奨"
    assert active_new.first_seen_at == within_10d

    # 旧 viewer_property_index は一切変更されていないこと
    assert ViewerPropertyIndex.objects.count() == 1


def test_paired_dcf_price_and_breakdown_never_diverge_and_reuses_unchanged():
    """dcf_price_man と dcf_breakdown_json が evaluate_dcf_with_breakdown の同一結果からペア保存されること。"""
    now = datetime.datetime(2026, 12, 30, 12, 0, tzinfo=datetime.UTC)
    ev = PropertyEvaluation.objects.create(
        company="kenbiya",
        property_type="invest_apartment",
        property_id=2001,
        property_url="https://example.com/vap/2001",
        property_name="DCFペア検証物件",
        price_man=5200,
        prefecture="東京都",
        city="世田谷区",
        is_published=True,
        first_seen_at=now - datetime.timedelta(days=2),
        dcf_theoretical_price=5000,  # 古い評価値でもペア再計算結果が優先される
    )
    prop = SimpleNamespace(id=2001, pageUrl=ev.property_url, propertyName="DCFペア検証物件", price=52000000)
    fake_res = SimpleNamespace(dcf_theoretical_price=5870)
    fake_bd = SimpleNamespace(
        to_dict=lambda: {
            "dcf_theoretical_price_man": 5870,
            "holding_years": 10,
            "yearly_cash_flows": [{"year": 1, "noi_man": 350.0}],
        }
    )

    with patch(
        "package.ml.dcf_valuation.evaluate_dcf_with_breakdown",
        return_value=(fake_res, fake_bd),
    ) as mock_dcf:
        obj = sync_viewer_active_property_for_evaluation(ev, prop=prop, now_utc=now)
        assert obj is not None
        assert obj.dcf_price_man == 5870.0
        assert obj.dcf_breakdown_json is not None
        assert obj.dcf_breakdown_json["dcf_theoretical_price_man"] == int(obj.dcf_price_man)
        assert mock_dcf.call_count == 1

    # 2 回目同期: 価格・DCF 変更なしなら既存 breakdown を再利用し不要再計算しないこと
    with (
        patch("package.ml.viewer_active_sync._batch_fetch_raw_props", return_value={}) as mock_fetch,
        patch("package.ml.dcf_valuation.evaluate_dcf_with_breakdown") as mock_dcf_2,
    ):
        ev.dcf_theoretical_price = 5870
        ev.save(update_fields=["dcf_theoretical_price"])
        stats = sync_viewer_active_properties(window_days=30, with_dcf_breakdown=True, now_utc=now)
        assert stats["upserted"] == 1
        assert stats["dcf_computed"] == 0
        mock_fetch.assert_not_called()
        mock_dcf_2.assert_not_called()

    active_after = ViewerActiveProperty.objects.get(evaluation=ev)
    assert active_after.dcf_price_man == 5870.0
    assert active_after.dcf_breakdown_json["dcf_theoretical_price_man"] == 5870


def test_single_sync_deletes_row_when_evaluation_becomes_inactive():
    """単一行同期で非公開化されたレコードが viewer_active_property から即座に削除されること。"""
    now = datetime.datetime(2026, 12, 30, 12, 0, tzinfo=datetime.UTC)
    ev = PropertyEvaluation.objects.create(
        company="sumifu",
        property_type="mansion",
        property_id=3001,
        property_url="https://example.com/vap/3001",
        price_man=4500,
        is_published=True,
        first_seen_at=now - datetime.timedelta(days=1),
    )
    created = sync_viewer_active_property_for_evaluation(ev, prop=None, now_utc=now)
    assert created is not None
    assert ViewerActiveProperty.objects.filter(evaluation=ev).exists()

    ev.is_published = False
    ev.save(update_fields=["is_published"])
    removed = sync_viewer_active_property_for_evaluation(ev, prop=None, now_utc=now)
    assert removed is None
    assert not ViewerActiveProperty.objects.filter(evaluation=ev).exists()
