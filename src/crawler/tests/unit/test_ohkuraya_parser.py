# -*- coding: utf-8 -*-
"""Unit tests for Okuraya Jutaku (ohkuraya) parser and 10-point wiring."""
from decimal import Decimal
import pytest
from bs4 import BeautifulSoup

from package.parser.baseParser import ListingEndedException
from package.parser.ohkurayaParser import OhkurayaMansionParser
from package.utils.url_router import UrlRouter

DETAIL_HTML = """
<html><head><title>トーカンマンション大島 B号棟</title></head><body>
<h1>トーカンマンション大島 B号棟</h1>
<dl>
  <dt>マンション名</dt><dd>トーカンマンション大島 B号棟</dd>
  <dt>価格</dt><dd>3,300 万円 ローンシミュレーション</dd>
  <dt>所在地</dt><dd>東京都江東区大島7丁目12-18 地図を見る</dd>
  <dt>交通</dt><dd>都営新宿線 「 大島 」駅まで 徒歩9分</dd>
  <dt>専有面積</dt><dd>60㎡ （壁芯）</dd>
  <dt>間取り</dt><dd>2DK+S（納戸）</dd>
  <dt>バルコニー面積</dt><dd>7.8㎡</dd>
  <dt>建物構造</dt><dd>鉄骨鉄筋コンクリート・鉄筋コンクリート造</dd>
  <dt>所在階/階建</dt><dd>6階 / 地上10階建</dd>
  <dt>築年月</dt><dd>1982年10月</dd>
  <dt>棟総戸数 / 総戸数</dt><dd>86戸 / 264戸</dd>
  <dt>管理費</dt><dd>8,940円 / 月</dd>
  <dt>修繕積立金</dt><dd>10,920円 / 月</dd>
  <dt>現況</dt><dd>賃貸中</dd>
  <dt>引渡し可能年月</dt><dd>2027年1月上旬</dd>
  <dt>土地権利</dt><dd>所有権</dd>
</dl>
</body></html>
"""

LIST_HTML = """
<html><body>
  <a href="/property/detail/id/08202612002">物件1</a>
  <a href="https://www.ohkuraya.co.jp/property/detail/id/61202605002">物件2</a>
  <a rel="next" href="/search?page=2">次へ</a>
</body></html>
"""


def test_ohkuraya_mansion_parse():
    parser = OhkurayaMansionParser()
    item = parser.createEntity()
    item.pageUrl = "https://www.ohkuraya.co.jp/property/detail/id/08202612002"
    soup = BeautifulSoup(DETAIL_HTML, "html.parser")
    res = parser._parsePropertyDetailPage(item, soup)
    assert res.propertyName == "トーカンマンション大島 B号棟"
    assert res.price == 33_000_000
    assert res.address == "東京都江東区大島7丁目12-18"
    assert res.senyuMenseki == Decimal("60")
    assert res.balconyMenseki == Decimal("7.8")
    assert res.kanrihi == 8940
    assert res.syuzenTsumitate == 10920
    assert res.madori == "2DK+S（納戸）"
    assert res.kaisu == "6階 / 地上10階建"


@pytest.mark.asyncio
async def test_ohkuraya_list_and_pagination():
    parser = OhkurayaMansionParser()
    soup = BeautifulSoup(LIST_HTML, "html.parser")
    items = [it async for it in parser.parsePropertyListPage(soup)]
    assert [it.url for it in items] == [
        "https://www.ohkuraya.co.jp/property/detail/id/08202612002",
        "https://www.ohkuraya.co.jp/property/detail/id/61202605002",
    ]
    assert await parser.parseNextPage(soup) == "https://www.ohkuraya.co.jp/search?page=2"


def test_ohkuraya_listing_ended_and_router():
    parser = OhkurayaMansionParser()
    ended_soup = BeautifulSoup("<html><body>お探しの物件は見つかりませんでした</body></html>", "html.parser")
    with pytest.raises(ListingEndedException):
        parser._parsePropertyDetailPage(parser.createEntity(), ended_soup)
    route = UrlRouter.resolve("https://www.ohkuraya.co.jp/property/detail/id/08202612002")
    assert route["site"] == "ohkuraya"
    assert route["property_type"] == "mansion"
