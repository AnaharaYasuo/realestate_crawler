"""Issue #2615: ViewerPropertyIndex の日次3段自動差分同期・週次フルリコンサイルの単体テスト。"""

from __future__ import annotations

import datetime

import pytest
from package.ml.viewer_index_sync import sync_viewer_index_for_evaluation
from package.models.evaluation import PropertyEvaluation, PropertyPriceHistory
from package.models.sumifu import SumifuInvestmentApartment
from package.models.viewer import ViewerPropertyIndex
from scripts.maintenance.backfill_viewer_property_index import (
    increment_stale_days_on_market,
    reconcile_delisted_viewer_index,
    run_daily_delta_sync,
    sync_delta_viewer_index,
    sync_missing_or_revived_viewer_index,
)
from scripts.ops.run_ml_pipeline import _build_viewer_index_sync_cmd


@pytest.fixture(autouse=True)
def _clean_tables():
    ViewerPropertyIndex.objects.all().delete()
    PropertyPriceHistory.objects.all().delete()
    PropertyEvaluation.objects.all().delete()
    SumifuInvestmentApartment.objects.all().delete()
    yield
    ViewerPropertyIndex.objects.all().delete()
    PropertyPriceHistory.objects.all().delete()
    PropertyEvaluation.objects.all().delete()
    SumifuInvestmentApartment.objects.all().delete()


def _make_prop(seq: int, price: int = 80_000_000) -> SumifuInvestmentApartment:
    return SumifuInvestmentApartment.objects.create(
        propertyName=f"同期テスト物件{seq}",
        pageUrl=f"https://example.com/sync-test/{seq}",
        price=price,
        priceStr=f"{price // 10_000:,}万円",
        address=f"東京都港区赤坂1-{seq}",
        address1="東京都",
        address2="港区",
        traffic="東京メトロ千代田線「赤坂」駅 徒歩5分",
        station1="赤坂",
        railway1="東京メトロ千代田線",
        railwayWalkMinute1=5,
        tochiMenseki=180.0,
        tatemonoMenseki=200.0,
        kouzou="RC造",
        kaisu=3,
        kaisuStr="3階建",
        chikunengetsu=datetime.date(2005, 4, 1),
        chikunengetsuStr="2005年4月",
        grossYield=8.2,
        annualRent=6_560_000,
        monthlyRent=546_666,
    )


def _make_eval(
    prop: SumifuInvestmentApartment,
    *,
    is_published: bool = True,
    duplicate_of: PropertyEvaluation | None = None,
    analyzed_at: datetime.datetime | None = None,
    last_recrawled_at: datetime.datetime | None = None,
    slack_notified_at: datetime.datetime | None = None,
    is_slack_notified: bool = False,
) -> PropertyEvaluation:
    return PropertyEvaluation.objects.create(
        company="sumifu",
        property_type="invest_apartment",
        property_id=prop.pk,
        property_url=prop.pageUrl,
        is_published=is_published,
        duplicate_of=duplicate_of,
        first_stage_predicted_price=92_000_000.0,
        total_investment_score=80.0,
        analyzed_at=analyzed_at,
        last_recrawled_at=last_recrawled_at,
        slack_notified_at=slack_notified_at,
        is_slack_notified=is_slack_notified,
    )


def test_reconcile_delisted_marks_delisted_and_duplicated_rows_unpublished():
    """掲載終了および名寄せ重複統合されたレコードが SQL 1 本で is_published=False になること。"""
    p_keep = _make_prop(1)
    p_delist = _make_prop(2)
    p_dup = _make_prop(3)

    e_keep = _make_eval(p_keep, is_published=True)
    e_delist = _make_eval(p_delist, is_published=True)
    e_dup = _make_eval(p_dup, is_published=True)

    for ev, prop in ((e_keep, p_keep), (e_delist, p_delist), (e_dup, p_dup)):
        sync_viewer_index_for_evaluation(ev, prop)

    # 元レコードを掲載終了・重複統合へ変更
    PropertyEvaluation.objects.filter(pk=e_delist.pk).update(is_published=False)
    PropertyEvaluation.objects.filter(pk=e_dup.pk).update(duplicate_of=e_keep)

    updated = reconcile_delisted_viewer_index()
    assert updated == 2
    assert ViewerPropertyIndex.objects.get(evaluation=e_keep).is_published is True
    assert ViewerPropertyIndex.objects.get(evaluation=e_delist).is_published is False
    assert ViewerPropertyIndex.objects.get(evaluation=e_dup).is_published is False


def test_sync_missing_or_revived_recovers_new_and_promoted_rows():
    """未登録レコードおよび名寄せ解除・再掲載で復活したレコードが漏れなく回収されること。"""
    p_new = _make_prop(10)
    p_revived = _make_prop(11)
    p_already = _make_prop(12)

    e_new = _make_eval(p_new, is_published=True)
    e_revived = _make_eval(p_revived, is_published=True)
    e_already = _make_eval(p_already, is_published=True)

    # revived は ViewerPropertyIndex 側が is_published=False になっている状態を再現
    sync_viewer_index_for_evaluation(e_revived, p_revived)
    ViewerPropertyIndex.objects.filter(evaluation=e_revived).update(is_published=False)
    sync_viewer_index_for_evaluation(e_already, p_already)

    synced = sync_missing_or_revived_viewer_index(batch_size=10)
    assert synced == 2
    assert ViewerPropertyIndex.objects.get(evaluation=e_new).is_published is True
    assert ViewerPropertyIndex.objects.get(evaluation=e_revived).is_published is True


def test_sync_delta_captures_all_four_update_triggers():
    """analyzed_at / last_recrawled_at / slack_notified_at / PropertyPriceHistory の4経路すべてを拾うこと。"""
    now = datetime.datetime(2026, 12, 29, 3, 0, tzinfo=datetime.UTC)
    old = now - datetime.timedelta(days=10)
    recent = now - datetime.timedelta(hours=4)

    p_analyzed = _make_prop(20, price=7100)
    p_recrawled = _make_prop(21, price=7200)
    p_slack = _make_prop(22, price=7300)
    p_price_hist = _make_prop(23, price=7400)
    p_stale = _make_prop(24, price=7500)

    e_analyzed = _make_eval(p_analyzed, analyzed_at=recent)
    e_recrawled = _make_eval(p_recrawled, analyzed_at=old, last_recrawled_at=recent)
    e_slack = _make_eval(p_slack, analyzed_at=old, is_slack_notified=True, slack_notified_at=recent)
    e_price_hist = _make_eval(p_price_hist, analyzed_at=old)
    e_stale = _make_eval(p_stale, analyzed_at=old)

    hist = PropertyPriceHistory.objects.create(
        company="sumifu",
        property_type="invest_apartment",
        property_url=p_price_hist.pageUrl,
        old_price=79_000_000,
        new_price=74_000_000,
        price_diff=-5_000_000,
    )
    PropertyPriceHistory.objects.filter(pk=hist.pk).update(recorded_at=recent)

    synced = sync_delta_viewer_index(lookback_hours=36, batch_size=10, now_utc=now)
    assert synced == 4
    synced_ids = set(ViewerPropertyIndex.objects.values_list("evaluation_id", flat=True))
    assert synced_ids == {e_analyzed.id, e_recrawled.id, e_slack.id, e_price_hist.id}
    assert e_stale.id not in synced_ids


def test_increment_stale_days_on_market_is_idempotent_within_same_jst_day():
    """同日 JST 内に 2 回実行しても days_on_market が二重加算されないこと。"""
    now = datetime.datetime(2026, 12, 29, 3, 0, tzinfo=datetime.UTC)  # 2026-12-29 12:00 JST
    yesterday = now - datetime.timedelta(days=1)

    p = _make_prop(30)
    ev = _make_eval(p)
    sync_viewer_index_for_evaluation(ev, p)
    ViewerPropertyIndex.objects.filter(evaluation=ev).update(days_on_market=10, synced_at=yesterday)

    first = increment_stale_days_on_market(now_utc=now)
    assert first == 1
    assert ViewerPropertyIndex.objects.get(evaluation=ev).days_on_market == 11

    second = increment_stale_days_on_market(now_utc=now + datetime.timedelta(hours=1))
    assert second == 0
    assert ViewerPropertyIndex.objects.get(evaluation=ev).days_on_market == 11


def test_run_daily_delta_sync_end_to_end():
    """run_daily_delta_sync が 4 ステップを統合実行し統計 dict を返すこと。"""
    now = datetime.datetime(2026, 12, 29, 3, 0, tzinfo=datetime.UTC)
    p = _make_prop(40)
    _make_eval(p, analyzed_at=now - datetime.timedelta(hours=2))

    stats = run_daily_delta_sync(lookback_hours=36, batch_size=10, now_utc=now)
    assert stats["delisted"] == 0
    assert stats["missing_or_revived"] == 1
    assert stats["delta_synced"] == 1
    assert stats["days_incremented"] == 0


def test_build_viewer_index_sync_cmd_switches_between_delta_and_sunday_full():
    """月〜土は --mode delta、日曜 JST は --mode full が選択されること。"""
    jst = datetime.timezone(datetime.timedelta(hours=9))
    tuesday = datetime.datetime(2026, 12, 29, 7, 0, tzinfo=jst)  # weekday() == 1
    sunday = datetime.datetime(2027, 1, 3, 7, 0, tzinfo=jst)  # weekday() == 6

    cmd_weekday, label_weekday = _build_viewer_index_sync_cmd("/app/scripts", now_jst=tuesday)
    assert "--mode" in cmd_weekday and "delta" in cmd_weekday
    assert "Delta" in label_weekday

    cmd_sunday, label_sunday = _build_viewer_index_sync_cmd("/app/scripts", now_jst=sunday)
    assert "--mode" in cmd_sunday and "full" in cmd_sunday
    assert "Full" in label_sunday


def test_increment_stale_days_on_market_chunks_large_updates():
    """Issue #2635: チャンク単位 UPDATE でも全対象レコードが漏れなく +1 され、2回目は冪等に 0 件となること。"""
    now = datetime.datetime(2026, 12, 30, 3, 0, tzinfo=datetime.UTC)
    yesterday = now - datetime.timedelta(days=1)

    evals = []
    for seq in range(50, 55):
        prop = _make_prop(seq)
        ev = _make_eval(prop)
        sync_viewer_index_for_evaluation(ev, prop)
        ViewerPropertyIndex.objects.filter(evaluation=ev).update(days_on_market=5, synced_at=yesterday)
        evals.append(ev)

    first = increment_stale_days_on_market(now_utc=now, batch_size=2)
    assert first == 5
    for ev in evals:
        assert ViewerPropertyIndex.objects.get(evaluation=ev).days_on_market == 6

    second = increment_stale_days_on_market(now_utc=now + datetime.timedelta(minutes=10), batch_size=2)
    assert second == 0


def test_reconcile_delisted_chunks_large_updates():
    """Issue #2635: チャンク単位 UPDATE でも掲載終了レコードが全件 is_published=False になること。"""
    evals = []
    for seq in range(60, 65):
        prop = _make_prop(seq)
        ev = _make_eval(prop, is_published=True)
        sync_viewer_index_for_evaluation(ev, prop)
        PropertyEvaluation.objects.filter(pk=ev.pk).update(is_published=False)
        evals.append(ev)

    updated = reconcile_delisted_viewer_index(batch_size=2)
    assert updated == 5
    for ev in evals:
        assert ViewerPropertyIndex.objects.get(evaluation=ev).is_published is False
