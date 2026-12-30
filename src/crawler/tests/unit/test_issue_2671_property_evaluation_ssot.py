"""
Issue #2671: Phase 1 - PropertyEvaluation SSOT 拡張（28 列・新規インデックスゼロ）・
冪等マイグレーション 0082・書き込み維持・安全バックフィル (viewer_property_index 読み取り専用) の TDD テスト
"""

from __future__ import annotations

import datetime
import importlib
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.db import connection
from django.utils import timezone

from package.ml.evaluation.persistence import BASE_UPDATE_FIELDS, EVAL_MAP_FIELDS
from package.ml.evaluation.record_builder import build_or_update_eval_record
from package.ml.evaluation_ssot import (
    SSOT_MODEL_FIELD_NAMES,
    populate_evaluation_ssot_fields,
    touch_evaluations_price_changed,
)
from package.models.evaluation import PropertyEvaluation, PropertyPriceHistory
from package.models.viewer import ViewerPropertyIndex
from scripts.maintenance.backfill_property_evaluation_ssot import (
    backfill_evaluation_timestamps,
    copy_viewer_index_to_property_evaluation,
)


@pytest.fixture(autouse=True)
def _clean_tables():
    ViewerPropertyIndex.objects.all().delete()
    PropertyPriceHistory.objects.all().delete()
    PropertyEvaluation.objects.all().delete()
    yield
    ViewerPropertyIndex.objects.all().delete()
    PropertyPriceHistory.objects.all().delete()
    PropertyEvaluation.objects.all().delete()


def test_property_evaluation_has_all_28_ssot_fields_with_zero_new_indexes():
    """追加 28 列がすべて PropertyEvaluation に存在し、新規単一インデックスが 0 本であること。"""
    assert len(SSOT_MODEL_FIELD_NAMES) == 28
    for field_name in SSOT_MODEL_FIELD_NAMES:
        field = PropertyEvaluation._meta.get_field(field_name)
        assert field.db_index is False, f"{field_name} must not define db_index=True"

    assert set(SSOT_MODEL_FIELD_NAMES).issubset(set(EVAL_MAP_FIELDS))
    assert set(SSOT_MODEL_FIELD_NAMES).issubset(set(BASE_UPDATE_FIELDS))


def test_migration_0082_is_idempotent_on_sqlite():
    """Migration 0082 の forwards を連続実行してもエラーにならず冪等に完走すること。"""
    mig = importlib.import_module("package.migrations.0082_add_property_evaluation_ssot_fields")
    with connection.schema_editor() as schema_editor:
        mig.apply_issue_2671_schema_forwards(None, schema_editor)
        mig.apply_issue_2671_schema_forwards(None, schema_editor)

    with connection.cursor() as cursor:
        cols = {
            c.name
            for c in connection.introspection.get_table_description(cursor, "property_evaluation")
        }
    for field_name in SSOT_MODEL_FIELD_NAMES:
        assert field_name in cols


def test_populate_evaluation_ssot_fields_preserves_existing_first_seen_at():
    """populate_evaluation_ssot_fields が基本属性・価格推移を設定し、既存 first_seen_at を上書きしないこと。"""
    t_old = datetime.datetime(2026, 11, 1, 9, 0, tzinfo=datetime.UTC)
    t_drop = datetime.datetime(2026, 12, 20, 12, 0, tzinfo=datetime.UTC)

    rec = PropertyEvaluation(
        company="kenbiya",
        property_type="invest_apartment",
        property_id=101,
        property_url="https://example.com/ssot/101",
        first_stage_predicted_price=6000,
        first_stage_p10_price=5500,
        first_seen_at=t_old,
    )
    prop = SimpleNamespace(
        id=101,
        pageUrl="https://example.com/ssot/101",
        propertyName="横浜SSOTアパート",
        price=48000000,
        address="神奈川県横浜市鶴見区豊岡町1-2",
        station1="鶴見",
        railway1="JR京浜東北線",
        railwayWalkMinute1=8,
        kouzou="鉄骨造",
        chikunengetsuStr="2005年4月",
        soukosu=8,
        tochiMenseki=180.5,
        tatemonoMenseki=240.0,
        grossYield=9.8,
        currentStatus="満室",
        createDateTime=datetime.datetime(2026, 12, 1, 0, 0, tzinfo=datetime.UTC),
    )
    hist = SimpleNamespace(recorded_at=t_drop, price_diff=-2000000)

    populate_evaluation_ssot_fields(rec, prop, price_history_rows=[hist], station_passenger_volume=80000)

    assert rec.property_name == "横浜SSOTアパート"
    assert rec.price_man == 4800
    assert rec.prefecture == "神奈川県"
    assert rec.city == "横浜市鶴見区"
    assert rec.station_name == "鶴見"
    assert rec.walk_min == 8
    assert rec.station_passenger_volume == 80000
    assert rec.structure == "S"
    assert rec.units == 8
    assert rec.price_drop_count == 1
    assert rec.latest_price_drop_man == -200
    assert rec.latest_price_changed_at == t_drop
    # 既存 first_seen_at は不変
    assert rec.first_seen_at == t_old


def test_build_or_update_eval_record_populates_ssot_fields_and_keeps_first_seen_at():
    """build_or_update_eval_record が新規・更新時に SSOT 列を設定し、初回取得日時を保持すること。"""
    item = SimpleNamespace(
        id=202,
        pageUrl="https://example.com/ssot/202",
        propertyName="新宿SSOTマンション",
        price=35000000,
        address="東京都新宿区西新宿1-1",
        station1="新宿",
        railway1="JR山手線",
        railwayWalkMinute1=6,
        kouzou="RC造",
        chikunengetsuStr="2010年1月",
        senyuMenseki=45.0,
        createDateTime=datetime.datetime(2026, 12, 15, 3, 0, tzinfo=datetime.UTC),
    )
    dummy_dcf = SimpleNamespace(
        expected_gross_yield=6.5,
        expected_net_yield=5.2,
        estimated_annual_rent=2275000,
        dcf_theoretical_price=3900,
    )
    with patch("package.ml.evaluation.record_builder.evaluate_dcf_and_yields", return_value=dummy_dcf):
        rec_new, is_new = build_or_update_eval_record(
            item,
            price_stage1=4000.0,
            existing=None,
            company="sumifu",
            property_type="mansion",
            skip_duplicate_check=True,
            p10_stage1=3800.0,
        )
        assert is_new is True
        assert rec_new.property_name == "新宿SSOTマンション"
        assert rec_new.price_man == 3500
        assert rec_new.prefecture == "東京都"
        assert rec_new.first_seen_at == datetime.datetime(2026, 12, 15, 3, 0, tzinfo=datetime.UTC)
        rec_new.save()

        # 更新時は既存の first_seen_at が不変のまま新価格へ更新される
        item.price = 33000000
        item.createDateTime = datetime.datetime(2026, 12, 29, 0, 0, tzinfo=datetime.UTC)
        rec_upd, is_new_2 = build_or_update_eval_record(
            item,
            price_stage1=4000.0,
            existing=rec_new,
            company="sumifu",
            property_type="mansion",
            skip_duplicate_check=True,
            p10_stage1=3800.0,
        )
        assert is_new_2 is False
        assert rec_upd.price_man == 3300
        assert rec_upd.first_seen_at == datetime.datetime(2026, 12, 15, 3, 0, tzinfo=datetime.UTC)


def test_touch_evaluations_price_changed_updates_latest_price_changed_at():
    """価格変更記録ヘルパーが該当 PropertyEvaluation.latest_price_changed_at と価格統計を更新すること。"""
    ev = PropertyEvaluation.objects.create(
        company="kenbiya",
        property_type="invest_apartment",
        property_id=303,
        property_url="https://example.com/ssot/303",
        price_man=5000,
    )
    changed_at = datetime.datetime(2026, 12, 28, 15, 0, tzinfo=datetime.UTC)
    updated = touch_evaluations_price_changed(
        [("https://example.com/ssot/303", 47000000, -3000000, changed_at)]
    )
    assert updated == 1
    ev.refresh_from_db()
    assert ev.latest_price_changed_at == changed_at
    assert ev.price_man == 4700
    assert ev.price_drop_count == 1
    assert ev.latest_price_drop_man == -300


def test_backfill_copies_viewer_index_readonly_and_fills_timestamps():
    """バックフィルが旧 viewer_property_index を無変更のまま property_evaluation へコピー＆タイムスタンプ補完すること。"""
    analyzed_dt = datetime.datetime(2026, 12, 25, 10, 0, tzinfo=datetime.UTC)
    ev1 = PropertyEvaluation.objects.create(
        company="kenbiya",
        property_type="invest_apartment",
        property_id=401,
        property_url="https://example.com/ssot/401",
        is_published=True,
        analyzed_at=analyzed_dt,
    )
    vpi1 = ViewerPropertyIndex.objects.create(
        evaluation=ev1,
        company="kenbiya",
        property_type="invest_apartment",
        property_id=401,
        property_name="バックフィル物件A",
        page_url=ev1.property_url,
        price_man=6200,
        prefecture="埼玉県",
        city="さいたま市大宮区",
        address="埼玉県さいたま市大宮区桜木町1",
        station_name="大宮",
        railway_line="JR京浜東北線",
        walk_min=7,
        structure="RC",
        age_years=18,
        units=12,
        land_area_m2=200.0,
        building_area_m2=350.0,
        gross_yield_pct=8.9,
        annual_rent_man=551.8,
        days_on_market=10,
        price_drop_count=1,
        latest_price_drop_man=-300,
        p10_discount_pct=18.5,
        land_sekisan_ratio_pct=75.0,
        is_published=True,
        is_leasehold=True,
        is_anomaly=False,
        has_major_risk=False,
    )
    vpi_synced_before = vpi1.synced_at

    # 価格履歴を追加
    hist_dt = datetime.datetime(2026, 12, 22, 6, 0, tzinfo=datetime.UTC)
    hist = PropertyPriceHistory.objects.create(
        property_url=ev1.property_url,
        company="kenbiya",
        property_type="invest_apartment",
        old_price=65000000,
        new_price=62000000,
        price_diff=-3000000,
    )
    PropertyPriceHistory.objects.filter(pk=hist.pk).update(recorded_at=hist_dt)

    # viewer_property_index に存在しない非公開レコードも analyzed_at で first_seen_at 補完されること
    ev2 = PropertyEvaluation.objects.create(
        company="sumifu",
        property_type="mansion",
        property_id=402,
        property_url="https://example.com/ssot/402",
        is_published=False,
        analyzed_at=analyzed_dt,
    )

    copied = copy_viewer_index_to_property_evaluation(batch_size=100)
    assert copied == 1

    ts_stats = backfill_evaluation_timestamps(batch_size=100, now_utc=timezone.now())
    assert ts_stats["price_changed_updated"] >= 1
    assert ts_stats["first_seen_updated"] >= 2

    ev1.refresh_from_db()
    assert ev1.property_name == "バックフィル物件A"
    assert ev1.price_man == 6200
    assert ev1.prefecture == "埼玉県"
    assert ev1.station_name == "大宮"
    assert ev1.structure == "RC"
    assert ev1.is_leasehold is True
    assert ev1.latest_price_changed_at == hist_dt
    assert ev1.first_seen_at is not None

    ev2.refresh_from_db()
    assert ev2.first_seen_at == analyzed_dt

    # 旧 viewer_property_index は読み取り専用で一切変更されていないこと
    vpi1.refresh_from_db()
    assert ViewerPropertyIndex.objects.count() == 1
    assert vpi1.synced_at == vpi_synced_before
    assert vpi1.property_name == "バックフィル物件A"


def test_populate_evaluation_ssot_fields_avoids_deferred_queries_and_handles_stubs():
    """EVAL_MAP_FIELDS の only() 取得行で deferred N+1 SQL を発行せず、SimpleNamespace スタブでも動作すること。"""
    from django.test.utils import CaptureQueriesContext

    ev = PropertyEvaluation.objects.create(
        company="kenbiya",
        property_type="invest_apartment",
        property_id=505,
        property_url="https://example.com/ssot/505",
        first_stage_predicted_price=5500,
        first_stage_p10_price=5000,
    )
    deferred_ev = PropertyEvaluation.objects.only(*EVAL_MAP_FIELDS).get(pk=ev.pk)
    prop = SimpleNamespace(
        id=505,
        pageUrl=ev.property_url,
        propertyName="Deferred N+1 防止テスト",
        price=45000000,
        address="東京都港区芝公園1-1",
    )

    with CaptureQueriesContext(connection) as ctx:
        populate_evaluation_ssot_fields(deferred_ev, prop)

    assert len(ctx) == 0, f"Unexpected deferred DB queries: {ctx.captured_queries}"
    assert deferred_ev.property_name == "Deferred N+1 防止テスト"
    assert deferred_ev.price_man == 4500
    assert deferred_ev.prefecture == "東京都"

    stub = SimpleNamespace(company="athome", property_type="kodate", property_id=506)
    populate_evaluation_ssot_fields(stub, prop)
    assert stub.property_name == "Deferred N+1 防止テスト"
    assert stub.price_man == 4500

