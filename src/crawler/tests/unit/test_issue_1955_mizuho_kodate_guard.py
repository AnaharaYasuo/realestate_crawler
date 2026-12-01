"""Issue #1955: MizuhoKodateParser の /investors/ URL および一棟・工場物件混入ガードテスト"""

import pytest
from bs4 import BeautifulSoup

from package.parser.baseParser import SkipPropertyException
from package.parser.mizuhoParser import MizuhoKodateParser


def test_mizuho_kodate_rejects_investor_url():
    parser = MizuhoKodateParser()
    item = parser.createEntity()
    item.url = "https://www.mizuho-re.co.jp/investors/property/000001384853/"
    soup = BeautifulSoup("<html><body><h1>上尾市中分4丁目工場</h1></body></html>", "html.parser")

    with pytest.raises(SkipPropertyException, match="investor URL"):
        parser._parsePropertyDetailPage(item, soup)


def test_mizuho_kodate_rejects_non_kodate_property_name():
    parser = MizuhoKodateParser()
    item = parser.createEntity()
    item.url = "https://www.mizuho-re.co.jp/buyers/property/001001399479/"
    html = """
    <html><body>
      <div class="detailTitle"><h3 class="h3Title">神奈川県川崎市中原区 木月１丁目【アパート（一棟）】</h3></div>
      <table><tr><th>価格</th><td>2億6,900万円</td></tr></table>
    </body></html>
    """
    soup = BeautifulSoup(html, "html.parser")

    with pytest.raises(SkipPropertyException, match="non-kodate property"):
        parser._parsePropertyDetailPage(item, soup)
