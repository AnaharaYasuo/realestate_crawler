# -*- coding: utf-8 -*-
import pytest
from bs4 import BeautifulSoup

from package.parser.baseParser import IncompatiblePropertyTypeException
from package.parser.odakyuParser import OdakyuInvestmentParser, OdakyuMansionParser


def test_odakyu_mansion_raises_incompatible_type_for_ls1_commercial():
    html = """
    <html>
      <head><title>【LS1】東京都町田市玉川学園７丁目 売店舗 4,800万円 %｜不動産投資・収益物件の情報サイト</title></head>
      <body>
        <h1></h1>
        <h1 class="dF aisC">玉川学園7丁目</h1>
        <dl><dt>所在地</dt><dd>東京都町田市玉川学園７丁目</dd></dl>
        <dl><dt>価格</dt><dd>4,800万円</dd></dl>
        <dl><dt>全体階/所在階</dt><dd>3階建</dd></dl>
      </body>
    </html>
    """
    parser = OdakyuMansionParser()
    item = parser.createEntity()
    item.pageUrl = "https://ls1.odakyu-chukai.com/properties/56"

    with pytest.raises(IncompatiblePropertyTypeException) as exc_info:
        parser._parsePropertyDetailPage(item, BeautifulSoup(html, "html.parser"))

    assert exc_info.value.permanent is True


def test_odakyu_investment_raises_incompatible_type_when_yield_missing():
    html = """
    <html>
      <head><title>【LS1】東京都町田市玉川学園７丁目 売店舗 4,800万円 %｜不動産投資・収益物件の情報サイト</title></head>
      <body>
        <h1></h1>
        <h1 class="dF aisC">玉川学園7丁目</h1>
        <dl><dt>所在地</dt><dd>東京都町田市玉川学園７丁目</dd></dl>
        <dl><dt>価格</dt><dd>4,800万円</dd></dl>
        <dl><dt>想定利回り</dt><dd>-</dd></dl>
      </body>
    </html>
    """
    parser = OdakyuInvestmentParser()
    item = parser.createEntity()
    item.pageUrl = "https://ls1.odakyu-chukai.com/properties/56"

    with pytest.raises(IncompatiblePropertyTypeException) as exc_info:
        parser._parsePropertyDetailPage(item, BeautifulSoup(html, "html.parser"))

    assert exc_info.value.permanent is True
