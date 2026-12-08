"""
Auto-Heal Batch Regression Tests (#1451, #1800, #2043)
"""
from types import SimpleNamespace
from bs4 import BeautifulSoup

from package.parser.athomeParser import AthomeMansionParser
from package.utils.data_validator import PropertyDataValidator


def test_mitsui_compact_mansion_area_allowed_1451():
    """#1451: 実在する狭小区分マンション (7.99㎡ / 650万円) は面積異常としないこと"""
    item = SimpleNamespace(
        propertyName="東京ベイビュウ",
        address="東京都港区海岸２丁目",
        traffic="ゆりかもめ 日の出駅 徒歩5分",
        railway1="ゆりかもめ",
        station1="日の出",
        railwayWalkMinute1=5,
        price=6500000,
        senyuMenseki=7.99,
        senyuMensekiStr="7.99㎡(約2.41坪)",
        madori="ワンルーム",
        chikunengetsuStr="1985年3月",
        kaisu="4階",
    )
    is_valid, reasons = PropertyDataValidator.validate_property(item, "mansion")
    assert is_valid, f"Unexpected reasons: {reasons}"


def test_athome_traffic_approx_and_multi_cell_extraction_1800():
    """#1800: アットホームの複数交通セル・徒歩約/バス括弧表記から所要時間を抽出できること"""
    html = """
    <html><body>
      <table>
        <tr><th>交通</th><td>ＪＲ東北本線 東大宮駅</td></tr>
        <tr><th>交通詳細</th><td>ＪＲ東北本線 東大宮駅 バス(12分) 停歩約4分</td></tr>
      </table>
    </body></html>
    """
    soup = BeautifulSoup(html, "html.parser")
    parser = AthomeMansionParser()
    traffic_text = parser._parseTraffic(soup)
    assert "バス(12分)" in traffic_text

    item = SimpleNamespace(
        railway1=None,
        station1=None,
        railwayWalkMinute1=None,
        railwayWalkMinute1Str=None,
        busWalkMinute1=None,
        busWalkMinute1Str=None,
        busUse1=None,
        busStation1=None,
        railway2=None,
        station2=None,
        railwayWalkMinute2=None,
        railwayWalkMinute2Str=None,
        busWalkMinute2=None,
        busWalkMinute2Str=None,
        busUse2=None,
        busStation2=None,
    )
    parser._apply_athome_access_minutes(item, traffic_text)
    assert item.railwayWalkMinute1 == 4 or item.railwayWalkMinute2 == 4
    assert item.busWalkMinute2 == 12 or item.busWalkMinute1 == 12

    # Validator も transport1 / 第2路線所要時間を認識すること
    val_item = SimpleNamespace(
        propertyName="東大宮ハウス４号棟 5階 ２ＬＤＫ",
        address="埼玉県さいたま市見沼区",
        transport1="ＪＲ東北本線 東大宮駅 バス12分",
        price=6000000,
        senyuMenseki=55.0,
        madori="2LDK",
        chikunengetsuStr="1979年5月",
        kaisu="5階",
    )
    is_valid, reasons = PropertyDataValidator.validate_property(val_item, "mansion")
    assert is_valid, f"Unexpected reasons: {reasons}"


def test_homes_investment_ultra_wide_low_price_unit_price_allowed_2043():
    """#2043: toushi.homes.co.jp の1万円・17,084㎡ (0.585円/㎡) 物件で単価異常誤検知しないこと"""
    item = SimpleNamespace(
        pageUrl="https://toushi.homes.co.jp/bukkendetail/index/4886975/",
        propertyName="【鹿児島県霧島市隼人町嘉例川】AK-2611-1391",
        price=10000,
        tochiMenseki=17084.32,
        tatemonoMenseki=70.0,
        address="鹿児島県霧島市隼人町嘉例川",
    )
    reasons = []
    PropertyDataValidator._validate_unit_price(item, "investmentapartment", 10000.0, 17084.32, reasons)
    assert reasons == []
