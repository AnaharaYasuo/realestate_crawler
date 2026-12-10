import pytest
from bs4 import BeautifulSoup

from package.parser.athomeParser import AthomeMansionParser
from package.parser.homesParser import HomesInvestmentApartmentParser
from package.parser.ietanParser import IetanKodateParser, IetanMansionParser
from package.parser.kenbiyaParser import KenbiyaKodateParser, KenbiyaTochiParser
from package.parser.baseParser import SkipPropertyException
from package.utils.property_type_detector import PropertyTypeDetector


def test_kenbiya_pp5_land_detected_as_tochi_even_with_kodate_in_title():
    """Issue #1797: kenbiya /pp5/ land URL with '隣接戸建2棟' in title must be detected as tochi."""
    url = "https://www.kenbiya.com/pp5/s/tokyo/shinjuku-ku/re_4881237dbz/"
    title = "東京都新宿区の土地 1億800万円｜東新宿駅徒歩8分×隣接戸建2棟×再建築可能｜不動産投資の健美家"
    specs = {"価格": "1億800万円", "土地面積": "120.5㎡", "地目": "宅地"}
    detected = PropertyTypeDetector.detect(url=url, title=title, specs=specs, default="kodate")
    assert detected == "tochi"

    soup = BeautifulSoup(
        f"<html><head><title>{title}</title></head><body><table><tr><th>土地面積</th><td>120.5㎡</td></tr></table></body></html>",
        "lxml",
    )
    parser = KenbiyaKodateParser()
    item = parser.createEntity()
    item.pageUrl = url
    switched_parser, _ = parser._maybe_switch_parser(url, title, soup, specs, item)
    assert isinstance(switched_parser, KenbiyaTochiParser)


def test_homes_toushi_investment_land_detected_as_tochi_over_yield_guard():
    """Issue #2039: toushi.homes.co.jp investment land must be detected as tochi even with '利回り' spec."""
    url = "https://toushi.homes.co.jp/bukkendetail/index/4872622/"
    title = "【ホームズ】三重県度会郡玉城町の投資用土地・事業用土地 (利回り: 未定 価格: 1万円) 三重県度会郡玉城町勝田字中出 土地"
    specs = {"価格": "1万円", "利回り": "未定", "表面利回り": "未定", "土地面積": "1222.00㎡"}
    detected = PropertyTypeDetector.detect(url=url, title=title, specs=specs, default="apartment")
    assert detected == "tochi"

    soup = BeautifulSoup(f"<html><head><title>{title}</title></head><body></body></html>", "lxml")
    parser = HomesInvestmentApartmentParser()
    item = parser.createEntity()
    item.pageUrl = url
    switched_parser, _ = parser._maybe_switch_parser(url, title, soup, specs, item)
    assert switched_parser.property_type == "tochi"


def test_athome_transport1_fallbacks_to_embedded_access_info_toho_jikan():
    """Issue #1800: AthomeMansionParser supplements walk time from embedded accessInfo.tohoJikan."""
    html = """
    <html><head><title>東大宮ハウス４号棟</title></head><body>
    <table><tr><th>交通</th><td>ＪＲ宇都宮線東大宮駅</td></tr></table>
    <script>window.__DATA__ = {"accessInfo":[{"tohoJikan":"9分"}]};</script>
    </body></html>
    """
    soup = BeautifulSoup(html, "lxml")
    parser = AthomeMansionParser()
    transport = parser._parseTransport1(soup)
    assert transport == "ＪＲ宇都宮線東大宮駅 徒歩9分"


def test_ietan_kodate_url_switches_away_from_mansion_parser():
    """Issue #1465: IetanMansionParser switches /kodate/detail/ URL to IetanKodateParser."""
    url = "https://www.ietan.jp/kodate/detail/AAA16936"
    title = "【ietan】東京都練馬区北町２丁目のオーナーチェンジ「店舗・事務所」｜住宅付店舗"
    specs = {"所在地": "東京都練馬区北町2丁目", "土地面積": "50.0㎡", "建物面積": "80.0㎡"}
    soup = BeautifulSoup(f"<html><head><title>{title}</title></head><body></body></html>", "lxml")
    parser = IetanMansionParser()
    item = parser.createEntity()
    item.pageUrl = url
    switched_parser, _ = parser._maybe_switch_parser(url, title, soup, specs, item)
    assert isinstance(switched_parser, IetanKodateParser)


def test_homes_investment_apartment_skips_vacant_land_without_building_area():
    """Issue #2039: HomesInvestmentApartmentParser skips land-only listing ending with '土地' or status '更地'."""
    html = """
    <html>
      <head><title>三重県度会郡玉城町勝田字中出 土地｜LIFULL HOME'S</title></head>
      <body>
        <h1>三重県度会郡玉城町勝田字中出 土地</h1>
        <table>
          <tr><th>価格</th><td>1 万円</td></tr>
          <tr><th>所在地</th><td>三重県度会郡玉城町勝田字中出</td></tr>
          <tr><th>交通</th><td>JR参宮線 田丸駅 徒歩18分</td></tr>
          <tr><th>現況</th><td>更地</td></tr>
          <tr><th>建物構造</th><td>-</td></tr>
          <tr><th>土地面積</th><td>1222㎡ 【369.65坪】</td></tr>
        </table>
      </body>
    </html>
    """
    soup = BeautifulSoup(html, "lxml")
    parser = HomesInvestmentApartmentParser()
    item = parser.createEntity()
    item.pageUrl = "https://toushi.homes.co.jp/bukkendetail/index/4872622/"
    with pytest.raises(SkipPropertyException):
        parser._parsePropertyDetailPage(item, soup)
