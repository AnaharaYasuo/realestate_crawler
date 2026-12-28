import pytest
from bs4 import BeautifulSoup

from package.parser.baseParser import SkipPropertyException
from package.parser.nomuraParser import NomuraInvestmentApartmentParser, NomuraMansionParser


def test_nomura_normalize_property_list_href_excludes_area_urls():
    assert NomuraMansionParser._normalize_property_list_href("/pro/kubun/area/111/") == ""
    assert NomuraMansionParser._normalize_property_list_href("https://www.nomu.com/pro/kubun/area/271/") == ""
    assert NomuraMansionParser._normalize_property_list_href("https://www.nomu.com/pro/special/yield12_3/") == ""
    assert NomuraMansionParser._normalize_property_list_href("/pro/bukken_local_id/12345/") == "https://www.nomu.com/pro/bukken_local_id/12345/"


def test_nomura_investment_parser_permanently_skips_pro_special_listing_url():
    parser = NomuraInvestmentApartmentParser()
    item = parser.createEntity()
    item.pageUrl = "https://www.nomu.com/pro/special/yield12_3/"
    soup = BeautifulSoup(
        "<html><body><h1>利回り12%以上 一棟アパートの投資用｜物件一覧（収益物件・事業用物件）</h1>"
        "<dl><dt>表面利回り</dt><dd>12.5%</dd></dl></body></html>",
        "html.parser",
    )
    with pytest.raises(SkipPropertyException, match="non-detail") as exc_info:
        parser._parsePropertyDetailPage(item, soup)
    assert exc_info.value.permanent is True


def test_nomura_investment_parser_permanently_skips_listing_title_without_url():
    parser = NomuraInvestmentApartmentParser()
    item = parser.createEntity()
    soup = BeautifulSoup(
        "<html><body><h1>京都府 利回り12%以上の投資用｜物件一覧（収益物件・事業用物件）</h1>"
        "<dl><dt>表面利回り</dt><dd>12.5%</dd></dl></body></html>",
        "html.parser",
    )
    with pytest.raises(SkipPropertyException, match="non-detail") as exc_info:
        parser._parsePropertyDetailPage(item, soup)
    assert exc_info.value.permanent is True

