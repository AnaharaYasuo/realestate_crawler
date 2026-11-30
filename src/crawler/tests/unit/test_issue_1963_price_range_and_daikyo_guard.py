"""Regression tests for Issue #1963: tilde price range splitting and DaikyoMansion non-mansion guard."""

from __future__ import annotations

import pytest
from bs4 import BeautifulSoup
from package.parser.baseParser import SkipPropertyException
from package.parser.daikyoParser import DaikyoMansionParser
from package.utils.converter import parse_price


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("6,380万円~1億1,500万円", 63_800_000),
        ("7,680万円~2億800万円", 76_800_000),
        ("8,740万円～1億10万円", 87_400_000),
        ("1億2,000万円〜1億5,000万円", 120_000_000),
        ("4,980万円", 49_800_000),
    ],
)
def test_parse_price_splits_tilde_range_to_lower_bound(raw: str, expected: int):
    """Range strings with half/full-width tilde must parse the lower bound instead of concatenating digits."""
    assert parse_price(raw) == expected


def test_daikyo_mansion_skips_non_mansion_with_building_and_land_area_only():
    """DaikyoMansionParser must skip non-mansion listings having building/land area without senyuMenseki."""
    html = """
    <html>
      <head><title>テスト物件 | 大京穴吹不動産</title></head>
      <body>
        <h1>保土ケ谷テスト物件</h1>
        <table>
          <tr><th>価格</th><td>5,500万円</td></tr>
          <tr><th>所在地</th><td>神奈川県横浜市保土ケ谷区岩井町</td></tr>
          <tr><th>交通</th><td>横須賀線 「保土ケ谷」駅 徒歩5分</td></tr>
          <tr><th>建物面積</th><td>125.96m2</td></tr>
          <tr><th>土地面積</th><td>43.96m2</td></tr>
          <tr><th>建ぺい率</th><td>80%</td></tr>
        </table>
      </body>
    </html>
    """
    soup = BeautifulSoup(html, "html.parser")
    parser = DaikyoMansionParser()
    item = parser.createEntity()
    item.pageUrl = "https://www.daikyo-anabuki.co.jp/buy/detail/MHF84721/"

    with pytest.raises(SkipPropertyException):
        parser._parsePropertyDetailPage(item, soup)
