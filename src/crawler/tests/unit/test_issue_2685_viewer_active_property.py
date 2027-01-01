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
        "vap_daily_picks_idx": (
            "is_anomaly",
            "is_site_pickup",
            "is_slack_notified",
            "slack_notified_at",
            "total_investment_score",
        ),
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


def test_sync_viewer_active_properties_enforces_7d_window_and_purges_expired_even_triaged():
    """
    1 週間（7 日）以内（初取得 OR 最新価格変更）かつ公開中・非重複の行のみ同期され、
    7 日超過（仕分け済み含む・10 日前など）・非公開・重複行がパージされること。
    旧 viewer_property_index は一切変更されないこと。
    """
    assert ACTIVE_WINDOW_DAYS == 7
    now = datetime.datetime(2026, 12, 30, 12, 0, tzinfo=datetime.UTC)
    within_3d = now - datetime.timedelta(days=3)
    within_5d = now - datetime.timedelta(days=5)
    old_10d = now - datetime.timedelta(days=10)
    old_45d = now - datetime.timedelta(days=45)

    # 1. 初取得 3 日前・公開中 -> 対象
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
        first_seen_at=within_3d,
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

    # 3. 初取得 10 日前（7日超過・30日以内）・価格変更なし・仕分け(shortlisted)済み -> 7日窓超過でパージ対象
    ev_expired = PropertyEvaluation.objects.create(
        company="sumifu",
        property_type="mansion",
        property_id=1003,
        property_url="https://example.com/vap/1003",
        property_name="期限切れ物件",
        price_man=4000,
        is_published=True,
        first_seen_at=old_10d,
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

    # 4. 初取得 3 日前だが非公開 -> 対象外・パージ対象
    ev_delisted = PropertyEvaluation.objects.create(
        company="sumifu",
        property_type="mansion",
        property_id=1004,
        property_url="https://example.com/vap/1004",
        property_name="掲載終了物件",
        price_man=3800,
        is_published=False,
        first_seen_at=within_3d,
    )
    ViewerActiveProperty.objects.create(
        evaluation=ev_delisted,
        company="sumifu",
        property_type="mansion",
        page_url=ev_delisted.property_url,
        price_man=3800,
    )

    # 5. 初取得 3 日前だが重複子レコード -> 対象外
    ev_dup = PropertyEvaluation.objects.create(
        company="athome",
        property_type="invest_apartment",
        property_id=1005,
        property_url="https://example.com/vap/1005",
        property_name="重複物件",
        price_man=5000,
        is_published=True,
        duplicate_of=ev_new,
        first_seen_at=within_3d,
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
        batch_size=100,
        with_dcf_breakdown=False,
        now_utc=now,
    )
    assert stats["upserted"] == 2
    assert stats["skipped_unchanged"] == 0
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
    assert active_new.first_seen_at == within_3d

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
        obj = sync_viewer_active_property_for_evaluation(
            ev, prop=prop, compute_dcf_breakdown=True, now_utc=now
        )
        assert obj is not None
        assert obj.dcf_price_man == 5870.0
        assert obj.dcf_breakdown_json is not None
        assert obj.dcf_breakdown_json["dcf_theoretical_price_man"] == int(obj.dcf_price_man)
        assert mock_dcf.call_count == 1

    # 2 回目同期: 価格・DCF・その他変更なしなら差分スキャンで完全スキップされること
    with (
        patch("package.ml.viewer_active_sync._batch_fetch_raw_props", return_value={}) as mock_fetch,
        patch("package.ml.dcf_valuation.evaluate_dcf_with_breakdown") as mock_dcf_2,
    ):
        ev.dcf_theoretical_price = 5870
        ev.save(update_fields=["dcf_theoretical_price"])
        stats = sync_viewer_active_properties(window_days=7, with_dcf_breakdown=True, now_utc=now)
        assert stats["upserted"] == 0
        assert stats["skipped_unchanged"] == 1
        assert stats["dcf_computed"] == 0
        mock_fetch.assert_not_called()
        mock_dcf_2.assert_not_called()

    # 3 回目同期: 非DCF列（AI評価サマリー）が追加された場合は行のみUpsertし、既存DCF内訳を再利用すること
    with (
        patch("package.ml.viewer_active_sync._batch_fetch_raw_props", return_value={}) as mock_fetch_3,
        patch("package.ml.dcf_valuation.evaluate_dcf_with_breakdown") as mock_dcf_3,
    ):
        ev.ai_evaluation_summary = "新規AIサマリー"
        ev.save(update_fields=["ai_evaluation_summary"])
        stats_3 = sync_viewer_active_properties(window_days=7, with_dcf_breakdown=True, now_utc=now)
        assert stats_3["upserted"] == 1
        assert stats_3["skipped_unchanged"] == 0
        assert stats_3["dcf_computed"] == 0
        mock_fetch_3.assert_not_called()
        mock_dcf_3.assert_not_called()

    active_after = ViewerActiveProperty.objects.get(evaluation=ev)
    assert active_after.dcf_price_man == 5870.0
    assert active_after.dcf_breakdown_json["dcf_theoretical_price_man"] == 5870
    assert active_after.ai_evaluation_summary == "新規AIサマリー"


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


def test_phase3_api_reads_viewer_active_property_without_touching_pe_and_supports_legacy_rollback(monkeypatch):
    """
    Phase 3:
    1. VIEWER_READ_SOURCE=auto (既定) では viewer_active_property にデータがあれば新テーブルのみ参照し、
       property_evaluation / viewer_property_index を一切クエリしないこと（AIレポート含む）。
    2. GET /api/viewer/properties/<id>/dcf-breakdown がペア保存済み dcf_breakdown_json を
       property_evaluation / 元サイトテーブル無参照で返却すること。
    3. VIEWER_READ_SOURCE=legacy 指定で即時ロールバックできること。
    """
    from django.test.utils import CaptureQueriesContext
    from flask import Flask
    from package.ml.viewer_service import (
        clear_viewer_summary_cache,
        count_properties_for_profile,
    )
    from routes.viewer_api_routes import viewer_api_bp

    monkeypatch.delenv("VIEWER_READ_SOURCE", raising=False)
    monkeypatch.delenv("ESTIMATION_API_KEY", raising=False)
    monkeypatch.delenv("ALLOWED_GOOGLE_EMAILS", raising=False)
    monkeypatch.delenv("REQUIRE_GOOGLE_ID_TOKEN", raising=False)
    monkeypatch.delenv("REQUIRE_IAP_AUTH", raising=False)
    clear_viewer_summary_cache()

    now = datetime.datetime(2026, 12, 30, 12, 0, tzinfo=datetime.UTC)
    ev_active = PropertyEvaluation.objects.create(
        company="kenbiya",
        property_type="invest_apartment",
        property_id=4001,
        property_url="https://example.com/vap/4001",
        price_man=5100,
        is_published=True,
        first_seen_at=now - datetime.timedelta(days=3),
    )
    ev_legacy_only = PropertyEvaluation.objects.create(
        company="sumifu",
        property_type="mansion",
        property_id=4002,
        property_url="https://example.com/vap/4002",
        price_man=3900,
        is_published=True,
        first_seen_at=now - datetime.timedelta(days=90),
    )
    ViewerPropertyIndex.objects.create(
        evaluation=ev_legacy_only,
        company="sumifu",
        property_type="mansion",
        property_id=4002,
        property_name="旧テーブル専用物件",
        page_url=ev_legacy_only.property_url,
        price_man=3900,
        total_investment_score=99.0,
        is_published=True,
    )
    ViewerActiveProperty.objects.create(
        evaluation=ev_active,
        company="kenbiya",
        property_type="invest_apartment",
        property_id=4001,
        property_name="新ホットテーブル物件",
        page_url=ev_active.property_url,
        price_man=5100,
        prefecture="東京都",
        city="品川区",
        dcf_price_man=5800.0,
        dcf_breakdown_json={
            "dcf_theoretical_price_man": 5800,
            "holding_years": 10,
            "yearly_cash_flows": [{"year": 1, "noi_man": 340.0}],
        },
        total_investment_score=88.0,
        is_published=True,
        is_slack_notified=True,
        slack_notified_at=now,
        pickup_tracks=["asset_bargain"],
        primary_pickup_track="asset_bargain",
        is_site_pickup=True,
        ai_evaluation_summary="コピー済みAIサマリー",
        danchou_comment="コピー済み団長コメント",
    )

    app = Flask(__name__)
    app.register_blueprint(viewer_api_bp)
    client = app.test_client()

    # 1. Daily picks 一覧: property_evaluation へ一切クエリせず AI レポート込みで返ること
    with CaptureQueriesContext(connection) as ctx_list:
        resp = client.get("/api/viewer/properties?recommended_only=true&limit=20")
    assert resp.status_code == 200
    body = resp.get_json()
    assert len(body["items"]) == 1
    assert body["items"][0]["propertyName"] == "新ホットテーブル物件"
    assert body["items"][0]["aiReport"]["summary"] == "コピー済みAIサマリー"
    assert body["items"][0]["aiReport"]["danchouComment"] == "コピー済み団長コメント"
    assert all("property_evaluation" not in q["sql"] for q in ctx_list)

    # 2. count_properties_for_profile も viewer_active_property を参照すること
    counts = count_properties_for_profile({})
    assert counts["totalActiveMarketCount"] == 1

    # 3. DCF 内訳 API: property_evaluation / 原本テーブルへ一切アクセスせずペア保存 JSON を返却すること
    with CaptureQueriesContext(connection) as ctx_dcf:
        dcf_resp = client.get(f"/api/viewer/properties/{ev_active.id}/dcf-breakdown")
    assert dcf_resp.status_code == 200
    dcf_body = dcf_resp.get_json()
    assert dcf_body["stored_dcf_theoretical_price_man"] == 5800
    assert dcf_body["breakdown"]["dcf_theoretical_price_man"] == 5800
    assert all("property_evaluation" not in q["sql"] for q in ctx_dcf)

    # 4. Phase 4 (Issue #2775): VIEWER_READ_SOURCE=legacy が指定されていても
    #    viewer_property_index へは一切クエリせず viewer_active_property のみ参照すること
    monkeypatch.setenv("VIEWER_READ_SOURCE", "legacy")
    clear_viewer_summary_cache()
    with CaptureQueriesContext(connection) as ctx_phase4:
        resp_phase4 = client.get("/api/viewer/properties?limit=20")
    assert resp_phase4.status_code == 200
    phase4_items = resp_phase4.get_json()["items"]
    assert len(phase4_items) == 1
    assert phase4_items[0]["propertyName"] == "新ホットテーブル物件"
    assert all("viewer_property_index" not in q["sql"] for q in ctx_phase4)


def test_db_write_batch_size_defaults_are_unified_to_100():
    """Issue #2691: viewer / SSOT 同期および ML パイプラインの DB 書き込み既定 batch_size が 100 であること。"""
    import inspect
    from package.ml.constants import EVAL_DB_WRITE_BATCH_SIZE
    from package.ml.viewer_index_sync import bulk_sync_viewer_index
    from scripts.maintenance.backfill_property_evaluation_ssot import (
        backfill_evaluation_timestamps,
        copy_viewer_index_to_property_evaluation,
    )
    from scripts.ops.run_ml_pipeline import _build_viewer_index_sync_cmd

    assert EVAL_DB_WRITE_BATCH_SIZE == 100
    assert inspect.signature(sync_viewer_active_properties).parameters["batch_size"].default == 100
    assert inspect.signature(bulk_sync_viewer_index).parameters["batch_size"].default == 100
    assert (
        inspect.signature(copy_viewer_index_to_property_evaluation).parameters["batch_size"].default
        == 100
    )
    assert (
        inspect.signature(backfill_evaluation_timestamps).parameters["batch_size"].default == 100
    )

    delta_cmd, _ = _build_viewer_index_sync_cmd(
        "/tmp",
        now_jst=datetime.datetime(2026, 12, 30, 5, 0, tzinfo=datetime.UTC),
    )
    full_cmd, _ = _build_viewer_index_sync_cmd("/tmp", force_full=True)
    assert delta_cmd[delta_cmd.index("--batch-size") + 1] == "100"
    assert full_cmd[full_cmd.index("--batch-size") + 1] == "100"


def test_sync_viewer_active_properties_suppresses_gsi_http_and_skips_unchanged_rows(monkeypatch):
    """
    Issue #2708:
    1. sync_viewer_active_properties 実行中は ALLOW_ONDEMAND_OPEN_GEO=0 が強制され、終了後に元の値へ復元されること。
    2. 2 回目の同期では未変更行を完全スキップ（upserted=0, skipped_unchanged=2）し、
       変更のあった 1 行のみ差分 Upsert されること。
    """
    import os

    now = datetime.datetime(2026, 12, 30, 12, 0, tzinfo=datetime.UTC)
    ev1 = PropertyEvaluation.objects.create(
        company="kenbiya",
        property_type="invest_apartment",
        property_id=5001,
        property_url="https://example.com/vap/5001",
        property_name="物件1",
        price_man=5000,
        is_published=True,
        first_seen_at=now - datetime.timedelta(days=1),
        total_investment_score=80.0,
    )
    ev2 = PropertyEvaluation.objects.create(
        company="kenbiya",
        property_type="invest_apartment",
        property_id=5002,
        property_url="https://example.com/vap/5002",
        property_name="物件2",
        price_man=6000,
        is_published=True,
        first_seen_at=now - datetime.timedelta(days=2),
        total_investment_score=85.0,
    )

    monkeypatch.setenv("ALLOW_ONDEMAND_OPEN_GEO", "1")
    observed_env: list[str | None] = []
    orig_upsert = importlib.import_module("package.ml.viewer_active_sync")._bulk_upsert_active_chunk

    def _spy_upsert(*args, **kwargs):
        observed_env.append(os.environ.get("ALLOW_ONDEMAND_OPEN_GEO"))
        return orig_upsert(*args, **kwargs)

    with patch("package.ml.viewer_active_sync._bulk_upsert_active_chunk", side_effect=_spy_upsert):
        first = sync_viewer_active_properties(
            with_dcf_breakdown=False,
            now_utc=now,
            refresh_site_pickups=False,
        )

    assert observed_env == ["0"]
    assert os.environ.get("ALLOW_ONDEMAND_OPEN_GEO") == "1"
    assert first["active_count"] == 2
    assert first["upserted"] == 2
    assert first["skipped_unchanged"] == 0

    # 2 回目: 変更なし -> 全件スキップ（DB 書き込みゼロ）
    with patch("package.ml.viewer_active_sync._bulk_upsert_active_chunk") as mock_upsert:
        second = sync_viewer_active_properties(
            with_dcf_breakdown=False,
            now_utc=now,
            refresh_site_pickups=False,
        )
    assert second["active_count"] == 2
    assert second["upserted"] == 0
    assert second["skipped_unchanged"] == 2
    mock_upsert.assert_not_called()

    # 3 回目: ev1 のみ価格変更 -> ev1 だけ差分 Upsert、ev2 はスキップ
    ev1.price_man = 4800
    ev1.latest_price_changed_at = now + datetime.timedelta(minutes=1)
    ev1.save(update_fields=["price_man", "latest_price_changed_at"])

    third = sync_viewer_active_properties(
        with_dcf_breakdown=False,
        now_utc=now + datetime.timedelta(minutes=2),
        refresh_site_pickups=False,
    )
    assert third["active_count"] == 2
    assert third["upserted"] == 1
    assert third["skipped_unchanged"] == 1
    assert ViewerActiveProperty.objects.get(evaluation=ev1).price_man == 4800
    assert ViewerActiveProperty.objects.get(evaluation=ev2).price_man == 6000


def test_issue_2756_default_sync_skips_dcf_json_and_api_computes_ondemand(monkeypatch):
    """
    Issue #2756:
    1. 既定の sync_viewer_active_properties() および sync_viewer_active_property_for_evaluation() は
       dcf_breakdown_json を事前生成せず None とし、元テーブル参照・DCF 計算を行わないこと。
    2. 詳細画面 API (/api/viewer/properties/<id>/dcf-breakdown) は dcf_breakdown_json=None 時に
       参照キャッシュプリロード＋evaluate_dcf_with_breakdown() でオンデマンド返却すること。
    """
    import inspect
    from flask import Flask
    from package.ml.viewer_active_sync import build_active_property_defaults
    from routes.viewer_api_routes import viewer_api_bp

    assert inspect.signature(sync_viewer_active_properties).parameters["with_dcf_breakdown"].default is False
    assert (
        inspect.signature(sync_viewer_active_property_for_evaluation).parameters["compute_dcf_breakdown"].default
        is False
    )
    assert (
        inspect.signature(build_active_property_defaults).parameters["compute_dcf_breakdown"].default
        is False
    )

    now = datetime.datetime(2026, 12, 31, 12, 0, tzinfo=datetime.UTC)
    ev = PropertyEvaluation.objects.create(
        company="kenbiya",
        property_type="invest_apartment",
        property_id=6001,
        property_url="https://example.com/vap/6001",
        property_name="オンデマンドDCF検証物件",
        price_man=5000,
        dcf_theoretical_price=5600,
        is_published=True,
        first_seen_at=now - datetime.timedelta(days=1),
    )

    with (
        patch("package.ml.viewer_active_sync._batch_fetch_raw_props") as mock_raw_fetch,
        patch("package.ml.dcf_valuation.evaluate_dcf_with_breakdown") as mock_dcf,
    ):
        stats = sync_viewer_active_properties(now_utc=now, refresh_site_pickups=False)

    assert stats["upserted"] == 1
    assert stats["dcf_computed"] == 0
    mock_raw_fetch.assert_not_called()
    mock_dcf.assert_not_called()

    active = ViewerActiveProperty.objects.get(evaluation=ev)
    assert active.dcf_price_man == 5600.0
    assert active.dcf_breakdown_json is None

    # 詳細 API は dcf_breakdown_json=None の行に対してオンデマンド算出を返却する
    monkeypatch.delenv("VIEWER_READ_SOURCE", raising=False)
    monkeypatch.delenv("ESTIMATION_API_KEY", raising=False)
    monkeypatch.delenv("ALLOWED_GOOGLE_EMAILS", raising=False)
    monkeypatch.delenv("REQUIRE_GOOGLE_ID_TOKEN", raising=False)
    monkeypatch.delenv("REQUIRE_IAP_AUTH", raising=False)

    fake_prop = SimpleNamespace(id=6001, propertyName="オンデマンドDCF検証物件", pageUrl=ev.property_url)
    fake_bd = SimpleNamespace(
        to_dict=lambda: {"dcf_theoretical_price_man": 5600, "holding_years": 10}
    )
    app = Flask(__name__)
    app.register_blueprint(viewer_api_bp)
    client = app.test_client()

    with (
        patch("routes.viewer_api_routes._batch_fetch_properties", return_value={ev.id: fake_prop}),
        patch("package.ml.viewer_active_sync._preload_dcf_reference_caches") as mock_preload,
        patch(
            "package.ml.dcf_valuation.evaluate_dcf_with_breakdown",
            return_value=(SimpleNamespace(dcf_theoretical_price=5600), fake_bd),
        ) as mock_ondemand_dcf,
    ):
        resp = client.get(f"/api/viewer/properties/{ev.id}/dcf-breakdown")

    assert resp.status_code == 200
    body = resp.get_json()
    assert body["stored_dcf_theoretical_price_man"] == 5600
    assert body["breakdown"]["dcf_theoretical_price_man"] == 5600
    mock_preload.assert_called_once()
    mock_ondemand_dcf.assert_called_once()


def test_issue_2756_refresh_site_pickups_retries_once_on_operational_error():
    """_refresh_site_pickups_safe が一時的な MySQL 2013 OperationalError で 1 回リトライ復旧すること。"""
    from django.db import OperationalError
    from package.ml.viewer_active_sync import _refresh_site_pickups_safe

    side_effects = [
        OperationalError(2013, "Lost connection to server during query"),
        {"updated_rows": 42},
    ]
    with patch(
        "package.ml.site_pickup_selector.refresh_site_pickup_tracks",
        side_effect=side_effects,
    ) as mock_refresh:
        updated = _refresh_site_pickups_safe({1, 2, 3}, enabled=True)

    assert updated == 42
    assert mock_refresh.call_count == 2




