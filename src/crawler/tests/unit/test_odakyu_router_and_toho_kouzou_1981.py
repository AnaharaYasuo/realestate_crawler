"""Unit tests for Issue #1981 Odakyu UrlRouter and Toho kouzou extraction fixes."""

from bs4 import BeautifulSoup

from package.parser.tohoParser import TohoKodateParser, TohoMansionParser
from package.utils.url_router import UrlRouter


def test_odakyu_house_and_land_urls_resolve():
    house_route = UrlRouter.resolve("https://www.odakyu-chukai.com/house/detail/W01417-001791/")
    assert house_route is not None
    assert house_route["site"] == "odakyu"
    assert house_route["property_type"] == "kodate"
    assert house_route["parser_cls"] == "OdakyuKodateParser"

    land_route = UrlRouter.resolve("https://www.odakyu-chukai.com/land/detail/W01413-001631/")
    assert land_route is not None
    assert land_route["site"] == "odakyu"
    assert land_route["property_type"] == "tochi"
    assert land_route["parser_cls"] == "OdakyuTochiParser"


def test_toho_parse_kouzou_reads_tatemono_kouzou_label():
    html = """
    <html><body>
      <div class="tab_std">
        <div class="hyo_t">建物構造</div>
        <div class="hyo_txt">RC</div>
      </div>
    </body></html>
    """
    soup = BeautifulSoup(html, "html.parser")
    assert TohoMansionParser()._parseKouzou(soup) == "RC"
    assert TohoKodateParser()._parseKouzou(soup) == "RC"
