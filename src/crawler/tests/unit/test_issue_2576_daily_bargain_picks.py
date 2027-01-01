"""
Issue #2576: Slack日次割安ピックアップ配信日時・AI多面鑑定レポートの Viewer API 連携テスト (TDD)
"""

from __future__ import annotations

import datetime
from decimal import Decimal
from unittest.mock import patch

import pytest
from main import app
from package.ml.evaluation_ssot import populate_evaluation_ssot_fields
from package.ml.viewer_active_sync import sync_viewer_active_property_for_evaluation
from package.ml.viewer_service import clear_viewer_summary_cache
from package.models.evaluation import PropertyEvaluation
from package.models.sumifu import SumifuInvestmentApartment
from package.models.viewer import ViewerActiveProperty, ViewerPropertyIndex


@pytest.fixture
def client():
    app.config["TESTING"] = True
    with app.test_client() as test_client:
        yield test_client


@pytest.fixture(autouse=True)
def clean_env_and_db(monkeypatch):
    for key in (
        "ESTIMATION_API_KEY",
        "ALLOWED_GOOGLE_EMAILS",
        "IS_CLOUD",
        "IAP_AUDIENCE",
        "REQUIRE_IAP_AUTH",
        "REQUIRE_GOOGLE_ID_TOKEN",
    ):
        monkeypatch.delenv(key, raising=False)
    clear_viewer_summary_cache()
    ViewerActiveProperty.objects.all().delete()
    ViewerPropertyIndex.objects.all().delete()
    PropertyEvaluation.objects.all().delete()
    SumifuInvestmentApartment.objects.all().delete()
    yield
    clear_viewer_summary_cache()


def _make_prop(idx: int, price: int = 54_800_000) -> SumifuInvestmentApartment:
    return SumifuInvestmentApartment.objects.create(
        propertyName=f"鶴見テストアパート{idx}",
        pageUrl=f"https://www.stepon.co.jp/pro/detail_DAILY_{idx:04d}/",
        price=price,
        priceStr=f"{price // 10_000:,}万円",
        address=f"神奈川県横浜市鶴見区豊岡町1-{idx}",
        address1="神奈川県",
        address2="横浜市鶴見区",
        traffic="JR京浜東北線「鶴見」駅 徒歩9分",
        railway1="JR京浜東北線",
        station1="鶴見",
        railwayWalkMinute1=9,
        tochiMenseki=Decimal("180.00"),
        tatemonoMenseki=Decimal("240.00"),
        kouzou="軽量鉄骨造",
        kaisu=2,
        kaisuStr="2階建",
        chikunengetsu=datetime.date(2002, 4, 1),
        chikunengetsuStr="2002年4月",
        grossYield=Decimal("10.40"),
        annualRent=5_700_000,
        monthlyRent=475_000,
        currentStatus="満室",
        propertyType="Apartment",
        soukosu=8,
    )


def _make_eval(
    prop: SumifuInvestmentApartment,
    *,
    is_slack_notified: bool = False,
    slack_notified_at: datetime.datetime | None = None,
    recommendation_reason: str = "",
    danchou_comment: str = "",
    positive_points: str = "",
    negative_points: str = "",
    area_evaluation: str = "",
    investment_rating: str = "S",
) -> PropertyEvaluation:
    return PropertyEvaluation.objects.create(
        company="sumifu",
        property_type="investmentapartment",
        property_id=prop.pk,
        property_url=prop.pageUrl,
        first_stage_predicted_price=Decimal("7350"),
        first_stage_p10_price=Decimal("7060"),
        is_first_stage_passed=True,
        estimated_sekisan_price=Decimal("5040"),
        sekisan_ratio=Decimal("92.00"),
        expected_gross_yield=Decimal("10.40"),
        expected_net_yield=Decimal("8.20"),
        dcf_theoretical_price=6840,
        cash_flow=Decimal("118"),
        dscr=Decimal("1.48"),
        total_investment_score=88.0,
        investment_rating=investment_rating,
        is_published=True,
        first_seen_at=datetime.datetime.now(datetime.UTC),
        is_slack_notified=is_slack_notified,
        slack_notified_at=slack_notified_at,
        recommendation_reason=recommendation_reason,
        ai_positive_points=positive_points,
        ai_negative_points=negative_points,
        area_evaluation=area_evaluation,
        danchou_comment=danchou_comment,
    )


def _sync_active(ev: PropertyEvaluation, prop: SumifuInvestmentApartment) -> None:
    populate_evaluation_ssot_fields(ev, prop)
    ev.save()
    sync_viewer_active_property_for_evaluation(ev, prop)


def test_indexed_daily_picks_filters_orders_and_includes_ai_report(client):
    """recommended_only=true / tab=daily_picks は Slack配信済みのみを配信日降順＋AIレポート付きで返す。"""
    now = datetime.datetime.now(datetime.UTC)
    yesterday = now - datetime.timedelta(days=1)

    prop_old = _make_prop(1)
    ev_old = _make_eval(
        prop_old,
        is_slack_notified=True,
        slack_notified_at=yesterday,
        recommendation_reason="P10割安・高利回り",
        positive_points="駅徒歩9分の好立地",
        negative_points="外壁修繕履歴要確認",
        area_evaluation="単身賃貸需要が底堅い",
        danchou_comment="5,100万指値で一撃で仕留めろ。",
        investment_rating="A",
    )
    _sync_active(ev_old, prop_old)

    prop_new = _make_prop(2)
    ev_new = _make_eval(
        prop_new,
        is_slack_notified=True,
        slack_notified_at=now,
        recommendation_reason="本日最優先P10お宝",
        positive_points="P10下限比-22.4%",
        negative_points="ハザード確認必須",
        danchou_comment="レントロール原契約日を穴が開くほど見ろ。",
        investment_rating="S",
    )
    _sync_active(ev_new, prop_new)

    prop_unnotified = _make_prop(3)
    ev_unnotified = _make_eval(prop_unnotified, is_slack_notified=False)
    _sync_active(ev_unnotified, prop_unnotified)

    resp = client.get("/api/viewer/properties?recommended_only=true&limit=20")
    assert resp.status_code == 200
    data = resp.get_json()
    items = data["items"]
    assert [it["id"] for it in items] == [ev_new.id, ev_old.id]
    assert items[0]["isDailyPick"] is True
    assert items[0]["recommendationReason"] == "本日最優先P10お宝"
    assert items[0]["slackNotifiedAt"] is not None
    assert items[0]["aiReport"]["danchouComment"] == "レントロール原契約日を穴が開くほど見ろ。"
    assert items[0]["aiReport"]["positivePoints"] == "P10下限比-22.4%"
    assert items[1]["aiReport"]["areaEvaluation"] == "単身賃貸需要が底堅い"
    assert data["summary"]["dailyPicksCount"] == 2
    assert data["summary"]["todayDailyPicksCount"] >= 1
    assert data["summary"]["latestSlackNotifiedAt"] is not None

    # tab=daily_picks でも同様に絞り込まれる
    resp_tab = client.get("/api/viewer/properties?tab=daily_picks&limit=20")
    assert resp_tab.status_code == 200
    assert [it["id"] for it in resp_tab.get_json()["items"]] == [ev_new.id, ev_old.id]


def test_legacy_fallback_daily_picks_includes_ai_report(client):
    """ViewerActiveProperty が空でもフォールバック経路で recommended_only=true と AIレポートが動作する。"""
    now = datetime.datetime.now(datetime.UTC)
    prop = _make_prop(10)
    ev = _make_eval(
        prop,
        is_slack_notified=True,
        slack_notified_at=now,
        recommendation_reason="レガシー経路テスト",
        danchou_comment="団長テストコメント",
        positive_points="高評価テスト",
    )
    prop_other = _make_prop(11)
    _make_eval(prop_other, is_slack_notified=False)

    assert ViewerActiveProperty.objects.count() == 0
    resp = client.get("/api/viewer/properties?recommended_only=true&limit=20")
    assert resp.status_code == 200
    items = resp.get_json()["items"]
    assert len(items) == 1
    assert items[0]["id"] == ev.id
    assert items[0]["isDailyPick"] is True
    assert items[0]["recommendationReason"] == "レガシー経路テスト"
    assert items[0]["aiReport"]["danchouComment"] == "団長テストコメント"


def test_dispatch_single_recommendation_skips_partial_sync_when_viewer_index_empty():
    """Issue #2579 / Phase 4: send_recommendations は旧 ViewerPropertyIndex へ一切書き込まない。"""
    from scripts.ops import send_recommendations as sr

    prop = _make_prop(20)
    ev = _make_eval(prop, is_slack_notified=False)
    assert ViewerPropertyIndex.objects.count() == 0

    async def _fake_send(*_args, **_kwargs):
        return True

    with (
        patch.object(sr, "send_slack_message", side_effect=_fake_send),
        patch.object(sr, "_build_recommendation_msg", return_value="test msg"),
        patch.object(sr, "_get_target_slack_channel", return_value="C_TEST"),
        patch.object(sr.time, "sleep", return_value=None),
    ):
        ok = sr._dispatch_single_recommendation(ev, prop, "P10割安テスト(未バックフィル)", report_data={})

    assert ok is True
    ev.refresh_from_db()
    assert ev.is_slack_notified is True
    assert ev.slack_notified_at is not None
    assert ev.recommendation_reason == "P10割安テスト(未バックフィル)"
    assert ViewerPropertyIndex.objects.count() == 0


def test_dispatch_single_recommendation_sets_timestamp_and_syncs_viewer_index():
    """send_recommendations の Slack 配信成功時、slack_notified_at と ViewerActiveProperty が即時同期される。"""
    from scripts.ops import send_recommendations as sr

    seed_prop = _make_prop(21)
    seed_ev = _make_eval(seed_prop, is_slack_notified=False)
    _sync_active(seed_ev, seed_prop)

    prop = _make_prop(22)
    ev = _make_eval(prop, is_slack_notified=False)

    async def _fake_send(*_args, **_kwargs):
        return True

    with (
        patch.object(sr, "send_slack_message", side_effect=_fake_send),
        patch.object(sr, "_build_recommendation_msg", return_value="test msg"),
        patch.object(sr, "_get_target_slack_channel", return_value="C_TEST"),
        patch.object(sr.time, "sleep", return_value=None),
    ):
        ok = sr._dispatch_single_recommendation(ev, prop, "P10割安テスト", report_data={})

    assert ok is True
    ev.refresh_from_db()
    assert ev.is_slack_notified is True
    assert ev.slack_notified_at is not None
    assert ev.recommendation_reason == "P10割安テスト"

    idx = ViewerActiveProperty.objects.get(evaluation=ev)
    assert idx.is_slack_notified is True
    assert idx.slack_notified_at is not None
    assert idx.recommendation_reason == "P10割安テスト"
    assert ViewerPropertyIndex.objects.count() == 0


def test_bulk_sync_viewer_index_upserts_in_single_bulk_query():
    """Issue #2593: bulk_sync_viewer_index が bulk_create(update_conflicts=True) で一括作成・更新を行う。"""
    from django.db import connection
    from django.test.utils import CaptureQueriesContext
    from package.ml.viewer_index_sync import bulk_sync_viewer_index

    props = [_make_prop(30 + i, price=7000 + i * 100) for i in range(5)]
    evals = [_make_eval(p, is_slack_notified=(i % 2 == 0), recommendation_reason=f"理由{i}") for i, p in enumerate(props)]
    prop_map = {ev.id: p for ev, p in zip(evals, props, strict=True)}

    with CaptureQueriesContext(connection) as ctx:
        # 同一 evaluation が重複して渡されても競合せず 5 件同期される
        synced = bulk_sync_viewer_index([*evals, evals[0]], prop_map, batch_size=500)

    assert synced == 5
    assert ViewerPropertyIndex.objects.count() == 5
    # viewer_property_index への書き込みが 1 クエリ（一括 Upsert）であること
    vpi_queries = [q for q in ctx.captured_queries if "viewer_property_index" in q["sql"]]
    assert len(vpi_queries) == 1

    # 既存レコードの更新（Upsert）確認
    evals[1].is_slack_notified = True
    evals[1].recommendation_reason = "更新後理由"
    evals[1].save(update_fields=["is_slack_notified", "recommendation_reason"])
    synced2 = bulk_sync_viewer_index([evals[1]], {evals[1].id: props[1]}, batch_size=500)
    assert synced2 == 1
    updated = ViewerPropertyIndex.objects.get(evaluation=evals[1])
    assert updated.is_slack_notified is True
    assert updated.recommendation_reason == "更新後理由"


def test_bulk_sync_viewer_index_omits_unique_fields_on_mysql_backend():
    """Issue #2593: supports_update_conflicts_with_target=False (MySQL) では unique_fields を渡さない。"""
    from django.db import connection
    from package.ml.viewer_index_sync import bulk_sync_viewer_index

    prop = _make_prop(40)
    ev = _make_eval(prop, is_slack_notified=True)

    with (
        patch.object(connection.features, "supports_update_conflicts_with_target", False),
        patch.object(ViewerPropertyIndex.objects, "bulk_create", return_value=[]) as mock_bulk,
    ):
        synced = bulk_sync_viewer_index([ev], {ev.id: prop}, batch_size=250)

    assert synced == 1
    mock_bulk.assert_called_once()
    kwargs = mock_bulk.call_args.kwargs
    assert kwargs["batch_size"] == 250
    assert kwargs["update_conflicts"] is True
    assert "unique_fields" not in kwargs
    assert "synced_at" in kwargs["update_fields"]


def test_backfill_viewer_index_supports_recommended_only_and_start_id():
    """Issue #2593: backfill_viewer_index が recommended_only と start_id フィルタを適用する。"""
    from scripts.maintenance.backfill_viewer_property_index import backfill_viewer_index

    p1 = _make_prop(50)
    e1 = _make_eval(p1, is_slack_notified=True)
    p2 = _make_prop(51)
    _e2 = _make_eval(p2, is_slack_notified=False)
    p3 = _make_prop(52)
    e3 = _make_eval(p3, is_slack_notified=True)

    synced_rec = backfill_viewer_index(batch_size=10, recommended_only=True)
    assert synced_rec == 2
    assert set(ViewerPropertyIndex.objects.values_list("evaluation_id", flat=True)) == {e1.id, e3.id}

    ViewerPropertyIndex.objects.all().delete()
    synced_from = backfill_viewer_index(batch_size=10, start_id=e1.id)
    assert synced_from == 2
    assert e1.id not in set(ViewerPropertyIndex.objects.values_list("evaluation_id", flat=True))
