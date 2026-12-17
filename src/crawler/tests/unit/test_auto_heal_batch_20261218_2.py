from decimal import Decimal
import pytest
from bs4 import BeautifulSoup

from package.parser.baseParser import ListingEndedException
from package.parser.misawaParser import MisawaTochiParser
from package.parser.tokyuParser import check_tokyu_listing_ended


class TestMisawaTochiMensekiFallback:
    """Issue #2238: MisawaTochiParser._parseTochiMenseki uses _TOCHI_MENSEKI_SPEC_KEYS fallback."""

    def test_parse_tochi_menseki_falls_back_to_shikichi_menseki(self):
        parser = MisawaTochiParser()
        html = """
        <html><body>
            <table class="detail-spec">
                <tr><th>敷地面積</th><td>152.34㎡</td></tr>
            </table>
        </body></html>
        """
        soup = BeautifulSoup(html, "html.parser")
        assert parser._parseTochiMensekiStr(soup) == "152.34㎡"
        assert parser._parseTochiMenseki(soup) == Decimal("152.34")

    def test_parse_tochi_menseki_falls_back_to_kobo_key(self):
        parser = MisawaTochiParser()
        specs = {"土地面積（公簿）": "210.50m2"}
        soup = BeautifulSoup("<html><body></body></html>", "html.parser")
        assert parser._parseTochiMenseki(soup, specs=specs) == Decimal("210.50")

    def test_parse_tochi_menseki_returns_zero_when_missing(self):
        parser = MisawaTochiParser()
        soup = BeautifulSoup("<html><body></body></html>", "html.parser")
        assert parser._parseTochiMenseki(soup, specs={}) == Decimal(0)


class TestTokyuPropertyListCatalogEnded:
    """Issue #2288: Tokyu /property-list/ building listing pages raise ListingEndedException."""

    def test_property_list_url_raises_listing_ended(self):
        html = """
        <html>
            <head><title>ブランズザ・ハウス一番町(M1326C026)の売り出し中物件｜東急リバブル</title></head>
            <body><h1>ブランズザ・ハウス一番町</h1></body>
        </html>
        """
        soup = BeautifulSoup(html, "html.parser")
        with pytest.raises(ListingEndedException):
            check_tokyu_listing_ended(
                soup,
                page_url="https://www.livable.co.jp/kounyu/m/property-list/M1326C026/",
            )

    def test_property_list_title_raises_listing_ended(self):
        html = """
        <html>
            <head><title>パークコート赤坂の売り出し中物件｜東急リバブル</title></head>
            <body><h1>パークコート赤坂</h1></body>
        </html>
        """
        soup = BeautifulSoup(html, "html.parser")
        with pytest.raises(ListingEndedException):
            check_tokyu_listing_ended(soup, page_url="https://www.livable.co.jp/kounyu/m/unknown/")
