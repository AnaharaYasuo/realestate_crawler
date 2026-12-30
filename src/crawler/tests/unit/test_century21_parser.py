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


@pytest.mark.asyncio
async def test_century21_nationwide_47_prefs_and_multicolumn_tr():
    kp = Century21KodateParser()
    assert len(kp.PREF_ORDER) == 47
    assert "ohita" in kp.PREF_ORDER
    hub_html = """
    <html><head><link rel="canonical" href="https://www.century21.jp/usedkodate/kumamoto"></head><body>
      <a href="/usedkodate/kumamoto/a_43101">熊本市中央区</a>
      <a href="https://www.century21.jp/usedkodate/kumamoto/a_43102">熊本市東区</a>
    </body></html>
    """
    hub_soup = BeautifulSoup(hub_html, "html.parser")
    cities = [u async for u in kp.parseRootPage(hub_soup)]
    assert cities == [
        "https://www.century21.jp/usedkodate/kumamoto/a_43101?limit=100",
        "https://www.century21.jp/usedkodate/kumamoto/a_43102?limit=100",
    ]
    nxt_pref = await kp.parseNextPrefPage(hub_soup)
    assert nxt_pref == "https://www.century21.jp/usedkodate/ohita"
    end_nxt = await kp.parseNextPrefPage(
        BeautifulSoup('<link rel="canonical" href="https://www.century21.jp/usedkodate/okinawa">', "html.parser")
    )
    assert end_nxt == ""

    pager_html = '<html><body><a class="pagination--arr is-next" href="/usedkodate/tokyo/a_13103?limit=100&amp;page=2"></a></body></html>'
    assert await kp.parseNextPage(BeautifulSoup(pager_html, "html.parser")) == "https://www.century21.jp/usedkodate/tokyo/a_13103?limit=100&page=2"

    multi_tr_html = """
    <html><body><h1>日野市神明3丁目</h1><table>
      <tr><th>所在地</th><td>東京都日野市神明3丁目</td><th>沿線情報</th><td>日野駅 徒歩10分</td></tr>
      <tr><th>価格</th><td>3,690万円</td><th>その他費用</th><td></td></tr>
      <tr><th>延床面積</th><td>67.48m²</td><th>土地面積</th><td>62.21m²</td></tr>
      <tr><th>間取り・向き</th><td>2SLDK 南</td><th>築年月</th><td>2011年08月</td></tr>
      <tr><th>物件構造</th><td>木造</td><th>駐車場</th><td>有</td></tr>
    </table></body></html>
    """
    item = kp.createEntity()
    item.pageUrl = "https://www.century21.jp/kodate/tokyo/13212/detail/004102-123223"
    res = kp._parsePropertyDetailPage(item, BeautifulSoup(multi_tr_html, "html.parser"))
    assert res.tochiMenseki == Decimal("62.21")
    assert res.tatemonoMenseki == Decimal("67.48")
    assert res.chikunengetsuStr == "2011年08月"
    assert res.kouzou == "木造"

