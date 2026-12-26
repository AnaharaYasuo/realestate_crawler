from decimal import Decimal
import pytest
from bs4 import BeautifulSoup

from package.parser.athomeParser import AthomeInvestmentApartmentParser
from package.parser.baseParser import SkipPropertyException


@pytest.fixture
def parser():
    return AthomeInvestmentApartmentParser()


def test_athome_parse_yield_str_from_specs(parser):
    specs = {"表面利回り": "6.5%"}
    assert parser._athome_parse_yield_str(specs, "") == "6.5%"

    specs = {"予定利回り": "7.2％"}
    assert parser._athome_parse_yield_str(specs, "") == "7.2％"

    specs = {"現行利回り": "8.0%"}
    assert parser._athome_parse_yield_str(specs, "") == "8.0%"


def test_athome_parse_yield_str_from_biko_brackets(parser):
    specs = {}
    biko = "【年間予定賃料収入】 422.4万円 【利回り】 7.68％ 世田谷区鎌田アパート"
    assert parser._athome_parse_yield_str(specs, biko) == "7.68%"

    biko = "［想定利回り］ 8.5% 満室稼働中"
    assert parser._athome_parse_yield_str(specs, biko) == "8.5%"

    biko = "現況：賃貸中、表面利回り：9.12%"
    assert parser._athome_parse_yield_str(specs, biko) == "9.12%"


def test_athome_parse_rent_str_from_specs(parser):
    specs = {"年間予定賃料収入": "422.4万円"}
    assert parser._athome_parse_rent_str(specs, "") == "422.4万円"

    specs = {"満室想定年収": "500万円"}
    assert parser._athome_parse_rent_str(specs, "") == "500万円"


def test_athome_parse_rent_str_from_biko_brackets(parser):
    specs = {}
    biko = "【年間予定賃料収入】 422.4万円 【利回り】 7.68％ 世田谷区鎌田アパート"
    assert parser._athome_parse_rent_str(specs, biko) == "422.4万円"

    biko = "満室想定年収4,224,000円、現在満室稼働中。"
    assert parser._athome_parse_rent_str(specs, biko) == "4,224,000円"

    biko = "【年間想定収入】360万円"
    assert parser._athome_parse_rent_str(specs, biko) == "360万円"


def test_parse_property_detail_page_with_bracketed_biko(parser):
    html = """
    <html><body>
    <table>
      <tr><th>価格</th><td>5,500万円</td></tr>
      <tr><th>所在地</th><td>東京都世田谷区鎌田1丁目</td></tr>
      <tr><th>交通</th><td>東急田園都市線 二子玉川駅 徒歩15分</td></tr>
      <tr><th>土地面積</th><td>100.76m²</td></tr>
      <tr><th>建物面積</th><td>144.55m²</td></tr>
      <tr><th>築年月</th><td>1966年4月</td></tr>
      <tr><th>建物構造</th><td>木造</td></tr>
      <tr><th>物件種目</th><td>一棟売アパート</td></tr>
      <tr><th>備考</th><td>【年間予定賃料収入】 422.4万円 【利回り】 7.68％ 二子玉川エリア</td></tr>
    </table>
    </body></html>
    """
    soup = BeautifulSoup(html, "html.parser")
    item = parser.createEntity()
    item.pageUrl = "https://www.athome.co.jp/buy_other/1162928926/"

    result = parser._parsePropertyDetailPage(item, soup)
    assert result.grossYield == Decimal("7.68")
    assert result.annualRent == 4224000
    assert result.monthlyRent == 352000


def test_parse_property_detail_page_missing_yield_and_rent_skips(parser):
    html = """
    <html><body>
    <table>
      <tr><th>価格</th><td>7,280万円</td></tr>
      <tr><th>所在地</th><td>東京都練馬区</td></tr>
      <tr><th>交通</th><td>西武池袋線 練馬駅 徒歩10分</td></tr>
      <tr><th>土地面積</th><td>82.47m²</td></tr>
      <tr><th>建物面積</th><td>120.00m²</td></tr>
      <tr><th>築年月</th><td>2000年1月</td></tr>
      <tr><th>建物構造</th><td>木造</td></tr>
      <tr><th>物件種目</th><td>一棟売アパート</td></tr>
      <tr><th>備考</th><td>準防火地域:有</td></tr>
    </table>
    </body></html>
    """
    soup = BeautifulSoup(html, "html.parser")
    item = parser.createEntity()
    item.pageUrl = "https://www.athome.co.jp/buy_other/1187803411/"

    with pytest.raises(SkipPropertyException) as exc_info:
        parser._parsePropertyDetailPage(item, soup)
    assert "missing both yield and rent" in str(exc_info.value)
