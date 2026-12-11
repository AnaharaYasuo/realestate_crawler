# -*- coding: utf-8 -*-
"""Regression tests for auto-heal batch (#1460, #1465, #1800, #2039)."""
from bs4 import BeautifulSoup
import pytest

from package.models.smtrc import SmtrcInvestment
from package.parser.athomeParser import AthomeMansionParser
from package.parser.baseParser import SkipPropertyException
from package.parser.ietanParser import IetanMansionParser
from package.parser.misawaParser import MisawaMansionParser
from package.utils.data_validator import PropertyDataValidator


def test_smtrc_investment_has_kaisu_attribute_1460():
    """#1460: SmtrcInvestment must expose the kaisu attribute."""
    item = SmtrcInvestment()
    assert hasattr(item, "kaisu")


def test_ietan_mansion_skips_land_detail_url_1465():
    """#1465: IetanMansionParser must skip /land/detail/ URLs."""
    parser = IetanMansionParser()
    item = parser.createEntity()
    item.pageUrl = "https://www.ietan.jp/land/detail/FD9C8007"
    soup = BeautifulSoup("<html><body><h1>テスト土地</h1></body></html>", "html.parser")
    with pytest.raises(SkipPropertyException):
        parser._parsePropertyDetailPage(item, soup)


def test_athome_mansion_skips_area_at_or_below_10sqm_1800():
    """#1800: AthomeMansionParser must skip senyuMenseki <= 10.0 sqm (e.g. 9.5 sqm)."""
    parser = AthomeMansionParser()
    html = (
        "<html><head><title>中古マンション テスト 9.5㎡</title></head><body>"
        "<h1>テストマンション 3階</h1>"
        "<table>"
        "<tr><th>物件種目</th><td>中古マンション</td></tr>"
        "<tr><th>価格</th><td>580万円</td></tr>"
        "<tr><th>所在地</th><td>東京都渋谷区テスト1-1-1</td></tr>"
        "<tr><th>交通</th><td>JR山手線 渋谷駅 徒歩5分</td></tr>"
        "<tr><th>間取り</th><td>1R</td></tr>"
        "<tr><th>専有面積</th><td>9.50㎡</td></tr>"
        "<tr><th>階建/階</th><td>5階建 / 3階</td></tr>"
        "<tr><th>築年月</th><td>1995年3月</td></tr>"
        "</table></body></html>"
    )
    soup = BeautifulSoup(html, "html.parser")
    item = parser.createEntity()
    item.pageUrl = "https://www.athome.co.jp/mansion/1150950514"
    with pytest.raises(SkipPropertyException, match="invalid senyuMenseki"):
        parser._parsePropertyDetailPage(item, soup)


def test_misawa_mansion_extracts_walk_minutes_2039():
    """#2039: MisawaMansionParser extracts walk minutes without missing-traffic validation error."""
    parser = MisawaMansionParser()
    html = (
        "<html><body><h1>【中古マンション】テスト赤羽</h1>"
        "<table>"
        "<tr><th>価格</th><td>8,199万円</td></tr>"
        "<tr><th>所在地</th><td>東京都北区赤羽1-1-1</td></tr>"
        "<tr><th>交通</th><td>JR京浜東北線 赤羽駅 徒歩4分</td></tr>"
        "<tr><th>専有面積</th><td>65.20㎡</td></tr>"
        "<tr><th>間取り</th><td>2LDK</td></tr>"
        "<tr><th>所在階</th><td>5階 / 10階建</td></tr>"
        "<tr><th>築年月</th><td>2020年3月</td></tr>"
        "</table></body></html>"
    )
    soup = BeautifulSoup(html, "html.parser")
    item = parser.createEntity()
    item.pageUrl = "https://realestate.misawa.co.jp/search/sale/detail/9537267/"
    parser._parsePropertyDetailPage(item, soup)
    assert getattr(item, "railwayWalkMinute1", None) == 4
    _, reasons = PropertyDataValidator.validate_property(item, "mansion")
    assert not any("交通" in r for r in reasons)
