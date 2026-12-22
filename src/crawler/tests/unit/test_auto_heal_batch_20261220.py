"""Regression tests for batch auto-heal fixes (#2057, #2075, #2131, #2239, #2240, #2295-#2298, #2325, #2326)."""
from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from bs4 import BeautifulSoup

from package.parser.baseParser import (
    AccessBlockedException,
    ServerBusyException,
    SkipPropertyException,
)
from package.parser.mizuhoParser import MizuhoInvestmentParser
from package.parser.odakyuParser import OdakyuMansionParser
from package.parser.rearieParser import RearieKodateParser, RearieMansionParser, RearieTochiParser
from package.parser.reguideParser import ReguideInvestmentParser
from package.parser.smtrcParser import SmtrcMansionParser


def test_rearie_allows_repros_api_detail_urls():
    """#2131/#2239/#2240: RearieParser must allow phfudousan.repros.jp detail API URLs."""
    for parser_cls, ep in (
        (RearieMansionParser, "kubunDetail"),
        (RearieKodateParser, "kodateDetail"),
        (RearieTochiParser, "tochiDetail"),
    ):
        parser = parser_cls()
        url = f"https://phfudousan.repros.jp/api/v1/{ep}/?id=33753&key=32df8d8a-58fb-5d59-ab6a-6e6c09239add"
        assert parser.is_allowed_property_url(url) is True


@pytest.mark.asyncio
async def test_mizuho_list_waf_block_falls_back_to_empty_html_for_sitemap():
    """#2295-#2298: List URL WAF block should return empty HTML so parseRootPage runs sitemap fallback."""
    parser = MizuhoInvestmentParser()
    list_url = "https://www.mizuho-re.co.jp/investors/search/area/all_apartment/pref_13/list/"
    with (
        patch(
            "package.utils.mizuho_bypass.fetch_mizuho_via_curl_cffi",
            new=AsyncMock(return_value=(None, "")),
        ),
        patch(
            "package.utils.mizuho_bypass.get_mizuho_page_html",
            new=AsyncMock(side_effect=RuntimeError("MizuhoBypass: WAF blocked detail (200)")),
        ),
    ):
        html = await parser._playwright_bypass_or_raise(list_url, 403)
    assert html == b"<html><body></body></html>"
    assert parser._last_url == list_url


def test_odakyu_property_name_skips_empty_logo_h1():
    """#2325: Odakyu LS1 pages have an empty logo <h1> before the actual property name <h1>."""
    html = (
        "<html><head><title>【LS1】神奈川県横浜市 マンション（区分）</title></head>"
        "<body><h1><img src='logo.png' alt=''/></h1><h1>ZOOM横濱EAST</h1></body></html>"
    )
    parser = OdakyuMansionParser()
    soup = BeautifulSoup(html, "html.parser")
    assert parser._parsePropertyName(soup) == "ZOOM横濱EAST"


def test_odakyu_mansion_skips_commercial_store_listing():
    """#2325: OdakyuMansionParser should skip non-mansion commercial store listings on LS1."""
    html = (
        "<html><head><title>【LS1】東京都町田市玉川学園７丁目 売店舗 4,800万円</title></head>"
        "<body><h1></h1><h1>玉川学園7丁目</h1></body></html>"
    )
    parser = OdakyuMansionParser()
    item = parser.createEntity()
    soup = BeautifulSoup(html, "html.parser")
    with pytest.raises(SkipPropertyException):
        parser._parsePropertyDetailPage(item, soup)


def test_reguide_skips_zero_annual_rent_and_missing_yield():
    """#2326: RE-Guide vacant store with annualRent=0 and grossYield='-' should be skipped."""
    html = """
    <html><head><title>新大阪ハイツ 売り店舗・売り事務所(区分)</title></head>
    <body>
      <h1>新大阪ハイツ</h1>
      <table>
        <tr><th>価格(税込)</th><td>1,980万円</td></tr>
        <tr><th>満室想定年間収入</th><td>0円</td></tr>
        <tr><th>満室想定表面利回り</th><td>-</td></tr>
        <tr><th>現況</th><td>空家</td></tr>
      </table>
    </body></html>
    """
    parser = ReguideInvestmentParser()
    item = parser.createEntity()
    soup = BeautifulSoup(html, "html.parser")
    with pytest.raises(SkipPropertyException):
        parser._parsePropertyDetailPage(item, soup)


@pytest.mark.asyncio
async def test_smtrc_waf_small_content_raises_server_busy_without_chained_access_blocked():
    """#2075: Smtrc Playwright small-content fallback should raise ServerBusyException without chaining."""
    parser = SmtrcMansionParser()
    url = "https://smtrc.jp/list/Listviewinvest/index?proptype=33&prefcode=13"
    with (
        patch(
            "package.parser.baseParser.ParserBase._getContent",
            new=AsyncMock(side_effect=AccessBlockedException("HTTP Status 403 Forbidden")),
        ),
        patch.object(
            parser,
            "_smtrc_fetch_with_curl_cffi",
            new=AsyncMock(return_value=b""),
        ),
        patch.object(
            parser,
            "_smtrc_fetch_with_playwright",
            new=AsyncMock(return_value=b"<html>blocked</html>"),
        ),
        patch("asyncio.sleep", new=AsyncMock()),
    ):
        with pytest.raises(ServerBusyException) as exc_info:
            await parser._getContent(None, url)
    assert exc_info.value.__cause__ is None
    assert exc_info.value.__suppress_context__ is True
