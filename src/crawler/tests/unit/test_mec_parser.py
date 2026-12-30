# -*- coding: utf-8 -*-
"""Unit tests for Mitsubishi Estate House Net (mec) parsers and 10-point wiring."""
from decimal import Decimal
import pytest
from bs4 import BeautifulSoup

from package.parser.baseParser import ListingEndedException, SkipPropertyException
from package.parser.mecParser import (
    MecInvestmentParser,
    MecKodateParser,
    MecMansionParser,
    MecTochiParser,
)
from package.utils.url_router import UrlRouter


MANSION_HTML = """
<html><head><title>ザ・パークハウス市谷加賀町レジデンス</title></head><body>
<h1>ザ・パークハウス市谷加賀町レジデンス</h1>
<table>
  <tr><th>物件名</th><td>ザ・パークハウス市谷加賀町レジデンス</td></tr>
  <tr><th>所在地</th><td>東京都新宿区 市谷加賀町１丁目 地図・周辺情報</td></tr>
  <tr><th>交通</th><td>都営大江戸線 「 牛込柳町 」駅 徒歩6分</td></tr>
  <tr><th>価格</th><td>19,000 万円 ローンシミュレーション</td></tr>
  <tr><th>管理費</th><td>22,130円／月</td></tr>
  <tr><th>修繕積立金</th><td>13,960円／月</td></tr>
  <tr><th>専有面積</th><td>91.82㎡（27.77坪）壁芯</td></tr>
  <tr><th>その他面積</th><td>バルコニー面積 5.9㎡</td></tr>
  <tr><th>間取り</th><td>3LDK</td></tr>
  <tr><th>建築時期</th><td>2021年09月</td></tr>
  <tr><th>総戸数</th><td>228戸</td></tr>
  <tr><th>階層</th><td>地上8階建て</td></tr>
  <tr><th>所在階</th><td>3階</td></tr>
  <tr><th>構造</th><td>RC造</td></tr>
  <tr><th>用途地域</th><td>1種中高</td></tr>
  <tr><th>引渡し</th><td>相談</td></tr>
  <tr><th>現況</th><td>空室</td></tr>
  <tr><th>土地権利</th><td>所有権</td></tr>
</table>
</body></html>
"""

KODATE_HTML = """
<html><head><title>大田区石川町１丁目</title></head><body>
<h1>大田区石川町１丁目</h1>
<table>
  <tr><th>所在地</th><td>東京都大田区 石川町１丁目 地図・周辺情報</td></tr>
  <tr><th>交通</th><td>東急池上線 「 石川台 」駅 徒歩8分</td></tr>
  <tr><th>価格</th><td>1億4,800万円</td></tr>
  <tr><th>建物面積</th><td>134.6㎡（40.71坪）登記</td></tr>
  <tr><th>土地面積</th><td>150.5㎡（45.52坪）登記</td></tr>
  <tr><th>間取り</th><td>4LDK+S</td></tr>
  <tr><th>建築時期</th><td>1995年04月</td></tr>
  <tr><th>構造</th><td>鉄骨造</td></tr>
  <tr><th>建ぺい率／容積率</th><td>建ぺい率 50％・容積率 100％</td></tr>
  <tr><th>接道方向</th><td>一方、私道 方向：北西 幅員：3.5m</td></tr>
  <tr><th>土地権利</th><td>所有権</td></tr>
</table>
</body></html>
"""

TOCHI_HTML = """
<html><head><title>西宮市上甲東園４丁目</title></head><body>
<h1>西宮市上甲東園４丁目</h1>
<table>
  <tr><th>所在地</th><td>兵庫県西宮市 上甲東園４丁目 地図・周辺情報</td></tr>
  <tr><th>交通</th><td>阪急今津線 「 甲東園 」駅 徒歩8分</td></tr>
  <tr><th>価格</th><td>4,780 万円</td></tr>
  <tr><th>土地面積</th><td>145.95㎡（44.14坪）登記</td></tr>
  <tr><th>建ぺい率／容積率</th><td>建ぺい率 40％・容積率 150％</td></tr>
  <tr><th>用途地域</th><td>2種低層</td></tr>
  <tr><th>接道方向</th><td>一方、公道 方向：北東 幅員：5.9m</td></tr>
  <tr><th>地目</th><td>宅地</td></tr>
  <tr><th>土地権利</th><td>所有権</td></tr>
</table>
</body></html>
"""

INVEST_HTML = """
<html><head><title>クレアートアドバンス大阪城南</title></head><body>
<h1>中古マンション クレアートアドバンス大阪城南</h1>
<dl>
  <dt>物件名</dt><dd>クレアートアドバンス大阪城南</dd>
  <dt>所在地</dt><dd>大阪府大阪市中央区上町</dd>
  <dt>交通</dt><dd>地下鉄谷町線「谷町六丁目」駅 徒歩3分</dd>
  <dt>価格</dt><dd>1,480万円</dd>
  <dt>表面利回り：</dt><dd>5.30 %</dd>
  <dt>年間総収入（現状）：</dt><dd>788,400円</dd>
  <dt>専有面積</dt><dd>24.4㎡（7.38坪）壁芯</dd>
  <dt>築年月</dt><dd>2004年07月</dd>
  <dt>階層</dt><dd>地上12階</dd>
  <dt>構造</dt><dd>RC造</dd>
  <dt>現況</dt><dd>賃貸中</dd>
</dl>
</body></html>
"""

LIST_HTML = """
<html><body>
  <div class="card"><a href="/mansion/detail/D38X30789">物件A</a><span>19,000万円</span></div>
  <div class="card"><a href="https://www.mec-h.com/mansion/detail/D38X30793">物件B</a></div>
  <a rel="next" href="/mansion/list?page=2">次へ</a>
</body></html>
"""


def test_mec_mansion_parse():
    parser = MecMansionParser()
    item = parser.createEntity()
    item.pageUrl = "https://www.mec-h.com/mansion/detail/D38X30789"
    soup = BeautifulSoup(MANSION_HTML, "html.parser")
    res = parser._parsePropertyDetailPage(item, soup)
    assert res.propertyName == "ザ・パークハウス市谷加賀町レジデンス"
    assert res.price == 190_000_000
    assert res.address == "東京都新宿区市谷加賀町１丁目"
    assert res.senyuMenseki == Decimal("91.82")
    assert res.kanrihi == 22130
    assert res.syuzenTsumitate == 13960
    assert res.madori == "3LDK"
    assert res.kaisu == "3階/地上8階建て"


def test_mec_kodate_parse():
    parser = MecKodateParser()
    item = parser.createEntity()
    item.pageUrl = "https://www.mec-h.com/house/detail/D37X31141"
    soup = BeautifulSoup(KODATE_HTML, "html.parser")
    res = parser._parsePropertyDetailPage(item, soup)
    assert res.propertyName == "大田区石川町１丁目"
    assert res.price == 148_000_000
    assert res.tochiMenseki == Decimal("150.5")
    assert res.tatemonoMenseki == Decimal("134.6")
    assert res.madori == "4LDK+S"
    assert res.kouzou == "鉄骨造"


def test_mec_tochi_parse():
    parser = MecTochiParser()
    item = parser.createEntity()
    item.pageUrl = "https://www.mec-h.com/land/detail/U13X21592"
    soup = BeautifulSoup(TOCHI_HTML, "html.parser")
    res = parser._parsePropertyDetailPage(item, soup)
    assert res.price == 47_800_000
    assert res.tochiMenseki == Decimal("145.95")
    assert res.kenpei == "40％"
    assert res.youseki == "150％"
    assert res.roadType == "公道"
    assert res.roadDirection == "北東"
    assert res.roadWidth == Decimal("5.9")


def test_mec_investment_parse():
    parser = MecInvestmentParser()
    item = parser.createEntity()
    item.pageUrl = "https://www.mec-h.com/biz/U12X20827"
    soup = BeautifulSoup(INVEST_HTML, "html.parser")
    res = parser._parsePropertyDetailPage(item, soup)
    assert res.price == 14_800_000
    assert res.grossYield == Decimal("5.30")
    assert res.annualRent == 788400
    assert res.monthlyRent == 65700
    assert res.tatemonoMenseki == Decimal("24.4")


@pytest.mark.asyncio
async def test_mec_list_and_pagination():
    parser = MecMansionParser()
    soup = BeautifulSoup(LIST_HTML, "html.parser")
    items = [it async for it in parser.parsePropertyListPage(soup)]
    assert [it.url for it in items] == [
        "https://www.mec-h.com/mansion/detail/D38X30789",
        "https://www.mec-h.com/mansion/detail/D38X30793",
    ]
    next_url = await parser.parseNextPage(soup)
    assert next_url == "https://www.mec-h.com/mansion/list?page=2"


def test_mec_listing_ended_and_cross_type_guard():
    parser = MecMansionParser()
    ended_soup = BeautifulSoup("<html><title>エラー</title><body>お探しの物件は見つかりませんでした</body></html>", "html.parser")
    with pytest.raises(ListingEndedException):
        parser._parsePropertyDetailPage(parser.createEntity(), ended_soup)
    with pytest.raises(SkipPropertyException):
        parser._reject_non_property_url("https://www.mec-h.com/house/detail/D37X31141")


def test_mec_url_router():
    assert UrlRouter.resolve("https://www.mec-h.com/mansion/detail/D38X30789")["site"] == "mec"
    assert UrlRouter.resolve("https://www.mec-h.com/house/detail/D37X31141")["property_type"] == "kodate"
    assert UrlRouter.resolve("https://www.mec-h.com/land/detail/U13X21592")["property_type"] == "tochi"
    assert UrlRouter.resolve("https://www.mec-h.com/biz/U12X20827")["property_type"] == "apartment"
