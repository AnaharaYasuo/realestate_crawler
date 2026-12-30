# -*- coding: utf-8 -*-
"""Unit tests for Polus (polus) parsers and 10-point wiring."""
from decimal import Decimal
import pytest
from bs4 import BeautifulSoup

from package.parser.baseParser import ListingEndedException
from package.parser.polusParser import PolusKodateParser, PolusMansionParser, PolusTochiParser
from package.utils.url_router import UrlRouter

MANSION_HTML = """
<html><head><title>北赤羽レジデンス | ポラスネット</title></head><body>
<div class="modBlockDetail01__table-item"><div class="modBlockDetail01__table-title">販売価格</div><div class="modBlockDetail01__table-cell">7,780万円</div></div>
<div class="modBlockDetail01__table-item"><div class="modBlockDetail01__table-title">所在地</div><div class="modBlockDetail01__table-cell">東京都北区浮間1丁目</div></div>
<div class="modBlockDetail01__table-item"><div class="modBlockDetail01__table-title">交通</div><div class="modBlockDetail01__table-cell">埼京線 北赤羽駅 徒歩5分</div></div>
<div class="modBlockDetail01__table-item"><div class="modBlockDetail01__table-title">専有面積</div><div class="modBlockDetail01__table-cell">74.2㎡</div></div>
<div class="modBlockDetail01__table-item"><div class="modBlockDetail01__table-title">間取り</div><div class="modBlockDetail01__table-cell">3LDK</div></div>
<div class="modBlockDetail01__table-item"><div class="modBlockDetail01__table-title">管理費</div><div class="modBlockDetail01__table-cell">12,000円</div></div>
<div class="modBlockDetail01__table-item"><div class="modBlockDetail01__table-title">修繕積立金</div><div class="modBlockDetail01__table-cell">15,000円</div></div>
</body></html>
"""

LAND_HTML = """
<html><head><title>葛飾区立石7丁目 | ポラスネット</title></head><body>
<div class="modBlockDetail01__table-item"><div class="modBlockDetail01__table-title">販売価格</div><div class="modBlockDetail01__table-cell">2,600万円</div></div>
<div class="modBlockDetail01__table-item"><div class="modBlockDetail01__table-title">所在地</div><div class="modBlockDetail01__table-cell">東京都葛飾区立石７丁目</div></div>
<div class="modBlockDetail01__table-item"><div class="modBlockDetail01__table-title">土地面積</div><div class="modBlockDetail01__table-cell">42.9㎡(登記)</div></div>
<div class="modBlockDetail01__table-item"><div class="modBlockDetail01__table-title">建ぺい率</div><div class="modBlockDetail01__table-cell">80％</div></div>
<div class="modBlockDetail01__table-item"><div class="modBlockDetail01__table-title">容積率</div><div class="modBlockDetail01__table-cell">500％</div></div>
<div class="modBlockDetail01__table-item"><div class="modBlockDetail01__table-title">私道負担・接道</div><div class="modBlockDetail01__table-cell">無・南東5.4m公道</div></div>
</body></html>
"""


def test_polus_mansion_and_tochi_parse():
    mp = PolusMansionParser()
    m_item = mp.createEntity()
    m_item.pageUrl = "https://www.chuko.polusnet.com/detail.php?k=TRP913Y2607171"
    res = mp._parsePropertyDetailPage(m_item, BeautifulSoup(MANSION_HTML, "html.parser"))
    assert res.price == 77_800_000
    assert res.senyuMenseki == Decimal("74.2")
    assert res.kanrihi == 12000

    tp = PolusTochiParser()
    t_item = tp.createEntity()
    t_item.pageUrl = "https://www.chuko.polusnet.com/detail.php?k=TAY010065"
    tres = tp._parsePropertyDetailPage(t_item, BeautifulSoup(LAND_HTML, "html.parser"))
    assert tres.price == 26_000_000
    assert tres.tochiMenseki == Decimal("42.9")
    assert tres.roadType == "公道"
    assert tres.roadWidth == Decimal("5.4")


@pytest.mark.asyncio
async def test_polus_pref_transition():
    mp = PolusMansionParser()
    soup = BeautifulSoup(
        '<html><head><link rel="canonical" href="https://www.chuko.polusnet.com/mansion/area/tokyo/"/></head><body>'
        '<a href="/detail.php?k=TRP913Y2607171">A</a></body></html>',
        "html.parser",
    )
    items = [it async for it in mp.parsePropertyListPage(soup)]
    assert items[0].url == "https://www.chuko.polusnet.com/detail.php?k=TRP913Y2607171"
    assert await mp.parseNextPage(soup) == "https://www.chuko.polusnet.com/mansion/area/saitama/"


def test_polus_ended_and_router():
    mp = PolusMansionParser()
    with pytest.raises(ListingEndedException):
        mp._parsePropertyDetailPage(mp.createEntity(), BeautifulSoup("<html><body>お探しの物件は見つかりませんでした</body></html>", "html.parser"))
    assert UrlRouter.resolve("https://www.chuko.polusnet.com/detail.php?k=TRP913Y2607171")["site"] == "polus"
