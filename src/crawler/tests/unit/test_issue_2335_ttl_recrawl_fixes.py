import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from bs4 import BeautifulSoup

from package.api.api import DetailFetchCircuitBreaker, _server_busy_abort_event
from package.parser.baseParser import ServerBusyException, SkipPropertyException
from package.parser.kenbiyaParser import KenbiyaParserBase
from package.parser.mitsuiParser import MitsuiKodateParser, MitsuiTochiParser
from package.parser.odakyuParser import OdakyuInvestmentParser
from package.parser.sumifuParser import SumifuInvestmentApartmentParser
from scripts.ops import run_ttl_expired_recrawl as recrawl_mod
from scripts.ops.run_ttl_expired_recrawl import TtlDirectDetailProc, TtlTarget


def test_kenbiya_503_recovery_returns_false_without_router_password(tmp_path, monkeypatch):
    """ルーターパスワード未設定環境では600秒スリープせず即Falseを返すこと"""
    monkeypatch.setenv("KENBIYA_THROTTLE_DISABLED", "false")
    monkeypatch.setenv("KENBIYA_CROSS_PROCESS_LOCK_DISABLED", "false")
    monkeypatch.setenv("KENBIYA_503_PPPOE_RECOVERY_DISABLED", "false")
    monkeypatch.setenv("KENBIYA_RATE_LIMIT_STATE_FILE", str(tmp_path / "state.json"))
    monkeypatch.delenv("GL_ROUTER_PASSWORD", raising=False)

    sleep_mock = AsyncMock()
    with patch("package.parser.kenbiyaParser.asyncio.sleep", sleep_mock):
        handled = asyncio.run(
            KenbiyaParserBase._handle_503_with_pppoe_recovery("https://www.kenbiya.com/pp1/s/tokyo/re_1/")
        )

    assert handled is False
    sleep_mock.assert_not_called()


def test_ttl_direct_detail_proc_honors_host_circuit_breaker_and_isolates_server_busy(monkeypatch):
    """TtlDirectDetailProcはホスト単位サーキットブレーカーを尊重しServerBusyで他社を止めないこと"""
    host = "blocked-test.example.com"
    breaker = DetailFetchCircuitBreaker(threshold=3)
    monkeypatch.setattr(recrawl_mod, "_detail_circuit_breaker", breaker)
    _server_busy_abort_event.clear()

    target = TtlTarget(
        company="kenbiya",
        property_type="apartment",
        property_url=f"https://{host}/item/1",
    )
    parser = MagicMock()
    parser.parsePropertyDetailPage = AsyncMock(side_effect=ServerBusyException("HTTP 503"))
    shared_session = MagicMock()
    shared_session.closed = False

    proc = TtlDirectDetailProc(
        target=target,
        resolved_parser=parser,
        timeout_sec=30,
        shared_session=shared_session,
        domain_concurrency=2,
    )

    # ServerBusyException should NOT set global _server_busy_abort_event,
    # and should count towards host circuit breaker until open.
    for _ in range(3):
        item, is_delisted, err = proc._classify_fetch_exception(ServerBusyException("HTTP 503"))
        assert (item, is_delisted, err) == (None, False, None)
        assert not _server_busy_abort_event.is_set()

    assert breaker.is_open(host)

    # Once open, _execute_single_detail_fetch must short-circuit without calling parser
    result = asyncio.run(proc._execute_single_detail_fetch())
    assert result is None
    parser.parsePropertyDetailPage.assert_not_called()

    _server_busy_abort_event.clear()


def test_mitsui_cross_path_tochi_and_kodate_allowed_when_html_matches():
    """HTML上の実種別が一致する三井リハウスのクロスパス物件は直接再クロールでも許可されること"""
    tochi_parser = MitsuiTochiParser()
    tochi_item = tochi_parser.createEntity()
    tochi_item.pageUrl = "https://www.rehouse.co.jp/buy/kodate/bkdetail/F24BRA11/"
    tochi_soup = BeautifulSoup(
        "<html><head><title>武蔵野市吉祥寺南町4丁目 土地の物件情報｜三井のリハウス</title></head>"
        "<body><h1>武蔵野市吉祥寺南町4丁目 土地</h1></body></html>",
        "html.parser",
    )
    with pytest.raises(SkipPropertyException) as exc_tochi:
        tochi_parser._parsePropertyDetailPage(tochi_item, tochi_soup)
    assert "Non-tochi URL" not in str(exc_tochi.value)

    kodate_parser = MitsuiKodateParser()
    kodate_item = kodate_parser.createEntity()
    kodate_item.pageUrl = "https://www.rehouse.co.jp/buy/tochi/bkdetail/FQ3BRA0C/"
    kodate_soup = BeautifulSoup(
        "<html><head><title>足立区新田3丁目 新築戸建の物件情報｜三井のリハウス</title></head>"
        "<body><h1>足立区新田3丁目 新築戸建</h1></body></html>",
        "html.parser",
    )
    with pytest.raises(SkipPropertyException) as exc_kodate:
        kodate_parser._parsePropertyDetailPage(kodate_item, kodate_soup)
    assert "Non-kodate URL" not in str(exc_kodate.value)


def test_sumifu_cross_type_url_guard_raises_permanent_skip():
    """SumifuのクロスタイプURL拒否はpermanent=Trueで永久除外されること"""
    parser = SumifuInvestmentApartmentParser()
    item = parser.createEntity()
    item.pageUrl = "https://www.stepon.co.jp/tochi/detail_94611052/"
    soup = BeautifulSoup(
        "<html><head><title>宮城野区宮城野２丁目土地｜土地の購入なら住友不動産ステップへ</title></head>"
        "<body><h1>宮城野区宮城野２丁目土地</h1></body></html>",
        "html.parser",
    )
    with pytest.raises(SkipPropertyException) as exc_info:
        parser._check_sumifu_url_guard(
            item,
            soup,
            (parser._SUMIFU_TOCHI_DETAIL,),
            ("アパート", "一棟", "マンション", "ビル"),
        )
    assert exc_info.value.permanent is True


def test_odakyu_investment_missing_yield_raises_permanent_skip():
    """OdakyuInvestmentParserで利回り/賃料欠損時はpermanent=Trueで永久除外されること"""
    parser = OdakyuInvestmentParser()
    item = parser.createEntity()
    item.pageUrl = "https://www.odakyu-chukai.com/land/detail/B01422-000724/"
    soup = BeautifulSoup(
        "<html><head><title>相模原市中央区緑が丘2丁目売地｜小田急不動産</title></head>"
        "<body><h1>相模原市中央区緑が丘2丁目売地</h1></body></html>",
        "html.parser",
    )
    with pytest.raises(SkipPropertyException) as exc_info:
        parser._parsePropertyDetailPage(item, soup)
    assert exc_info.value.permanent is True
