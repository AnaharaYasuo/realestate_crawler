from decimal import Decimal
import pytest
from bs4 import BeautifulSoup

from package.parser.baseParser import SkipPropertyException
from package.parser.smtrcParser import SmtrcInvestmentParser


def test_smtrc_investment_parser_biko_fullwidth_yield_and_rent_issue_2507():
    parser = SmtrcInvestmentParser()
    item = parser.createEntity()

    specs = {
        "現況": "賃貸中",
        "備考": "・年間賃料７８０，０００円　・現行利回り約７．２２％・現況賃貸中〇法令上の制限",
    }
    parser._apply_invest_yield_and_rent(item, specs)

    assert item.grossYield == Decimal("7.22")
    assert item.annualRent == 780000
    assert item.monthlyRent == 780000 // 12


def test_smtrc_investment_parser_biko_man_yen_and_monthly_rent_issue_2507():
    parser = SmtrcInvestmentParser()

    item1 = parser.createEntity()
    parser._apply_invest_yield_and_rent(
        item1,
        {"備考": "想定年間収入：144.5万円／表面利回り：6.8%"},
    )
    assert item1.grossYield == Decimal("6.8")
    assert item1.annualRent == 1445000
    assert item1.monthlyRent == 1445000 // 12

    item2 = parser.createEntity()
    parser._apply_invest_yield_and_rent(
        item2,
        {"特記事項": "オーナーチェンジ物件 月額賃料９２，０００円（賃貸中）"},
    )
    assert item2.monthlyRent == 92000
    assert item2.annualRent == 92000 * 12


def test_smtrc_investment_parser_unquoted_raises_permanent_skip_issue_2507():
    parser = SmtrcInvestmentParser()
    html = """
    <html>
      <head><title>テスト事業用物件｜三井住友トラスト不動産</title></head>
      <body>
        <h1>テスト事業用物件</h1>
        <table>
          <tr><th>価格</th><td>5,000万円</td></tr>
          <tr><th>所在地</th><td>東京都渋谷区1-1-1</td></tr>
          <tr><th>備考</th><td>自己利用向け店舗付き住宅</td></tr>
        </table>
      </body>
    </html>
    """
    soup = BeautifulSoup(html, "html.parser")
    item = parser.createEntity()
    item.pageUrl = "https://smtrc.jp/detail/CompareDetails?propertyCode=TEST001&pageId=D010"

    with pytest.raises(SkipPropertyException) as exc_info:
        parser._parsePropertyDetailPage(item, soup)

    assert exc_info.value.permanent is True
