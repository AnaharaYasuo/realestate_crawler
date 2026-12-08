import pytest
import datetime
import ssl
from package.parser.sekisuiParser import SekisuiMansionParser, SekisuiKodateParser
from package.models.sekisui import SekisuiMansion, SekisuiKodate
from package.utils import converter



def test_sekisui_mansion_parser():
    parser = SekisuiMansionParser()
    item = parser.createEntity()
    assert isinstance(item, SekisuiMansion)


def test_sekisui_kodate_parser():
    parser = SekisuiKodateParser()
    item = parser.createEntity()
    assert isinstance(item, SekisuiKodate)


def test_api_proc_base_connector_disables_tls_tickets():
    """Akamai CDN blocks requests with TLS session tickets; verify OP_NO_TICKET is set."""
    from package.api.sekisui import ParseSekisuiMansionStartAsync

    proc = ParseSekisuiMansionStartAsync()
    loop = proc._getActiveEventLoop()
    connector = proc._generateConnector(loop)
    try:
        assert connector._ssl.options & ssl.OP_NO_TICKET, "ssl.OP_NO_TICKET must be set in _generateConnector to prevent Akamai 403"
    finally:
        loop.run_until_complete(connector.close())




def test_converter_parse_chikunengetsu_wareki_and_seireki():
    """Verify parse_chikunengetsu handles both western calendar and Japanese wareki eras."""
    assert converter.parse_chikunengetsu("2020年3月") == datetime.date(2020, 3, 1)
    assert converter.parse_chikunengetsu("1998年11月") == datetime.date(1998, 11, 1)
    assert converter.parse_chikunengetsu("昭和54年12月") == datetime.date(1979, 12, 1)
    assert converter.parse_chikunengetsu("平成10年3月") == datetime.date(1998, 3, 1)
    assert converter.parse_chikunengetsu("令和2年5月") == datetime.date(2020, 5, 1)
    assert converter.parse_chikunengetsu("令和元年5月") == datetime.date(2019, 5, 1)
    assert converter.parse_chikunengetsu("令和元年") == datetime.date(2019, 5, 1)
    assert converter.parse_chikunengetsu("昭和元年") == datetime.date(1926, 12, 1)
    assert converter.parse_chikunengetsu("平成元年") == datetime.date(1989, 1, 1)
    assert converter.parse_chikunengetsu("不詳") is None
    assert converter.parse_chikunengetsu("-") is None
    assert converter.parse_chikunengetsu(None) is None
    assert converter.parse_chikunengetsu("令和元年1月") is None
    assert converter.parse_chikunengetsu("昭和元年1月") is None
    assert converter.parse_chikunengetsu("平成31年5月") is None
    assert converter.parse_chikunengetsu("昭和65年1月") is None


@pytest.mark.django_db
def test_sekisui_mansion_model_validation_allows_blank_optional_fields():
    """Verify SekisuiMansion allows blank/None for optional numeric and date fields."""
    mansion = SekisuiMansion(
        pageUrl="https://sumusite.sekisuihouse.co.jp/kanto/mansion/detail/TEST001/",
        propertyName="テストマンション",
        priceStr="1000万円",
        price=10000000,
        address="東京都品川区",
        chikunengetsu=None,
        floorType_chijo=None,
        floorType_chika=None,
        floorType_kai=None,
    )
    # full_clean should succeed without ValidationError
    mansion.full_clean()


def test_sekisui_tochi_specs_ignores_footer_nav_dl():
    """Issue #2069: header/nav/footer 内の共通ナビ <dl> が specs に混入して apartment 誤判定されないこと"""
    from bs4 import BeautifulSoup
    from package.parser.sekisuiParser import SekisuiTochiParser
    from package.utils.property_type_detector import PropertyTypeDetector

    html = """
    <html><head><title>東糀谷四丁目 Ｂ区画｜積水ハウス不動産の売買 [C20010072193]</title></head>
    <body>
      <main><dl><dt>価格</dt><dd>5,980万円</dd><dt>土地面積</dt><dd>100.5㎡</dd></dl></main>
      <footer><dl><dt>不動産購入</dt><dd>一戸建て 土地 マンション 投資・事業用 「シャーメゾン」オーナー</dd></dl></footer>
    </body></html>
    """
    soup = BeautifulSoup(html, "lxml")
    parser = SekisuiTochiParser()
    specs = parser._get_specs(soup)
    assert "不動産購入" not in specs
    assert specs.get("土地面積") == "100.5㎡"
    assert (
        PropertyTypeDetector.detect(
            url="https://sumusite.sekisuihouse.co.jp/kanto/tochi/detail/C20010072193/",
            title=soup.title.text.strip(),
            html_text=soup.get_text(),
            specs=specs,
            default="tochi",
        )
        == "tochi"
    )


