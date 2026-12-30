# -*- coding: utf-8 -*-
"""Unit tests for Century 21 (century21) parsers and 10-point wiring."""
from decimal import Decimal
import pytest
from bs4 import BeautifulSoup

from package.parser.baseParser import ListingEndedException, SkipPropertyException
from package.parser.century21Parser import (
    Century21KodateParser,
    Century21MansionParser,
    Century21TochiParser,
)
from package.utils.url_router import UrlRouter

MANSION_HTML = """
<html><head><title>鶴川６丁目団地 | センチュリー21</title></head><body>
<h1>鶴川６丁目団地</h1>
<table>
  <tr><th>頭金</th><td>万円</td></tr>
  <tr><th>所在地</th><td>東京都町田市 鶴川６丁目9-12</td></tr>
  <tr><th>沿線情報</th><td>鶴川駅 徒歩19分 小田急電鉄小田原線</td></tr>
  <tr><th>価格</th><td>570万円</td></tr>
  <tr><th>管理費</th><td>4,600円</td></tr>
  <tr><th>修繕積立金</th><td>11,400円</td></tr>
  <tr><th>専有面積</th><td>52.03㎡</td></tr>
  <tr><th>その他面積</th><td>バルコニー面積：10.04㎡</td></tr>
  <tr><th>間取り・向き</th><td>3DK 南</td></tr>
  <tr><th>築年月</th><td>1975年03月</td></tr>
</table>
</body></html>
"""


def test_century21_mansion_parse():
    mp = Century21MansionParser()
    item = mp.createEntity()
    item.pageUrl = "https://www.century21.jp/mansion/tokyo/13209/detail/000802-9845"
    res = mp._parsePropertyDetailPage(item, BeautifulSoup(MANSION_HTML, "html.parser"))
    assert res.propertyName == "鶴川６丁目団地"
    assert res.price == 5_700_000
    assert res.address == "東京都町田市鶴川６丁目9-12"
    assert res.senyuMenseki == Decimal("52.03")
    assert res.balconyMenseki == Decimal("10.04")
    assert res.kanrihi == 4600
    assert res.syuzenTsumitate == 11400


def test_century21_guards_and_router():
    mp = Century21MansionParser()
    with pytest.raises(ListingEndedException):
        mp._parsePropertyDetailPage(mp.createEntity(), BeautifulSoup("<html><body>お探しの物件は見つかりませんでした</body></html>", "html.parser"))
    with pytest.raises(SkipPropertyException):
        mp._reject_non_property_url("https://www.century21.jp/kodate/tokyo/13209/detail/025901-95049")
    assert UrlRouter.resolve("https://www.century21.jp/mansion/tokyo/13209/detail/000802-9845")["site"] == "century21"
    assert UrlRouter.resolve("https://www.century21.jp/kodate/tokyo/13209/detail/025901-95049")["property_type"] == "kodate"
    assert UrlRouter.resolve("https://www.century21.jp/tochi/tokyo/13209/detail/025901-90119")["property_type"] == "tochi"
