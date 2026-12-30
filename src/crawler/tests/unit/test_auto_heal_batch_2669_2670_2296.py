import asyncio
from unittest.mock import AsyncMock

import pytest
from bs4 import BeautifulSoup

from package.parser.baseParser import SkipPropertyException
from package.parser.homesParser import HomesKodateParser, HomesTochiParser
from package.utils.mizuho_bypass import (
    MIZUHO_BASE_URL,
    MIZUHO_PAGE_TIMEOUT_MS,
    MIZUHO_TOP_TIMEOUT_MS,
    _warmup_mizuho_top_page,
)


def test_homes_tochi_skips_one_yen_placeholder_listing_2670():
    html = """
    <html><head><title>愛知県豊橋市の投資用土地 (価格: 0.0001万円)</title></head><body>
    <table>
      <tr><th>物件名</th><td>前芝町字東売地</td></tr>
      <tr><th>所在地</th><td>愛知県豊橋市前芝町字東</td></tr>
      <tr><th>価格</th><td class="prg-priceTableItem">0.0001 万円</td></tr>
      <tr><th>土地面積</th><td class="prg-landAreaTableItem">297.52㎡</td></tr>
    </table>
    </body></html>
    """
    parser = HomesTochiParser()
    item = parser.createEntity()
    item.pageUrl = "https://toushi.homes.co.jp/bukkendetail/index/4926931/"
    soup = BeautifulSoup(html, "html.parser")
    with pytest.raises(SkipPropertyException, match="Placeholder/invalid price"):
        parser._parsePropertyDetailPage(item, soup)


def test_homes_kodate_skips_ultra_low_unit_price_listing_2669():
    html = """
    <html><head><title>秋田県にかほ市の戸建賃貸 (価格: 1万円)</title></head><body>
    <table>
      <tr><th>物件名</th><td>にかほ市平沢 中古戸建</td></tr>
      <tr><th>所在地</th><td>秋田県にかほ市平沢</td></tr>
      <tr><th>価格</th><td class="prg-priceTableItem">1 万円</td></tr>
      <tr><th>建物面積</th><td class="prg-houseAreaTableItem">264.09㎡</td></tr>
      <tr><th>土地面積</th><td class="prg-landAreaTableItem">1639.46㎡</td></tr>
    </table>
    </body></html>
    """
    parser = HomesKodateParser()
    item = parser.createEntity()
    item.pageUrl = "https://toushi.homes.co.jp/bukkendetail/index/4880355/"
    soup = BeautifulSoup(html, "html.parser")
    with pytest.raises(SkipPropertyException, match="Ultra-low unit price"):
        parser._parsePropertyDetailPage(item, soup)


def test_homes_kodate_allows_normal_price_and_unit_price():
    html = """
    <html><head><title>東京都世田谷区 中古戸建</title></head><body>
    <table>
      <tr><th>物件名</th><td>世田谷区中古戸建</td></tr>
      <tr><th>所在地</th><td>東京都世田谷区成城1-1-1</td></tr>
      <tr><th>価格</th><td class="prg-priceTableItem">3,500万円</td></tr>
      <tr><th>建物面積</th><td class="prg-houseAreaTableItem">95.00㎡</td></tr>
      <tr><th>土地面積</th><td class="prg-landAreaTableItem">110.00㎡</td></tr>
    </table>
    </body></html>
    """
    parser = HomesKodateParser()
    item = parser.createEntity()
    item.pageUrl = "https://toushi.homes.co.jp/bukkendetail/index/9999999/"
    soup = BeautifulSoup(html, "html.parser")
    parsed = parser._parsePropertyDetailPage(item, soup)
    assert parsed.price == 35_000_000


def test_mizuho_warmup_top_page_tolerates_timeout_and_uses_extended_timeouts_2296():
    assert MIZUHO_TOP_TIMEOUT_MS >= 30000
    assert MIZUHO_PAGE_TIMEOUT_MS >= 40000

    page = AsyncMock()
    page.goto.side_effect = TimeoutError("Page.goto: Timeout 35000ms exceeded.")

    asyncio.run(_warmup_mizuho_top_page(page))
    page.goto.assert_awaited_once_with(
        MIZUHO_BASE_URL,
        wait_until="domcontentloaded",
        timeout=MIZUHO_TOP_TIMEOUT_MS,
    )
