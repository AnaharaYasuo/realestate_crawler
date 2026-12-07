from types import SimpleNamespace
from decimal import Decimal
import pytest
from bs4 import BeautifulSoup

from package.parser.baseParser import SkipPropertyException
from package.parser.smtrcParser import SmtrcMansionParser
from package.parser.ietanParser import IetanMansionParser
from package.parser.rearieParser import RearieMansionParser
from package.parser.homesParser import HomesInvestmentApartmentParser
from package.parser.keiseiParser import KeiseiMansionParser
from package.parser.odakyuParser import OdakyuKodateParser
from package.utils.data_validator import PropertyDataValidator
from package.ml.train import _is_non_detail_listing_url


def test_smtrc_mansion_extracts_no_digit_madori_sk():
    html = "<html><body><div>中古マンション マイキャッスル府中宮町 価格 4,480 万円 間取り SK 専有面積 52.61m²</div></body></html>"
    soup = BeautifulSoup(html, "html.parser")
    item = SimpleNamespace(propertyName="マイキャッスル府中宮町")
    madori = SmtrcMansionParser._extract_smtrc_madori(item, {}, soup)
    assert madori == "SK"


def test_ietan_mansion_skips_kodate_and_land_urls():
    parser = IetanMansionParser()
    soup = BeautifulSoup("<html><body><h1>テスト</h1></body></html>", "html.parser")
    item = SimpleNamespace(pageUrl="https://www.ietan.jp/kodate/detail/AAA16936")
    with pytest.raises(SkipPropertyException):
        parser._parsePropertyDetailPage(item, soup)


def test_rearie_mansion_skips_default_empty_page():
    parser = RearieMansionParser()
    soup = BeautifulSoup(
        "<html><head><title>- パナソニック ホームズ株式会社 - Panasonic</title></head><body></body></html>",
        "html.parser",
    )
    item = parser.createEntity()
    item.pageUrl = "https://homes.panasonic.com/rearie/buy/property/mansion/detail.html?id=33991"
    with pytest.raises(SkipPropertyException):
        parser._parsePropertyDetailPage(item, soup)


def test_homes_investment_skips_land_only_listing():
    parser = HomesInvestmentApartmentParser()
    html = (
        "<html><head><title>【ホームズ】三重県度会郡玉城町の投資用土地・事業用土地 (価格: 1万円)</title></head>"
        "<body><table><tr><th>土地面積</th><td class='prg-landAreaTableItem'>1222㎡</td></tr></table></body></html>"
    )
    soup = BeautifulSoup(html, "html.parser")
    item = parser.createEntity()
    item.pageUrl = "https://toushi.homes.co.jp/bukkendetail/index/4872622/"
    with pytest.raises(SkipPropertyException):
        parser._parsePropertyDetailPage(item, soup)


def test_keisei_mansion_extracts_total_floor_from_structure_when_floor_blank():
    parser = KeiseiMansionParser()
    item = SimpleNamespace(kaisuStr="", floorType_kai=None, floorType_chijo=None, floorType_chika=None)
    parser._parse_floors(item, {"所在階": "", "建物構造": "ＲＣ造 地上7階建て"})
    assert item.floorType_chijo == 7

    # 元サイトで所在階が空欄でも floorType_chijo が取得できていれば所在階欠損エラーを免除
    item.pageUrl = "https://www.keisei-land.co.jp/contents/code/detail/330010905/"
    reasons = []
    PropertyDataValidator._check_mansion_specs(item, reasons)
    assert "必須項目欠損 (所在階が未抽出)" not in reasons


def test_odakyu_kodate_fallback_walk_minutes_from_station_distance():
    parser = OdakyuKodateParser()
    html = (
        "<html><body><h1>茅ヶ崎市堤 中古戸建</h1>"
        "<table><tr><th>価格</th><td>4,199万円</td></tr>"
        "<tr><th>所在地</th><td>茅ヶ崎市堤</td></tr>"
        "<tr><th>交通</th><td>小田急江ノ島線「善行」駅</td></tr>"
        "<tr><th>建物面積</th><td>87.36m²</td></tr>"
        "<tr><th>土地面積</th><td>123.09m²</td></tr></table>"
        "<div>小田急電鉄「善行」駅約4400m撮影日(2026-06-01)</div></body></html>"
    )
    soup = BeautifulSoup(html, "html.parser")
    item = parser.createEntity()
    item.pageUrl = "https://www.odakyu-chukai.com/house/detail/W01415-005478/"
    parser._parsePropertyDetailPage(item, soup)
    assert getattr(item, "railwayWalkMinute1", None) == 55


def test_data_validator_allows_large_lot_kodate_and_low_price_tochi_unit_price():
    # #1463 athome:kodate 広大地付き戸建 (495万円, 建物84.95㎡, 土地64446.19㎡ -> 77円/㎡)
    kodate_item = SimpleNamespace(
        price=4950000,
        tatemonoMenseki=Decimal("84.95"),
        tochiMenseki=Decimal("64446.19"),
        pageUrl="https://www.athome.co.jp/kodate/6984021776?RECOMMFLG=1",
    )
    reasons_k = []
    PropertyDataValidator._validate_unit_price(kodate_item, "kodate", 4950000.0, 64446.19, reasons_k)
    assert reasons_k == []

    # #1798 kenbiya:tochi 超低価格山林 (1万円, 土地5588㎡ -> 2円/㎡)
    tochi_item = SimpleNamespace(
        price=10000,
        tochiMenseki=Decimal("5588.0"),
        chimoku="山林",
        pageUrl="https://www.kenbiya.com/pp5/s/saitama/chichibu-shi/re_48164296nd/",
    )
    reasons_t = []
    PropertyDataValidator._validate_unit_price(tochi_item, "tochi", 10000.0, 5588.0, reasons_t)
    assert reasons_t == []


def test_ml_train_excludes_kenbiya_list_urls():
    assert _is_non_detail_listing_url("https://www.kenbiya.com/pp8/s/kanagawa/yokohama-shi/12/") is True
    assert _is_non_detail_listing_url("https://www.kenbiya.com/pp8/s/kanagawa/yokohama-shi/12/re_4751257omj/") is False
