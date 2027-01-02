"""Regression tests for batch auto-heal & Cloud Logging fixes (#2734, #2736, #2745, #2850)."""

from __future__ import annotations

import threading
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from bs4 import BeautifulSoup

from package.parser.baseParser import SkipPropertyException
from package.parser.daikyoParser import DaikyoMansionParser
from package.parser.fukuyaParser import FukuyaMansionParser
from package.parser.mecParser import MecInvestmentParser, MecMansionParser
from package.parser.tokyuParser import TokyuInvestmentApartmentParser
from package.utils.data_validator import PropertyDataValidator
from package.utils.list_checkpoint import ListCrawlCheckpoint
from scripts.maintenance import recrawl_anomalies


def test_c21_compact_studio_and_date_age_allowed_while_558_rejected():
    """#2734: Allow real 6.42m² studio & 30万円 aged condo (datetime.date); keep 5.58㎡ rejected."""
    studio = SimpleNamespace(
        propertyName="ロータリー本町",
        address="愛媛県松山市本町6丁目",
        traffic="伊予鉄道本町線 本町六丁目駅 徒歩1分",
        price=2_600_000,
        priceStr="260万円",
        senyuMenseki=Decimal("6.42"),
        senyuMensekiStr="6.42m²",
        madori="1R",
        chikunengetsu=date(1981, 2, 1),
        chikunengetsuStr="1981年02月",
        kaisu="11階/14階建",
    )
    ok, reasons = PropertyDataValidator.validate_property(studio, "mansion")
    assert ok, reasons

    aged_30 = SimpleNamespace(
        propertyName="豊照マンション",
        address="新潟県新潟市中央区東湊町通2ノ町",
        traffic="JR新潟駅 徒歩20分",
        price=300_000,
        priceStr="30万円",
        senyuMenseki=Decimal("30.81"),
        senyuMensekiStr="30.81m²",
        madori="2DK",
        chikunengetsu=date(1970, 7, 1),
        chikunengetsuStr="1970年07月",
        kaisu="7階/9階建",
    )
    ok30, reasons30 = PropertyDataValidator.validate_property(aged_30, "mansion")
    assert ok30, reasons30

    tiny = SimpleNamespace(
        propertyName="誤取得物件",
        address="東京都新宿区西新宿1-1-1",
        traffic="JR新宿駅 徒歩5分",
        price=12_000_000,
        priceStr="1,200万円",
        senyuMenseki=Decimal("5.58"),
        senyuMensekiStr="5.58",
        madori="1K",
        chikunengetsu=date(1995, 1, 1),
        kaisu="3階/10階建",
    )
    ok_tiny, reasons_tiny = PropertyDataValidator.validate_property(tiny, "mansion")
    assert not ok_tiny
    assert any("面積異常" in r for r in reasons_tiny)


def test_fukuya_99man_aged_danchi_and_main_ttl_heading():
    """#2736: Normalize parenthesized era year & prefer h1.mainTtl over header logo h1."""
    danchi_date = SimpleNamespace(
        propertyName="狭山住宅４号棟",
        address="大阪府大阪狭山市西山台5丁目",
        traffic="南海高野線 金剛駅 バス10分",
        price=990_000,
        priceStr="99万円",
        senyuMenseki=Decimal("48.85"),
        senyuMensekiStr="48.85㎡",
        madori="3K",
        chikunengetsu=date(1972, 8, 1),
        chikunengetsuStr="1972（昭和47年）年8月(築54年)",
        kaisu="4階/地上5階",
    )
    ok_d, reasons_d = PropertyDataValidator.validate_property(danchi_date, "mansion")
    assert ok_d, reasons_d

    danchi_str = SimpleNamespace(**{**danchi_date.__dict__, "chikunengetsu": None})
    ok_s, reasons_s = PropertyDataValidator.validate_property(danchi_str, "mansion")
    assert ok_s, reasons_s

    html = """
    <html><head><title>狭山住宅４号棟／大阪府大阪狭山市の中古マンション｜福屋不動産販売_61242711000</title></head>
    <body>
      <h1>FUKUYA</h1>
      <h1 class="contIn fwN">狭山住宅４号棟の物件詳細ページ｜大阪府大阪狭山市の新築・中古マンション</h1>
      <h1 class="mainTtl">狭山住宅４号棟</h1>
      <table><tr><th>価格</th><td>99万円</td></tr></table>
    </body></html>
    """
    parser = FukuyaMansionParser()
    assert parser._parsePropertyName(BeautifulSoup(html, "html.parser")) == "狭山住宅４号棟"


def test_mec_biz_url_rejected_on_switch_and_direct_parse():
    """#2745: Enforce target_parser._reject_non_property_url during dynamic parser switch & direct parse."""
    biz_url = "https://www.mec-h.com/biz/U11X20585"
    html = """
    <html>
      <head><title>ノアハイツ四条｜投資事業用不動産 ハウスネットBiz</title></head>
      <body>
        <h1>区分（店舗・事務所） ノアハイツ四条</h1>
        <dl>
          <dt>物件名</dt><dd>ノアハイツ四条</dd>
          <dt>所在地</dt><dd>京都府京都市下京区唐津屋町</dd>
          <dt>価格</dt><dd>7,980万円</dd>
          <dt>専有面積</dt><dd>141.37㎡</dd>
          <dt>階数</dt><dd>2階/10階建て</dd>
          <dt>築年月</dt><dd>1982年05月</dd>
        </dl>
      </body>
    </html>
    """
    soup = BeautifulSoup(html, "html.parser")
    inv_parser = MecInvestmentParser()
    item = inv_parser.createEntity()
    item.pageUrl = biz_url

    with patch("package.parser.baseParser.PropertyTypeDetector.detect", return_value="mansion"):
        with pytest.raises(SkipPropertyException) as exc_info:
            inv_parser._maybe_switch_parser(biz_url, "ノアハイツ四条", soup, {"物件名": "ノアハイツ四条"}, item)
        assert exc_info.value.permanent is True

    mansion_parser = MecMansionParser()
    m_item = mansion_parser.createEntity()
    m_item.pageUrl = biz_url
    with pytest.raises(SkipPropertyException) as exc_info2:
        mansion_parser._parsePropertyDetailPage(m_item, soup)
    assert exc_info2.value.permanent is True


def test_tokyu_jigyo_self_occupied_exempts_missing_yield_and_rent():
    """#2850: Owner-occupied / vacant investment listings omit yield/rent without PARSER_EXTRACTION_ERROR."""
    parser = TokyuInvestmentApartmentParser()
    self_occ = SimpleNamespace(
        pageUrl="https://www.livable.co.jp/jigyo/C1426YY26/",
        propertyName="神奈川県横浜市中区上野町３丁目",
        price=110_000_000,
        address="神奈川県横浜市中区上野町３丁目",
        grossYield=None,
        annualRent=0,
        monthlyRent=None,
        currentStatus="自己使用中",
        genkyo="自己使用中",
    )
    assert parser.validate_extracted_fields(self_occ) == []

    rented = SimpleNamespace(
        pageUrl="https://www.livable.co.jp/jigyo/C1426YY27/",
        propertyName="賃貸中アパート",
        price=110_000_000,
        address="神奈川県横浜市中区上野町３丁目",
        grossYield=None,
        annualRent=0,
        monthlyRent=None,
        currentStatus="賃貸中",
        genkyo="賃貸中",
    )
    errors = parser.validate_extracted_fields(rented)
    failed_fields = {e["field"] for e in errors}
    assert "grossYield" in failed_fields
    assert "annualRent" in failed_fields


@pytest.mark.asyncio
async def test_daikyo_step_pref_page_records_activity_and_touches_watchdog():
    """#2850: DaikyoParser._step_pref_page reports activity and touches crawler progress."""
    parser = DaikyoMansionParser()
    parser._getContent = AsyncMock(return_value="<html><body></body></html>")
    parser.parseNextPage = AsyncMock(return_value="")

    with (
        patch("package.parser.daikyoParser.record_thread_activity") as mock_activity,
        patch("package.parser.daikyoParser.touch_crawler_progress") as mock_touch,
    ):
        await parser._step_pref_page(MagicMock(), "https://www.daikyo-anabuki.co.jp/buy/mansion/p13/", set(), set())
        mock_activity.assert_called_once_with(
            "middle_page_fetch",
            current_url="https://www.daikyo-anabuki.co.jp/buy/mansion/p13/",
        )
        mock_touch.assert_called_once_with("daikyo", "mansion")


def test_list_checkpoint_concurrent_saves_do_not_collide(tmp_path: Path):
    """#2850: Concurrent ListCrawlCheckpoint.save calls from same PID use unique temp files."""
    ckpt = ListCrawlCheckpoint("ParseMitsuiKodateListFuncAsync", checkpoint_dir=tmp_path)
    errors: list[Exception] = []

    def _worker(idx: int) -> None:
        try:
            for j in range(15):
                ckpt.save(completed_start_urls=[f"https://example.com/{idx}/{j}"], pages_done=j)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=_worker, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == []
    assert ckpt.path.exists()
    assert list(tmp_path.glob("*.tmp.*")) == []


def test_recrawl_anomalies_excludes_local_waf_sites_on_cloud_run(monkeypatch: pytest.MonkeyPatch):
    """#2850: On Cloud Run without explicit --company, exclude local-only WAF sites."""

    class _FakeQS:
        def __init__(self) -> None:
            self.filter_calls: list[dict] = []
            self.exclude_calls: list[dict] = []

        def filter(self, *args, **kwargs):
            self.filter_calls.append(kwargs)
            return self

        def exclude(self, *args, **kwargs):
            self.exclude_calls.append(kwargs)
            return self

        def order_by(self, *args, **kwargs):
            return self

        def __iter__(self):
            return iter([])

    qs_cloud = _FakeQS()
    monkeypatch.setenv("CLOUD_RUN_JOB", "realestate-recrawl-anomalies-prod")
    with patch.object(recrawl_anomalies.PropertyEvaluation.objects, "filter", return_value=qs_cloud):
        recrawl_anomalies._fetch_assigned_targets_once(task_index=None, task_count=1)
    assert any(
        "company__in" in call and "kenbiya" in call["company__in"] and "athome" in call["company__in"]
        for call in qs_cloud.exclude_calls
    )

    qs_explicit = _FakeQS()
    with patch.object(recrawl_anomalies.PropertyEvaluation.objects, "filter", return_value=qs_explicit):
        recrawl_anomalies._fetch_assigned_targets_once(task_index=None, task_count=1, company="kenbiya")
    assert all("company__in" not in call for call in qs_explicit.exclude_calls)

    qs_local = _FakeQS()
    monkeypatch.delenv("CLOUD_RUN_JOB", raising=False)
    monkeypatch.delenv("CLOUD_RUN_EXECUTION", raising=False)
    with patch.object(recrawl_anomalies.PropertyEvaluation.objects, "filter", return_value=qs_local):
        recrawl_anomalies._fetch_assigned_targets_once(task_index=None, task_count=1)
    assert all("company__in" not in call for call in qs_local.exclude_calls)
