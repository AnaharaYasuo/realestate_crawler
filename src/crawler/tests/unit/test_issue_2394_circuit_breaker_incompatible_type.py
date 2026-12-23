from bs4 import BeautifulSoup
import pytest

from package.models.reguide import ReguideInvestment
from package.models.sumifu import SumifuInvestmentApartment
from package.parser.baseParser import IncompatiblePropertyTypeException
from package.parser.reguideParser import ReguideInvestmentParser
from package.parser.sumifuParser import SumifuInvestmentApartmentParser
from package.parser.tokyuParser import TokyuKodateParser


def test_tokyu_kodate_rejects_bunjou_with_incompatible_property_type():
    parser = TokyuKodateParser()
    with pytest.raises(IncompatiblePropertyTypeException):
        parser._reject_non_property_url("https://www.livable.co.jp/kounyu/bunjou/D0426X001/")


def test_reguide_investment_missing_yield_and_rent_raises_incompatible_property_type():
    html = """
    <html><body>
      <h1>土地 大阪市西成区橘２丁目 560万</h1>
      <table>
        <tr><th>価格</th><td>560万円</td></tr>
        <tr><th>所在地</th><td>大阪府大阪市西成区橘２丁目</td></tr>
        <tr><th>表面利回り</th><td>-</td></tr>
      </table>
    </body></html>
    """
    soup = BeautifulSoup(html, "html.parser")
    parser = ReguideInvestmentParser()
    item = ReguideInvestment(pageUrl="https://www.re-guide.jp/investment/400291/")
    with pytest.raises(IncompatiblePropertyTypeException):
        parser._parsePropertyDetailPage(item, soup)


def test_sumifu_investment_missing_yield_and_rent_raises_incompatible_property_type():
    html = """
    <html><body>
      <h1>神戸市長田区二葉町一棟アパート</h1>
      <dl><dt>価格</dt><dd>3,000万円</dd></dl>
      <dl><dt>所在地</dt><dd>兵庫県神戸市長田区二葉町</dd></dl>
    </body></html>
    """
    soup = BeautifulSoup(html, "html.parser")
    parser = SumifuInvestmentApartmentParser()
    item = SumifuInvestmentApartment(pageUrl="https://www.stepon.co.jp/pro/detail_36224023/")
    with pytest.raises(IncompatiblePropertyTypeException):
        parser._parsePropertyDetailPage(item, soup)
