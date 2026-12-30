# -*- coding: utf-8 -*-
"""Unit tests for Fukuya Real Estate (fukuya) parsers and 10-point wiring."""
from decimal import Decimal
import pytest
from bs4 import BeautifulSoup

from package.parser.baseParser import ListingEndedException, SkipPropertyException
from package.parser.fukuyaParser import (
    FukuyaKodateParser,
    FukuyaMansionParser,
    FukuyaTochiParser,
)
from package.utils.url_router import UrlRouter

MANSION_HTML = """
<html><head><title>中落合マンション | 福屋不動産販売</title></head><body>
<h1>中落合マンション</h1>
<table>
  <tr><th>価格</th><td>7,999万円 ローンシミュレーション</td></tr>
  <tr><th>所在地</th><td>東京都新宿区中落合２丁目 （地図を見る）</td></tr>
  <tr><th>交通</th><td>西武池袋・豊島線 椎名町駅 徒歩7分 （椎名町駅の一覧を見る）</td></tr>
  <tr><th>築年月</th><td>2004（平成16年）年11月(築22年)</td></tr>
  <tr><th>間取り</th><td>2ＬＤＫ</td></tr>
  <tr><th>階数/階建</th><td>6階／地上11階</td></tr>
  <tr><th>専有面積<span>説明</span></th><td>55.07㎡(16.65坪)壁芯</td></tr>
  <tr><th>バルコニー面積</th><td>4.53㎡</td></tr>
  <tr><th>管理費等</th><td>13,800 円/月</td></tr>
  <tr><th>修繕積立金<span>説明</span></th><td>22,270 円/月</td></tr>
</table>
</body></html>
"""


def test_fukuya_mansion_parse():
    mp = FukuyaMansionParser()
    item = mp.createEntity()
    item.pageUrl = "https://www.fukuya-k.co.jp/shutoken/mansion/tokyo/shinjuku-ku/61247129000"
    res = mp._parsePropertyDetailPage(item, BeautifulSoup(MANSION_HTML, "html.parser"))
    assert res.propertyName == "中落合マンション"
    assert res.price == 79_990_000
    assert res.address == "東京都新宿区中落合２丁目"
    assert res.senyuMenseki == Decimal("55.07")
    assert res.balconyMenseki == Decimal("4.53")
    assert res.kanrihi == 13800
    assert res.syuzenTsumitate == 22270
    assert res.chikunengetsu is not None and res.chikunengetsu.year == 2004


def test_fukuya_guards_and_router():
    mp = FukuyaMansionParser()
    with pytest.raises(ListingEndedException):
        mp._parsePropertyDetailPage(mp.createEntity(), BeautifulSoup("<html><body>お探しの物件は見つかりませんでした</body></html>", "html.parser"))
    with pytest.raises(SkipPropertyException):
        mp._reject_non_property_url("https://www.fukuya-k.co.jp/shutoken/ikkodate/tokyo/shinjuku-ku/61247129000")
    assert UrlRouter.resolve("https://www.fukuya-k.co.jp/shutoken/mansion/tokyo/shinjuku-ku/61247129000")["site"] == "fukuya"
    assert UrlRouter.resolve("https://www.fukuya-k.co.jp/shutoken/ikkodate/tokyo/shinjuku-ku/61247129000")["property_type"] == "kodate"
    assert UrlRouter.resolve("https://www.fukuya-k.co.jp/fukuoka/land/fukuoka/fukuoka-shi-chuo-ku/61247129000")["property_type"] == "tochi"


@pytest.mark.asyncio
async def test_fukuya_nationwide_hierarchy_and_pagenavi():
    mp = FukuyaMansionParser()
    root_html = """
    <html><body>
      <a href="/shutoken/mansion/tokyo/area">東京</a>
      <a href="/kansai/mansion/osaka/area">大阪</a>
      <a href="/fukuoka/mansion/fukuoka/area">福岡</a>
    </body></html>
    """
    areas = [u async for u in mp.parseRootPage(BeautifulSoup(root_html, "html.parser"))]
    assert areas == [
        "https://www.fukuya-k.co.jp/shutoken/mansion/tokyo/area/all",
        "https://www.fukuya-k.co.jp/kansai/mansion/osaka/area/all",
        "https://www.fukuya-k.co.jp/fukuoka/mansion/fukuoka/area/all",
    ]
    navi_html = """
    <html><body>
      <ul class="pageNaviItem">
        <li class="pageNaviList"><a class="pageNaviItemBtn act" href="https://www.fukuya-k.co.jp/kansai/mansion/osaka/area/all?page=1">1</a></li>
        <li class="pageNaviList"><a class="pageNaviItemBtn" href="https://www.fukuya-k.co.jp/kansai/mansion/osaka/area/all?page=2">2</a></li>
      </ul>
    </body></html>
    """
    nxt = await mp.parseNextPage(BeautifulSoup(navi_html, "html.parser"))
    assert nxt == "https://www.fukuya-k.co.jp/kansai/mansion/osaka/area/all?page=2"

