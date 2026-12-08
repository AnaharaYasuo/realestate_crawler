"""Regression tests for auto-heal batch (#1463 athome:kodate, #1797 kenbiya:kodate, #1798 kenbiya:tochi)."""

from __future__ import annotations

import pytest
from bs4 import BeautifulSoup
from package.parser.athomeParser import AthomeKodateParser
from package.parser.baseParser import SkipPropertyException
from package.parser.kenbiyaParser import KenbiyaKodateParser, KenbiyaTochiParser


def test_athome_kodate_skips_zero_or_missing_area_permanently_1463():
    """AthomeKodateParser must permanently skip kodate listings where both land and building areas are <= 5.0 sqm (#1463)."""
    html = """
    <html><body>
      <h1>中古一戸建て テスト物件</h1>
      <table>
        <tr><th>価格</th><td>2,500万円</td></tr>
        <tr><th>所在地</th><td>東京都世田谷区テスト1-1-1</td></tr>
        <tr><th>交通</th><td>東急田園都市線 三軒茶屋駅 徒歩10分</td></tr>
        <tr><th>建物面積</th><td>-</td></tr>
        <tr><th>土地面積</th><td>-</td></tr>
      </table>
    </body></html>
    """
    parser = AthomeKodateParser()
    item = parser.createEntity()
    item.pageUrl = "https://www.athome.co.jp/kodate/6991889252/"
    soup = BeautifulSoup(html, "html.parser")

    with pytest.raises(SkipPropertyException) as exc_info:
        parser._parsePropertyDetailPage(item, soup)
    assert getattr(exc_info.value, "permanent", False) is True


def test_kenbiya_kodate_madori_extracts_fullwidth_and_plus_s_1797():
    """KenbiyaKodateParser._parseMadori must normalize full-width characters and extract +S notations (#1797)."""
    html = """
    <html><body>
      <h1>神奈川県平塚市 戸建賃貸</h1>
      <p>ファミリー向け ３ＬＤＫ＋Ｓ の広々戸建物件です。</p>
    </body></html>
    """
    parser = KenbiyaKodateParser()
    soup = BeautifulSoup(html, "html.parser")
    assert parser._parseMadori(soup, specs={}) == "3LDK+S"


def test_kenbiya_tochi_uses_transport_fallback_and_permanent_placeholder_skip_1798():
    """KenbiyaTochiParser must use _parseTransport1 fallback and mark placeholder skip as permanent (#1798)."""
    html_fallback_traffic = """
    <html><body>
      <h1>東京都町田市 売地</h1>
      <dl>
        <dt>価格</dt><dd>1,500万円</dd>
        <dt>所在地</dt><dd>東京都町田市原町田1-1-1</dd>
        <dt>沿線・駅</dt><dd>小田急小田原線 町田駅 徒歩12分</dd>
        <dt>土地面積</dt><dd>120.5㎡</dd>
        <dt>建ぺい率/容積率</dt><dd>60% / 200%</dd>
      </dl>
    </body></html>
    """
    parser = KenbiyaTochiParser()
    item = parser.createEntity()
    item.pageUrl = "https://www.kenbiya.com/pp5/s/tokyo/machida-shi/re_4758518lis/"
    parsed = parser._parsePropertyDetailPage(item, BeautifulSoup(html_fallback_traffic, "html.parser"))
    assert "町田駅" in (parsed.traffic or "")
    assert parsed.station1 == "町田"

    html_placeholder = """
    <html><body>
      <h1>東京都品川区 売地</h1>
      <dl>
        <dt>価格</dt><dd>1万円</dd>
        <dt>所在地</dt><dd>東京都品川区大崎1-1-1</dd>
        <dt>土地面積</dt><dd>1.0㎡</dd>
      </dl>
    </body></html>
    """
    item_ph = parser.createEntity()
    item_ph.pageUrl = "https://www.kenbiya.com/pp5/s/tokyo/shinagawa-ku/re_4764941et7/"
    with pytest.raises(SkipPropertyException) as exc_info:
        parser._parsePropertyDetailPage(item_ph, BeautifulSoup(html_placeholder, "html.parser"))
    assert getattr(exc_info.value, "permanent", False) is True
