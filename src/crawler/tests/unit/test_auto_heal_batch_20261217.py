import asyncio
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from bs4 import BeautifulSoup

from package.parser.baseParser import (
    IncompatiblePropertyTypeException,
    SkipPropertyException,
)
from package.parser.heimParser import HeimKodateParser, HeimTochiParser
from package.parser.misawaParser import MisawaTochiParser
from package.parser.nomuraParser import NomuraParser
from package.parser.rearieParser import RearieKodateParser
from package.parser.reguideParser import ReguideInvestmentParser
from package.parser.sumirinParser import SumirinInvestmentParser
from scripts.debug_tools.auto_heal_parsers import _infer_site_and_type_from_traceback


def test_infer_site_from_traceback_ignores_base_parser():
    frames = (
        '  File "/app/src/crawler/package/parser/baseParser.py", line 100, in _getContent\n'
        '  File "/app/src/crawler/package/parser/smtrcParser.py", line 273, in _getContent\n'
    )
    exc = "package.parser.baseParser.ServerBusyException: smtrc WAF challenge (144 bytes)"
    site, _ = _infer_site_and_type_from_traceback(frames, exc)
    assert site == "smtrc"


def test_infer_site_from_traceback_uses_domain_hint_when_only_base():
    frames = '  File "/app/src/crawler/package/parser/baseParser.py", line 100, in _getContent\n'
    exc = "package.parser.baseParser.ServerBusyException: smtrc WAF challenge for https://smtrc.jp/list/"
    site, _ = _infer_site_and_type_from_traceback(frames, exc)
    assert site == "smtrc"


def test_nomura_normalize_property_list_href_rejects_non_property_urls():
    assert NomuraParser._normalize_property_list_href("https://www.nomu.com/pro/contents/tax/20261015.html") == ""
    assert NomuraParser._normalize_property_list_href("https://www.nomu.com/pro/contents/") == ""
    assert NomuraParser._normalize_property_list_href("https://www.nomura-solutions.co.jp/") == ""
    assert (
        NomuraParser._normalize_property_list_href("/pro/bukken_local_id/12345/?ref=list")
        == "https://www.nomu.com/pro/bukken_local_id/12345/"
    )
    assert (
        NomuraParser._normalize_property_list_href("https://www.nomu.com/mansion/id/E1234567/")
        == "https://www.nomu.com/mansion/id/E1234567/"
    )


def test_sumirin_investment_missing_yield_raises_incompatible_property_type():
    html = """
    <html><body>
      <h1>調布市上石原1丁目</h1>
      <section><h2>物件概要</h2>
        <table>
          <tr><th>価格</th><td>1,490万円</td></tr>
          <tr><th>所在地</th><td>東京都調布市上石原1丁目</td></tr>
        </table>
      </section>
    </body></html>
    """
    soup = BeautifulSoup(html, "html.parser")
    parser = SumirinInvestmentParser()
    item = parser.createEntity()
    with pytest.raises(IncompatiblePropertyTypeException):
        parser._parsePropertyDetailPage(item, soup)


def test_heim_kodate_land_lot_raises_incompatible_property_type():
    html = "<html><body><table><tr><th>種別</th><td>建築条件付土地</td></tr></table></body></html>"
    soup = BeautifulSoup(html, "html.parser")
    parser = HeimKodateParser()
    item = parser.createEntity()
    with pytest.raises(IncompatiblePropertyTypeException):
        parser._parsePropertyDetailPage(item, soup)


def test_heim_tochi_apply_outline_specs_populates_price_and_area():
    outline_html = """
    <html><body>
      <table>
        <tr><th>販売価格</th><td>4,580万円</td></tr>
        <tr><th>土地面積</th><td>125.50㎡</td></tr>
        <tr><th>建ぺい率</th><td>60%</td></tr>
        <tr><th>容積率</th><td>200%</td></tr>
      </table>
    </body></html>
    """
    soup = BeautifulSoup(outline_html, "html.parser")
    parser = HeimTochiParser()
    item = parser.createEntity()
    item.price = 0
    item.tochiMenseki = None
    parser._apply_outline_specs(item, soup)
    assert item.price == 45800000
    assert float(item.tochiMenseki) == pytest.approx(125.5)


def test_misawa_tochi_menseki_alias_and_zero_permanent_skip():
    parser = MisawaTochiParser()
    html_alias = "<html><body><table><tr><th>敷地面積</th><td>132.45㎡</td></tr></table></body></html>"
    soup_alias = BeautifulSoup(html_alias, "html.parser")
    assert parser._parseTochiMensekiStr(soup_alias) == "132.45㎡"

    html_zero = """
    <html><body>
      <h2 class="title">売地テスト</h2>
      <table>
        <tr><th>価格</th><td>2,500万円</td></tr>
        <tr><th>所在地</th><td>神奈川県秦野市渋沢</td></tr>
        <tr><th>土地面積</th><td>0</td></tr>
      </table>
    </body></html>
    """
    soup_zero = BeautifulSoup(html_zero, "html.parser")
    item = parser.createEntity()
    with pytest.raises(SkipPropertyException) as exc_info:
        parser._parsePropertyDetailPage(item, soup_zero)
    assert exc_info.value.permanent is True


def test_reguide_detects_aws_waf_challenge():
    waf_html = b'<html><script>window.awsWafCookieDomainList=[];</script><script src="https://x.token.awswaf.com/challenge.js"></script></html>'
    assert ReguideInvestmentParser._is_aws_waf_challenge(waf_html) is True
    assert ReguideInvestmentParser._is_aws_waf_challenge(b"<html><body>Normal listing</body></html>") is False

    class DummyResp:
        status = 202

        async def read(self):
            return waf_html

    res = asyncio.run(ReguideInvestmentParser._handle_response_data(DummyResp(), "https://www.re-guide.jp/investment/list/", 0, 2))
    assert res is None


def test_rearie_next_page_stops_on_empty_list_and_retries():
    parser = RearieKodateParser()
    assert asyncio.run(parser.parseNextPageJson({"list": [], "page": 1, "maxPage": 5})) == ""
    next_url = asyncio.run(parser.parseNextPageJson({"list": [{"id": 1}], "page": 1, "maxPage": 5}))
    assert "page=2" in next_url

    call_count = {"n": 0}

    async def fake_fetch(session, url, headers=None):
        call_count["n"] += 1
        if call_count["n"] == 1:
            return b""
        return b'{"data":{"list":[{"id":101}],"page":1,"maxPage":1}}'

    with patch("package.parser.rearieParser.async_fetch_html_or_data", side_effect=fake_fetch):
        soup = asyncio.run(parser.getResponseBs(SimpleNamespace(), "https://phfudousan.repros.jp/api/v2/kodateList/?key=k&page=1"))
    assert call_count["n"] == 2
    assert len(soup._json_data["list"]) == 1
