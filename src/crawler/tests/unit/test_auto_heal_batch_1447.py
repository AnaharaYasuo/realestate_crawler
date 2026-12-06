import pytest
from bs4 import BeautifulSoup
from decimal import Decimal

from package.parser.athomeParser import AthomeKodateParser
from package.parser.baseParser import SkipPropertyException
from package.parser.misawaParser import MisawaMansionParser
from package.parser.nomuraParser import NomuraMansionParser


def _make_misawa_html(title: str, specs: dict[str, str], price: str = "3,240万円") -> BeautifulSoup:
    rows = "".join(f"<tr><th>{k}</th><td>{v}</td></tr>" for k, v in specs.items())
    html = f"""
    <html>
      <body>
        <h1 class="detail-title">{title}</h1>
        <div class="detail-price"><span class="num">{price}</span></div>
        <div class="detail-address">千葉県千葉市美浜区幕張西6丁目</div>
        <table class="detail-spec">{rows}</table>
      </body>
    </html>
    """
    return BeautifulSoup(html, "html.parser")


class TestMisawaMansionNonMansionGuard:
    """Regression tests for Issue #1447 (misawa:mansion)."""

    @pytest.mark.parametrize(
        ("title", "specs"),
        [
            (
                "【中古戸建】千葉市美浜区幕張西六丁目",
                {"物件種別": "中古戸建", "土地面積": "103.83m²", "建物面積": "92.12m²", "間取り": "3LDK"},
            ),
            (
                "【売地】八王子市東浅川町272",
                {"物件種別": "売地", "土地面積": "35.85m²"},
            ),
            (
                "【マンション 】～当社保有一棟マンション情報～ブリリアントヒルズ",
                {"物件種別": "マンション", "土地面積": "158.26m²", "建物面積": "313.72m²", "間取り": "1K"},
            ),
            (
                "ブリリアントヒルズ",
                {"物件種別": "マンション", "土地面積": "158.26m²", "建物面積": "313.72m²", "専有面積": "1m²", "間取り": "1K"},
            ),
        ],
    )
    def test_rejects_non_kubun_mansion(self, title, specs):
        parser = MisawaMansionParser()
        soup = _make_misawa_html(title, specs)
        item = parser.createEntity()
        item.pageUrl = "https://realestate.misawa.co.jp/search/sale/detail/9524179/"
        with pytest.raises(SkipPropertyException):
            parser._parsePropertyDetailPage(item, soup)

    def test_accepts_normal_kubun_mansion(self):
        parser = MisawaMansionParser()
        soup = _make_misawa_html(
            "サンプル区分マンション 501号室",
            {
                "物件種別": "中古マンション",
                "専有面積": "68.50m²",
                "間取り": "3LDK",
                "所在階": "5階",
                "完成時期": "2010年05月",
                "沿線・駅": "JR中央線 新宿駅 徒歩8分",
            },
        )
        item = parser.createEntity()
        item.pageUrl = "https://realestate.misawa.co.jp/search/sale/detail/9999999/"
        res = parser._parsePropertyDetailPage(item, soup)
        assert res.senyuMenseki == Decimal("68.50")


class TestNomuraMansionAnomalousAreaGuard:
    """Regression tests for Issue #1957 (nomura:mansion)."""

    def test_rejects_excessive_senyu_menseki(self):
        parser = NomuraMansionParser()
        html = """
        <html>
          <body>
            <h1>プライムパークス品川シーサイド ザ・タワー</h1>
            <div class="item_price"><span class="num">1億2,000</span><span class="unit">万円</span></div>
            <table class="item_table">
              <tr><th>所在地</th><td>東京都品川区東品川4丁目</td></tr>
              <tr><th>間取り</th><td>2LDK</td></tr>
              <tr><th>専有面積</th><td>12,680m<sup>2</sup>（3,835.7坪）</td></tr>
              <tr><th>築年月</th><td>2019年1月</td></tr>
            </table>
          </body>
        </html>
        """
        soup = BeautifulSoup(html, "html.parser")
        item = parser.createEntity()
        item.pageUrl = "https://www.nomu.com/mansion/id/RC770568/"
        with pytest.raises(SkipPropertyException):
            parser._parsePropertyDetailPage(item, soup)


class TestAthomeKodateAnomalyGuard:
    """Regression tests for Issue #1463 (athome:kodate)."""

    @staticmethod
    def _make_athome_kodate_html(price: str, land_area: str, bldg_area: str) -> BeautifulSoup:
        html = f"""
        <html>
          <body>
            <h1>中古一戸建て テスト物件</h1>
            <table>
              <tr><th>物件種目</th><td>中古一戸建て</td></tr>
              <tr><th>価格</th><td>{price}</td></tr>
              <tr><th>所在地</th><td>東京都世田谷区テスト1-1-1</td></tr>
              <tr><th>間取り</th><td>3LDK</td></tr>
              <tr><th>土地面積</th><td>{land_area}</td></tr>
              <tr><th>建物面積</th><td>{bldg_area}</td></tr>
              <tr><th>築年月</th><td>2015年3月</td></tr>
            </table>
          </body>
        </html>
        """
        return BeautifulSoup(html, "html.parser")

    @pytest.mark.parametrize("price_str", ["99万円", "78万円", "1万円"])
    def test_rejects_anomalous_low_price(self, price_str):
        parser = AthomeKodateParser()
        soup = self._make_athome_kodate_html(price_str, "120.00㎡", "95.00㎡")
        item = parser.createEntity()
        item.pageUrl = "https://www.athome.co.jp/kodate/6991889252/"
        with pytest.raises(SkipPropertyException):
            parser._parsePropertyDetailPage(item, soup)

    def test_rejects_excessive_land_area(self):
        parser = AthomeKodateParser()
        soup = self._make_athome_kodate_html("3,500万円", "25,527.10㎡", "95.00㎡")
        item = parser.createEntity()
        item.pageUrl = "https://www.athome.co.jp/kodate/6992563981/"
        with pytest.raises(SkipPropertyException):
            parser._parsePropertyDetailPage(item, soup)

    def test_rejects_anomalous_low_unit_price(self):
        parser = AthomeKodateParser()
        soup = self._make_athome_kodate_html("495万円", "6,000.00㎡", "120.00㎡")
        item = parser.createEntity()
        item.pageUrl = "https://www.athome.co.jp/kodate/6984021776?RECOMMFLG=1"
        with pytest.raises(SkipPropertyException):
            parser._parsePropertyDetailPage(item, soup)

    def test_sync_auto_heal_issues_normalizes_crlf_and_blank_lines(self):
        from scripts.ops.sync_auto_heal_issues import SubprocessGhClient

        raw = "line1\r\n\r\n\r\n\r\nline2\r\nline3\r\r\n\r\nline4"
        assert SubprocessGhClient._normalize_markdown_body(raw) == "line1\n\nline2\nline3\n\nline4"
