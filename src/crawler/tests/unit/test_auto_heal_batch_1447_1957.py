"""Regression tests for Auto-Heal batch issues (#1447, #1458, #1463, #1806, #1955, #1956, #1957)."""

from decimal import Decimal

import pytest
from bs4 import BeautifulSoup

from package.parser.athomeParser import AthomeKodateParser
from package.parser.baseParser import SkipPropertyException
from package.parser.daikyoParser import DaikyoMansionParser
from package.parser.misawaParser import MisawaKodateParser, MisawaMansionParser
from package.parser.mizuhoParser import MizuhoKodateParser, MizuhoMansionParser
from package.parser.nomuraParser import NomuraMansionParser


def test_athome_kodate_buy_other_extracts_shiyou_bubun_menseki():
    """#1463: /buy_other/ switched to kodate extracts 使用部分面積 as tatemonoMenseki."""
    html = """
    <html><head><title>府中市紅葉丘２丁目戸建｜売その他</title></head><body>
    <h1>府中市紅葉丘２丁目戸建</h1>
    <table>
      <tr><th>価格</th><td>950万円</td></tr>
      <tr><th>所在地</th><td>東京都府中市紅葉丘２丁目</td></tr>
      <tr><th>交通</th><td>西武多摩川線 / 多磨駅 徒歩10分</td></tr>
      <tr><th>物件種目</th><td>売その他</td></tr>
      <tr><th>使用部分面積</th><td>37.19m²</td></tr>
      <tr><th>土地面積</th><td>89.98m²（公簿）</td></tr>
      <tr><th>築年月</th><td>1970年1月（築57年）</td></tr>
    </table>
    </body></html>
    """
    parser = AthomeKodateParser()
    item = parser.createEntity()
    item.pageUrl = "https://www.athome.co.jp/buy_other/1171717507/"
    item._switched_from_property_type = "investmentapartment"

    parsed = parser._parsePropertyDetailPage(item, BeautifulSoup(html, "html.parser"))
    assert parsed.tatemonoMenseki == Decimal("37.19")
    assert parsed.tochiMenseki == Decimal("89.98")


def test_athome_kodate_buy_other_skips_missing_land_area():
    """#1463: /buy_other/ switched to kodate skips when source land area is dash/missing."""
    html = """
    <html><head><title>春日部市 本田町 中古戸建｜売その他</title></head><body>
    <h1>春日部市 本田町 中古戸建</h1>
    <table>
      <tr><th>価格</th><td>2,380万円</td></tr>
      <tr><th>所在地</th><td>埼玉県春日部市本田町</td></tr>
      <tr><th>交通</th><td>東武伊勢崎線 / 一ノ割駅 徒歩16分</td></tr>
      <tr><th>物件種目</th><td>売その他</td></tr>
      <tr><th>使用部分面積</th><td>93.16m²</td></tr>
      <tr><th>土地面積</th><td>－</td></tr>
      <tr><th>築年月</th><td>2003年3月</td></tr>
    </table>
    </body></html>
    """
    parser = AthomeKodateParser()
    item = parser.createEntity()
    item.pageUrl = "https://www.athome.co.jp/buy_other/1068591798/"
    item._switched_from_property_type = "investmentapartment"

    with pytest.raises(SkipPropertyException, match="missing"):
        parser._parsePropertyDetailPage(item, BeautifulSoup(html, "html.parser"))


def test_misawa_mansion_extracts_traffic_walk_minutes():
    """#1447: MisawaMansionParser extracts walk minutes from 沿線・駅."""
    html = """
    <html><body>
    <h1>赤羽マンション</h1>
    <table>
      <tr><th>価格</th><td>8,599万円</td></tr>
      <tr><th>所在地</th><td>東京都北区赤羽</td></tr>
      <tr><th>沿線・駅</th><td>東京メトロ南北線 赤羽岩淵駅徒歩4分 JR埼京線 赤羽駅徒歩6分</td></tr>
      <tr><th>専有面積</th><td>57.79m²</td></tr>
      <tr><th>築年月</th><td>2005年3月</td></tr>
    </table>
    </body></html>
    """
    parser = MisawaMansionParser()
    item = parser.createEntity()
    item.pageUrl = "https://realestate.misawa.co.jp/search/sale/detail/9537267/"

    parsed = parser._parsePropertyDetailPage(item, BeautifulSoup(html, "html.parser"))
    assert parsed.railwayWalkMinute1 == 4


def test_source_missing_traffic_and_invalid_built_year_skipped():
    """#1458, #1806, #1955, #1956, #1957: source missing traffic minutes or pre-1900 built year skipped."""
    cases = [
        (
            MisawaKodateParser,
            "https://realestate.misawa.co.jp/search/sale/detail/9536820/",
            "<html><body><table><tr><th>沿線・駅</th><td>東武小泉線 西小泉駅</td></tr></table></body></html>",
        ),
        (
            DaikyoMansionParser,
            "https://www.daikyo-anabuki.co.jp/buy/detail/MHF96260/",
            "<html><body><table><tr><th>交通</th><td>００</td></tr></table></body></html>",
        ),
        (
            MizuhoKodateParser,
            "https://www.mizuho-re.co.jp/buyers/property/001301297036/",
            "<html><body><table><tr><th>交通</th><td>こころ展望公園入口停</td></tr></table></body></html>",
        ),
        (
            MizuhoMansionParser,
            "https://www.mizuho-re.co.jp/buyers/property/002301407033/",
            "<html><body><table><tr><th>交通</th><td>牛田早稲田団地三丁目</td></tr></table></body></html>",
        ),
        (
            NomuraMansionParser,
            "https://www.nomu.com/mansion/id/RE570726/",
            "<html><body><table><tr><th>価格</th><td>5,000万円</td></tr><tr><th>築年月</th><td>1878年3月</td></tr></table></body></html>",
        ),
    ]
    for parser_cls, url, html in cases:
        parser = parser_cls()
        item = parser.createEntity()
        item.pageUrl = url
        with pytest.raises(SkipPropertyException):
            parser._parsePropertyDetailPage(item, BeautifulSoup(html, "html.parser"))
