import asyncio
from unittest.mock import AsyncMock

import pytest
from bs4 import BeautifulSoup

from package.api.api import ParseMiddlePageAsyncBase
from package.models.heim import HeimTochi
from package.models.reguide import ReguideInvestment
from package.parser.baseParser import LoadPropertyPageException, SkipPropertyException
from package.parser.heimParser import HeimTochiParser
from package.parser.rearieParser import RearieMansionParser
from package.parser.reguideParser import ReguideInvestmentParser


class _DummyMiddleProc:
    def __init__(self, fetch_mock):
        self._fetch_middle_page_response = fetch_mock


def test_fetch_page_or_stop_gracefully_stops_on_subsequent_page_even_when_all_results_empty():
    proc = _DummyMiddleProc(
        AsyncMock(
            side_effect=LoadPropertyPageException(
                "Timeout after 3 attempts for URL: https://www.sumai1.com/buyers/mansion/tod_13/page/79?"
            )
        )
    )

    result = asyncio.run(
        ParseMiddlePageAsyncBase._fetch_page_or_stop(
            proc,
            session=None,
            current_url="https://www.sumai1.com/buyers/mansion/tod_13/page/79?",
            start_url="https://www.sumai1.com/buyers/mansion/tod_13/",
            all_results=[],
        )
    )
    assert result is None


def test_fetch_page_or_stop_reraises_on_start_url():
    proc = _DummyMiddleProc(
        AsyncMock(side_effect=LoadPropertyPageException("Timeout on page 1"))
    )

    with pytest.raises(LoadPropertyPageException):
        asyncio.run(
            ParseMiddlePageAsyncBase._fetch_page_or_stop(
                proc,
                session=None,
                current_url="https://www.sumai1.com/buyers/mansion/tod_13/",
                start_url="https://www.sumai1.com/buyers/mansion/tod_13/",
                all_results=[],
            )
        )


def test_heim_tochi_skips_pre_announcement_without_price_or_area():
    html = """
    <html><body>
      <div class="title_header"><h2>スマートハイムプレイスさいたま市北区土呂町</h2></div>
      <p>■予告広告／建築条件付土地分譲 本広告を行い販売を開始するまでは契約や予約の申込みおよび順位の確保等には応じられません。</p>
    </body></html>
    """
    soup = BeautifulSoup(html, "html.parser")
    parser = HeimTochiParser()
    item = HeimTochi()

    with pytest.raises(SkipPropertyException, match="予告広告"):
        parser._parsePropertyDetailPage(item, soup)


def test_reguide_investment_skips_property_missing_yield_and_rent():
    html = """
    <html><body>
      <h1>高知県安芸市下山 1棟ホテル</h1>
      <table>
        <tr><th>物件名</th><td>高知県安芸市下山 1棟ホテル</td></tr>
        <tr><th>価格(税込)</th><td>2,500万円</td></tr>
        <tr><th>物件種別</th><td>ホテル</td></tr>
        <tr><th>所在地</th><td>高知県安芸市下山</td></tr>
      </table>
    </body></html>
    """
    soup = BeautifulSoup(html, "html.parser")
    parser = ReguideInvestmentParser()
    item = ReguideInvestment()

    with pytest.raises(SkipPropertyException, match="missing both yield and rent"):
        parser._parsePropertyDetailPage(item, soup)


def test_rearie_repros_headers_include_json_accept():
    assert "application/json" in RearieMansionParser.REPROS_HEADERS.get("Accept", "")
