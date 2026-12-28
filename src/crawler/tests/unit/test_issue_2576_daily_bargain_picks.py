"""
Issue #2576: Slack日次割安ピックアップ配信日時・AI多面鑑定レポートの Viewer API 連携テスト (TDD)
"""

from __future__ import annotations

import datetime
from decimal import Decimal
from unittest.mock import patch

import pytest
from main import app
from package.ml.viewer_index_sync import sync_viewer_index_for_evaluation
from package.models.evaluation import PropertyEvaluation
from package.models.sumifu import SumifuInvestmentApartment
from package.models.viewer import ViewerPropertyIndex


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
    ViewerPropertyIndex.objects.all().delete()
    PropertyEvaluation.objects.all().delete()
    SumifuInvestmentApartment.objects.all().delete()
    yield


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
        is_slack_notified=is_slack_notified,
        slack_notified_at=slack_notified_at,
        recommendation_reason=recommendation_reason,
        ai_positive_points=positive_points,
        ai_negative_points=negative_points,
        area_evaluation=area_evaluation,
        danchou_comment=danchou_comment,
    )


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
    sync_viewer_index_for_evaluation(ev_old, prop_old)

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
    sync_viewer_index_for_evaluation(ev_new, prop_new)

    prop_unnotified = _make_prop(3)
    ev_unnotified = _make_eval(prop_unnotified, is_slack_notified=False)
    sync_viewer_index_for_evaluation(ev_unnotified, prop_unnotified)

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
    """ViewerPropertyIndex が空でもレガシー経路で recommended_only=true と AIレポートが動作する。"""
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

    assert ViewerPropertyIndex.objects.count() == 0
    resp = client.get("/api/viewer/properties?recommended_only=true&limit=20")
    assert resp.status_code == 200
    items = resp.get_json()["items"]
    assert len(items) == 1
    assert items[0]["id"] == ev.id
    assert items[0]["isDailyPick"] is True
    assert items[0]["recommendationReason"] == "レガシー経路テスト"
    assert items[0]["aiReport"]["danchouComment"] == "団長テストコメント"


def test_dispatch_single_recommendation_skips_partial_sync_when_viewer_index_empty():
    """Issue #2579: ViewerPropertyIndex が空(未バックフィル)時は部分同期を行わずレガシーフォールバックを維持する。"""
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
    """send_recommendations の Slack 配信成功時、バックフィル済みなら slack_notified_at と ViewerPropertyIndex が即時同期される。"""
    from scripts.ops import send_recommendations as sr

    seed_prop = _make_prop(21)
    seed_ev = _make_eval(seed_prop, is_slack_notified=False)
    sync_viewer_index_for_evaluation(seed_ev, seed_prop)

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

    idx = ViewerPropertyIndex.objects.get(evaluation=ev)
    assert idx.is_slack_notified is True
    assert idx.slack_notified_at is not None
    assert idx.recommendation_reason == "P10割安テスト"
