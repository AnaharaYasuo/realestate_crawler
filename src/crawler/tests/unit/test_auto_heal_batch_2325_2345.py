from decimal import Decimal
import pytest
from bs4 import BeautifulSoup

from package.parser.baseParser import SkipPropertyException
from package.parser.nomuraParser import NomuraInvestmentApartmentParser
from package.parser.odakyuParser import OdakyuMansionParser


def test_odakyu_parse_property_name_skips_empty_logo_h1():
    html = """
    <html>
      <head><title>玉川学園7丁目</title></head>
      <body>
        <h1><img src="/logo.png" alt="" /></h1>
        <h1 class="dF aisC">玉川学園7丁目</h1>
      </body>
    </html>
    """
    soup = BeautifulSoup(html, "html.parser")
    parser = OdakyuMansionParser()
    assert parser._parsePropertyName(soup) == "玉川学園7丁目"


def test_odakyu_mansion_skips_ls1_commercial_listing():
    html = """
    <html>
      <head><title>【LS1】東京都町田市玉川学園７丁目 売店舗 4,800万円｜不動産投資・収益物件の情報サイト</title></head>
      <body>
        <h1></h1>
        <h1 class="dF aisC">玉川学園7丁目</h1>
      </body>
    </html>
    """
    soup = BeautifulSoup(html, "html.parser")
    parser = OdakyuMansionParser()
    item = parser.createEntity()
    item.pageUrl = "https://ls1.odakyu-chukai.com/properties/56"
    with pytest.raises(SkipPropertyException):
        parser._parsePropertyDetailPage(item, soup)


def test_nomura_investment_derives_annual_rent_from_yield_when_missing():
    html = """
    <html>
      <head><title>世田谷区深沢4丁目 一戸建て</title></head>
      <body>
        <h1>世田谷区深沢4丁目 一戸建て</h1>
        <table class="c_table_spec">
          <tr><th>価格</th><td>1億1,000万円</td></tr>
          <tr><th>所在地</th><td>東京都世田谷区深沢4丁目</td></tr>
          <tr><th>想定利回り</th><td>3.05%</td></tr>
          <tr><th>現行利回り</th><td>―</td></tr>
          <tr><th>現況</th><td>賃貸中</td></tr>
        </table>
      </body>
    </html>
    """
    soup = BeautifulSoup(html, "html.parser")
    parser = NomuraInvestmentApartmentParser()
    item = parser.createEntity()
    result = parser._parsePropertyDetailPage(item, soup)
    assert result.grossYield == Decimal("3.05")
    assert result.annualRent == 3355000
    assert result.monthlyRent == 3355000 // 12


def test_nomura_investment_uses_current_yield_and_derives_rent():
    html = """
    <html>
      <head><title>世田谷区宮坂2丁目 一戸建て</title></head>
      <body>
        <h1>世田谷区宮坂2丁目 一戸建て</h1>
        <table class="c_table_spec">
          <tr><th>価格</th><td>5,700万円</td></tr>
          <tr><th>所在地</th><td>東京都世田谷区宮坂2丁目</td></tr>
          <tr><th>想定利回り</th><td>―</td></tr>
          <tr><th>現行利回り</th><td>4%</td></tr>
          <tr><th>現況</th><td>賃貸中</td></tr>
        </table>
      </body>
    </html>
    """
    soup = BeautifulSoup(html, "html.parser")
    parser = NomuraInvestmentApartmentParser()
    item = parser.createEntity()
    result = parser._parsePropertyDetailPage(item, soup)
    assert result.grossYield == Decimal(4)
    assert result.annualRent == 2280000
    assert result.monthlyRent == 2280000 // 12
