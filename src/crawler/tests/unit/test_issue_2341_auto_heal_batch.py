"""Regression tests for #2341 (Nomura investment yield/rent fallback) and #2342 (SelfWatchdog stop on completion)."""

from decimal import Decimal
from pathlib import Path

from bs4 import BeautifulSoup

from package.parser.nomuraParser import NomuraInvestmentApartmentParser


def test_nomura_investment_yield_and_rent_fallback_from_dash_placeholder():
    """#2341: 想定利回り/想定年間収入が '―' のとき 現行利回り/現行年間収入 にフォールバックする"""
    html = """
    <html><body>
      <table>
        <tr><th>想定利回り</th><td>―</td></tr>
        <tr><th>想定年間収入</th><td>―</td></tr>
        <tr><th>現行利回り</th><td>4 %</td></tr>
        <tr><th>現行年間収入</th><td>228万円</td></tr>
      </table>
    </body></html>
    """
    soup = BeautifulSoup(html, "html.parser")
    parser = NomuraInvestmentApartmentParser()

    assert parser._parseGrossYield(soup) == Decimal(4)
    assert parser._parseAnnualRent(soup) == 2280000
    assert parser._parseMonthlyRent(soup) == 190000


def test_nomura_investment_assumed_yield_with_current_annual_rent():
    """#2341: 想定利回りが有効値で想定年間収入が '―' のとき、現行年間収入にフォールバックする"""
    html = """
    <html><body>
      <table>
        <tr><th>想定利回り</th><td>3.05 %</td></tr>
        <tr><th>想定年間収入</th><td>―</td></tr>
        <tr><th>現行利回り</th><td>―</td></tr>
        <tr><th>現行年間収入</th><td>336万円</td></tr>
      </table>
    </body></html>
    """
    soup = BeautifulSoup(html, "html.parser")
    parser = NomuraInvestmentApartmentParser()

    assert parser._parseGrossYield(soup) == Decimal("3.05")
    assert parser._parseAnnualRent(soup) == 3360000
    assert parser._parseMonthlyRent(soup) == 280000


def test_main_stops_self_watchdog_before_cleanup():
    """#2342: main.py の SelfWatchdog は stop_event を持ち cleanup_crawler_progress 前に停止される"""
    main_py = Path(__file__).resolve().parents[2] / "main.py"
    source = main_py.read_text(encoding="utf-8")

    assert "self_watchdog_stop = threading.Event()" in source
    assert "while not stop_event.wait(10.0):" in source
    stop_pos = source.rfind("self_watchdog_stop.set()")
    cleanup_pos = source.rfind("cleanup_crawler_progress(company, prop_type)")
    assert stop_pos != -1
    assert cleanup_pos != -1
    assert stop_pos < cleanup_pos
