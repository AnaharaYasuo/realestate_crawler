from decimal import Decimal
from pathlib import Path
from bs4 import BeautifulSoup

from package.parser.heimParser import HeimTochiParser
from package.parser.misawaParser import MisawaTochiParser
from package.parser.sumifuParser import SumifuTochiParser


def test_dockerfile_sets_playwright_browsers_path():
    repo_root = Path(__file__).resolve().parents[4]
    dockerfile = (repo_root / "Dockerfile").read_text(encoding="utf-8")
    assert "ENV PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright" in dockerfile


def test_misawa_tochi_missing_menseki_returns_decimal_zero():
    parser = MisawaTochiParser()
    soup = BeautifulSoup("<html><body><table class='outline'><tr><th>価格</th><td>3,000万円</td></tr></table></body></html>", "html.parser")
    assert parser._parseTochiMenseki(soup, specs={}) == Decimal(0)


def test_sumifu_tochi_okuyuki_overflow_is_guarded():
    parser = SumifuTochiParser()
    item = parser.createEntity()
    item.tochiMenseki = Decimal("5000.00")
    item.setsumen = "0.1m"
    item.douroHaba = None
    item.douroMuki = ""
    item.douroKubun = ""
    item.setsudou = ""
    parser._apply_sumifu_tochi_road_eval(item)
    assert item.okuyuki is None


def test_heim_tochi_extracts_non_tokyo_address_and_table_price_and_area():
    parser = HeimTochiParser()
    html = """
    <html><body>
      <h1 class="screen-reader-text">スマートハイムプレイス四街道大日</h1>
      <div>所在地のご案内：千葉県四街道市大日エリア</div>
      <table>
        <tr><th>種別</th><th>区画</th><th>販売価格</th><th>土地面積</th></tr>
        <tr><td>種別 土地</td><td>区画 1</td><td>販売価格 2,010万円</td><td>土地面積 120.02m2（36.3坪）</td></tr>
      </table>
    </body></html>
    """
    soup = BeautifulSoup(html, "html.parser")
    addr = parser._parseAddress(soup, specs={})
    price = parser._parsePrice(soup, specs={})
    area = parser._parseTochiMenseki(soup, specs={})
    assert "千葉県四街道市" in addr
    assert price == 20100000
    assert area == Decimal("120.02")
