"""Regression tests for ProxySQL safe stop check and 2026-12-10 recrawl fixes."""
from unittest.mock import MagicMock, patch

import pytest
from bs4 import BeautifulSoup

from package.parser.baseParser import ParserBase, SkipPropertyException
from package.parser.mizuhoParser import MizuhoMansionParser
from package.parser.tohoParser import TohoKodateParser
from package.utils.url_router import UrlRouter
from scripts.ops.run_ttl_expired_recrawl import LocalProdInfraContext


def test_proxysql_stop_skips_when_other_crawler_processes_active():
    ctx = LocalProdInfraContext(
        stop_if_idle_on_exit=True,
        force_stop_proxysql_on_exit=True,
    )
    ctx.started_proxysql = True
    with (
        patch.object(ctx, "_stop_watchdog_thread"),
        patch.object(ctx, "_has_other_active_crawler_processes", return_value=True),
        patch("scripts.ops.run_ttl_expired_recrawl._run_safe_proxysql_stop_check") as mock_stop,
        patch("scripts.ops.run_ttl_expired_recrawl.connection.close"),
    ):
        ctx.__exit__(None, None, None)
        mock_stop.assert_not_called()


def test_proxysql_stop_always_enables_traffic_check():
    ctx = LocalProdInfraContext(
        stop_if_idle_on_exit=True,
        force_stop_proxysql_on_exit=True,
    )
    ctx.started_proxysql = True
    with (
        patch.object(ctx, "_stop_watchdog_thread"),
        patch.object(ctx, "_has_other_active_crawler_processes", return_value=False),
        patch("scripts.ops.run_ttl_expired_recrawl._run_safe_proxysql_stop_check") as mock_stop,
        patch("scripts.ops.run_ttl_expired_recrawl.connection.close"),
    ):
        ctx.__exit__(None, None, None)
        mock_stop.assert_called_once_with(skip_traffic_check=False)


def test_soup_from_content_decodes_bytes_on_fallback():
    raw = "<html><body><h1>テスト</h1></body></html>".encode("utf-8")
    with patch("package.parser.baseParser.BeautifulSoup", side_effect=[MemoryError("oom"), BeautifulSoup(raw.decode("utf-8"), "html.parser")]) as mock_bs:
        soup = ParserBase._soup_from_content(raw, "utf-8")
        assert soup.find("h1").get_text() == "テスト"
        # Second call must pass decoded str, not bytes
        second_call_arg = mock_bs.call_args_list[1].args[0]
        assert isinstance(second_call_arg, str)


def test_toho_kodate_parses_nobeyuka_menseki():
    html = """
    <html><body>
      <div class="hyo_t">延床面積</div>
      <div class="hyo_txt">99.11m&sup2;(登記)</div>
      <div class="hyo_t">土地面積</div>
      <div class="hyo_txt">88.87m&sup2;(登記)</div>
    </body></html>
    """
    soup = BeautifulSoup(html, "lxml")
    parser = TohoKodateParser()
    specs = {"延床面積": "99.11㎡(登記)", "土地面積": "88.87㎡(登記)"}
    assert float(parser._parseTatemonoMenseki(soup, specs)) == pytest.approx(99.11)


def test_mizuho_mansion_rejects_commercial_property():
    parser = MizuhoMansionParser()
    html = """
    <html><body>
      <div class="detailTitle"><div class="h3Title">シャン・川西3号棟【店舗・事務所（区分）】</div></div>
      <div class="price">1,500万円</div>
      <table>
        <tr><th>所在地</th><td>東京都世田谷区</td></tr>
        <tr><th>専有面積</th><td>45.00㎡</td></tr>
      </table>
    </body></html>
    """
    soup = BeautifulSoup(html, "lxml")
    with pytest.raises(SkipPropertyException) as exc_info:
        item = parser.createEntity()
        item.pageUrl = "https://www.mizuho-re.co.jp/investors/property/001201215492/"
        parser._parsePropertyDetailPage(item, soup)
    assert exc_info.value.permanent is True


def test_misawa_detail_url_resolves():
    res = UrlRouter.resolve("https://realestate.misawa.co.jp/search/sale/detail/9537092/")
    assert res is not None
    assert res["site"] == "misawa"
