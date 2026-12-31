from datetime import datetime
from types import SimpleNamespace

import pytest
from bs4 import BeautifulSoup

from package.parser.baseParser import SkipPropertyException
from package.parser.mecParser import MecMansionParser
from package.parser.ohkurayaParser import OhkurayaMansionParser
from package.utils.data_validator import PropertyDataValidator


def test_mec_mansion_rejects_biz_url():
    """#2745: MecMansionParser rejects /biz/ commercial property URLs permanently."""
    parser = MecMansionParser()
    with pytest.raises(SkipPropertyException) as exc_info:
        parser._reject_non_property_url("https://www.mec-h.com/biz/U11X20585")
    assert exc_info.value.permanent is True


def test_ohkuraya_mansion_skips_land_listing():
    """#2733: OhkurayaMansionParser skips land (分譲地) pages mixed into mansion list."""
    html = """
    <html><body>
      <h1>杉並区高円寺南２丁目　分譲地（09202610003）</h1>
      <dl>
        <dt>価格</dt><dd>7,380 万円</dd>
        <dt>土地面積</dt><dd>49.59㎡（公簿）</dd>
        <dt>所在地</dt><dd>東京都杉並区高円寺南2丁目</dd>
      </dl>
    </body></html>
    """
    parser = OhkurayaMansionParser()
    item = SimpleNamespace(pageUrl="https://www.ohkuraya.co.jp/property/detail/id/09202610003")
    with pytest.raises(SkipPropertyException) as exc_info:
        parser._parsePropertyDetailPage(item, BeautifulSoup(html, "html.parser"))
    assert exc_info.value.permanent is True


def test_ohkuraya_mansion_blank_madori_returns_dash():
    """#2733: OhkurayaMansionParser returns '-' when 間取り field exists but is blank on source page."""
    html = """
    <html><body>
      <dl><dt>間取り</dt><dd></dd></dl>
    </body></html>
    """
    parser = OhkurayaMansionParser()
    assert parser._parseMadori(BeautifulSoup(html, "html.parser")) == "-"


def test_validator_allows_low_price_valid_properties():
    """#2734, #2735, #2736, #2746, #2750: Valid low-price properties pass validation."""
    # #2734: 30万円 築古マンション
    mansion_30 = SimpleNamespace(
        propertyName="新潟中古マンション",
        address="新潟県新潟市中央区",
        traffic="JR新潟駅 徒歩10分",
        price=300000,
        priceStr="30万円",
        senyuMenseki=25.0,
        madori="1K",
        chikunengetsu=datetime(1985, 1, 1),
        kaisu="3階/8階建",
    )
    ok, reasons = PropertyDataValidator.validate_property(mansion_30, "mansion")
    assert ok, reasons

    # #2750: 40万円 中古戸建
    kodate_40 = SimpleNamespace(
        propertyName="青森市中古戸建",
        address="青森県青森市",
        traffic="JR青森駅 徒歩15分",
        price=400000,
        priceStr="40万円",
        tatemonoMenseki=80.0,
        tochiMenseki=120.0,
        madori="4DK",
        chikunengetsu=datetime(1980, 5, 1),
    )
    ok, reasons = PropertyDataValidator.validate_property(kodate_40, "kodate")
    assert ok, reasons

    # #2746: 10万円 土地 (平米単価704円)
    tochi_10 = SimpleNamespace(
        propertyName="甲賀市売地",
        address="滋賀県甲賀市",
        traffic="草津線 徒歩20分",
        price=100000,
        priceStr="10万円",
        tochiMenseki=142.0,
    )
    ok, reasons = PropertyDataValidator.validate_property(tochi_10, "tochi")
    assert ok, reasons


def test_validator_allows_homes_1yen_and_1man_and_meiji_invest():
    """#2669, #2670, #2759: Investment portal 1-man kodate, 1-yen tochi, and 1896 Kyoto machiya."""
    # #2669: 1万円 戸建 (平米単価 6円/㎡)
    kodate_1man = SimpleNamespace(
        propertyName="にかほ市平沢 中古戸建",
        address="秋田県にかほ市平沢",
        traffic="羽越本線 仁賀保駅 徒歩15分",
        price=10000,
        priceStr="1万円",
        tatemonoMenseki=120.0,
        tochiMenseki=1600.0,
        madori="5DK",
        chikunengetsu=datetime(1975, 1, 1),
        pageUrl="https://toushi.homes.co.jp/bukkendetail/index/4880355/",
    )
    ok, reasons = PropertyDataValidator.validate_property(kodate_1man, "kodate")
    assert ok, reasons

    # #2670: 1円 (0.0001万円) 土地
    tochi_1yen = SimpleNamespace(
        propertyName="前芝町字東売地",
        address="愛知県豊橋市前芝町",
        traffic="名鉄名古屋本線 徒歩30分",
        price=1,
        priceStr="0.0001万円",
        tochiMenseki=200.0,
        pageUrl="https://toushi.homes.co.jp/bukkendetail/index/4926931/",
    )
    ok, reasons = PropertyDataValidator.validate_property(tochi_1yen, "tochi")
    assert ok, reasons

    # #2759: 1896年築 京町家 (investmentapartment)
    machiya = SimpleNamespace(
        propertyName="京都府京都市下京区 中古戸建",
        address="京都府京都市下京区",
        traffic="阪急京都線 烏丸駅 徒歩10分",
        price=79800000,
        priceStr="7,980万円",
        tatemonoMenseki=100.0,
        tochiMenseki=80.0,
        chikunengetsu=datetime(1896, 1, 1),
        pageUrl="https://toushi.homes.co.jp/bukkendetail/index/4842391/",
    )
    ok, reasons = PropertyDataValidator.validate_property(machiya, "investmentapartment")
    assert ok, reasons


def test_validator_allows_explicit_zero_tatemono_menseki_on_kodate():
    """#2735: Kodate with explicit '0.00㎡' source string and positive land area is accepted."""
    kodate = SimpleNamespace(
        propertyName="京都市伏見区深草馬谷町",
        address="京都府京都市伏見区深草馬谷町",
        traffic="京阪本線 藤森駅 徒歩10分",
        price=13800000,
        priceStr="1,380万円",
        tatemonoMenseki=0.0,
        tatemonoMensekiStr="0.00㎡( 0.00坪)-",
        tochiMenseki=69.54,
        madori="3DK",
        chikunengetsu=datetime(2026, 1, 1),
    )
    ok, reasons = PropertyDataValidator.validate_property(kodate, "kodate")
    assert ok, reasons
