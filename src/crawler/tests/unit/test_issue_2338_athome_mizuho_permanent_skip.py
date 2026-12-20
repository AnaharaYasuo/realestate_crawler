import pytest
from bs4 import BeautifulSoup

from package.parser.athomeParser import (
    AthomeInvestmentApartmentParser,
    AthomeKodateParser,
    AthomeMansionParser,
    AthomeTochiParser,
)
from package.parser.baseParser import SkipPropertyException
from package.parser.mizuhoParser import MizuhoInvestmentParser, MizuhoKodateParser


def test_athome_invest_mixed_residential_raises_permanent_skip():
    """Athome投資パーサーの居住用混在拒否はpermanent=Trueでサーキットブレーカー誤発動を防ぐこと"""
    parser = AthomeInvestmentApartmentParser()
    for shumoku in ("中古マンション", "中古一戸建て", "売地・土地"):
        with pytest.raises(SkipPropertyException) as exc_info:
            parser._athome_reject_residential_shumoku(shumoku)
        assert exc_info.value.permanent is True


def test_athome_mansion_invalid_area_and_low_price_raise_permanent_skip():
    """AthomeMansionParserの面積欠損・異常低価格・所在階欠損はpermanent=Trueであること"""
    parser = AthomeMansionParser()
    item = parser.createEntity()
    item.pageUrl = "https://www.athome.co.jp/mansion/1106546914/"
    soup = BeautifulSoup(
        "<html><head><title>テストマンション</title></head><body>"
        "<table>"
        "<tr><th>価格</th><td>50万円</td></tr>"
        "<tr><th>専有面積</th><td>25.5㎡</td></tr>"
        "<tr><th>階建/階</th><td>5階建 / 2階</td></tr>"
        "</table></body></html>",
        "html.parser",
    )
    with pytest.raises(SkipPropertyException, match="anomalous low price") as exc_low:
        parser._parsePropertyDetailPage(item, soup)
    assert exc_low.value.permanent is True

    item_no_area = parser.createEntity()
    item_no_area.pageUrl = "https://www.athome.co.jp/buy_other/6991376213/"
    soup_no_area = BeautifulSoup(
        "<html><head><title>テストマンション</title></head><body>"
        "<table>"
        "<tr><th>価格</th><td>3,000万円</td></tr>"
        "<tr><th>階建/階</th><td>5階建 / 2階</td></tr>"
        "</table></body></html>",
        "html.parser",
    )
    with pytest.raises(SkipPropertyException, match="invalid senyuMenseki") as exc_area:
        parser._parsePropertyDetailPage(item_no_area, soup_no_area)
    assert exc_area.value.permanent is True


def test_athome_kodate_and_tochi_missing_area_raise_permanent_skip():
    """AthomeKodateParser(buy_other)およびAthomeTochiParserの面積欠損はpermanent=Trueであること"""
    kodate_parser = AthomeKodateParser()
    kodate_item = kodate_parser.createEntity()
    kodate_item.pageUrl = "https://www.athome.co.jp/buy_other/1171669407/"
    kodate_item._switched_from_property_type = "tochi"
    kodate_item.tatemonoMenseki = None
    kodate_item.tochiMenseki = 100.0
    with pytest.raises(SkipPropertyException) as exc_kodate:
        kodate_parser._validate_switched_buy_other_areas(kodate_item, kodate_item.pageUrl, switched=True)
    assert exc_kodate.value.permanent is True

    tochi_parser = AthomeTochiParser()
    tochi_item = tochi_parser.createEntity()
    tochi_item.pageUrl = "https://www.athome.co.jp/tochi/9999999999/"
    soup_no_land = BeautifulSoup("<html><body><table><tr><th>価格</th><td>2,000万円</td></tr></table></body></html>", "html.parser")
    with pytest.raises(SkipPropertyException, match="missing land area") as exc_tochi:
        tochi_parser._parsePropertyDetailPage(tochi_item, soup_no_land)
    assert exc_tochi.value.permanent is True


def test_mizuho_kodate_and_investment_non_target_skips_raise_permanent_skip():
    """MizuhoKodateParserおよびMizuhoInvestmentParserの非対象スキップはpermanent=Trueであること"""
    kodate_parser = MizuhoKodateParser()
    inv_item = kodate_parser.createEntity()
    inv_item.url = "https://www.mizuho-re.co.jp/investors/property/001301046084/"
    soup = BeautifulSoup("<html><body><h1>テスト</h1></body></html>", "html.parser")
    with pytest.raises(SkipPropertyException, match="rejected investor URL") as exc_inv_url:
        kodate_parser._parsePropertyDetailPage(inv_item, soup)
    assert exc_inv_url.value.permanent is True

    office_item = kodate_parser.createEntity()
    office_item.url = "https://www.mizuho-re.co.jp/buyers/property/001301046084/"
    soup_office = BeautifulSoup(
        "<html><head><title>瓜破６丁目【事務所（一棟）】</title></head>"
        "<body><h1>大阪府大阪市平野区 瓜破６丁目【事務所（一棟）】</h1></body></html>",
        "html.parser",
    )
    with pytest.raises(SkipPropertyException, match="rejected non-kodate") as exc_office:
        kodate_parser._parsePropertyDetailPage(office_item, soup_office)
    assert exc_office.value.permanent is True

    inv_parser = MizuhoInvestmentParser()
    no_yield_item = inv_parser.createEntity()
    no_yield_item.pageUrl = "https://www.mizuho-re.co.jp/investors/property/001301099706/"
    soup_no_yield = BeautifulSoup(
        "<html><head><title>テスト投資物件</title></head><body><h1>テスト投資物件</h1></body></html>",
        "html.parser",
    )
    with pytest.raises(SkipPropertyException, match="missing yield/rent") as exc_yield:
        inv_parser._parsePropertyDetailPage(no_yield_item, soup_no_yield)
    assert exc_yield.value.permanent is True
