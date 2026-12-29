"""Issue #2567: KenbiyaTochiParser の1万円未満プレースホルダー価格スキップ回帰テスト。"""

from __future__ import annotations

from bs4 import BeautifulSoup
import pytest

from package.parser.baseParser import SkipPropertyException
from package.parser.kenbiyaParser import KenbiyaTochiParser


def _build_tochi_html(price_text: str, area_text: str = "200.00㎡") -> BeautifulSoup:
    html = f"""
    <html>
      <head><title>豊橋市前芝町 土地｜健美家</title></head>
      <body>
        <div id="property_detail">
          <dl>
            <dt>物件名</dt><dd>豊橋市前芝町 土地</dd>
            <dt>価格</dt><dd>{price_text}</dd>
            <dt>住所</dt><dd>愛知県豊橋市前芝町</dd>
            <dt>土地面積</dt><dd>{area_text}</dd>
            <dt>建ぺい率/容積率</dt><dd>60% / 200%</dd>
          </dl>
        </div>
      </body>
    </html>
    """
    return BeautifulSoup(html, "html.parser")


@pytest.mark.parametrize("price_text", ["0円", "0万円", "0.1万円", "0.5万円"])
def test_kenbiya_tochi_skips_placeholder_price_below_10000_jpy(price_text: str):
    """土地面積が通常サイズでも価格が1万円未満のダミー物件は SkipPropertyException になること。"""
    parser = KenbiyaTochiParser()
    item = parser.createEntity()
    item.pageUrl = "https://www.kenbiya.com/pp5/t/aichi/toyohashi-shi/re_4926931mtc/"
    soup = _build_tochi_html(price_text=price_text, area_text="250.00㎡")

    with pytest.raises(SkipPropertyException, match="price < 10,000 JPY"):
        parser._parsePropertyDetailPage(item, soup)


def test_kenbiya_tochi_accepts_normal_price_listing():
    """通常価格（1,500万円）の土地物件は正常にパースされること。"""
    parser = KenbiyaTochiParser()
    item = parser.createEntity()
    item.pageUrl = "https://www.kenbiya.com/pp5/t/aichi/toyohashi-shi/re_9999999abc/"
    soup = _build_tochi_html(price_text="1,500万円", area_text="250.00㎡")

    result = parser._parsePropertyDetailPage(item, soup)
    assert float(result.price) == 15_000_000.0
    assert float(result.tochiMenseki) == 250.0
