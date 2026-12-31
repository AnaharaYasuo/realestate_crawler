from __future__ import annotations

import asyncio
from unittest.mock import patch

from bs4 import BeautifulSoup

from package.parser.homesParser import HomesInvestmentApartmentParser
from routes import homes_routes


def test_homes_next_page_ignores_detail_link_containing_kanji_tsugi():
    """Property title containing '次' must NOT hijack pagination onto /bukkendetail/."""
    html = """
    <html>
      <head>
        <link rel="canonical" href="https://toushi.homes.co.jp/bukkensearch/addr11=13&amp;tbg[]=2/?page=31" />
      </head>
      <body>
        <a href="/bukkendetail/index/4924466/">一次取得向けアパート</a>
      </body>
    </html>
    """
    soup = BeautifulSoup(html, "html.parser")
    parser = HomesInvestmentApartmentParser.__new__(HomesInvestmentApartmentParser)

    next_url = asyncio.run(parser.parseNextPage(soup))
    assert "/bukkendetail/" not in next_url
    assert "page=32" in next_url


def test_homes_invest_apartment_start_crawls_tokyo_kanagawa_saitama_chiba_aichi():
    """homes_invest_apartment_start must crawl Tokyo, Kanagawa, Saitama, Chiba, and Aichi."""
    called_urls: list[str] = []

    class _FakeRunner:
        def main(self, url: str):
            called_urls.append(url)
            return "ok"

    with patch.object(homes_routes, "ParseHomesInvestApartmentStartAsync", return_value=_FakeRunner()):
        res = homes_routes.homes_invest_apartment_start()

    assert res == ("finish", 200)
    assert called_urls == list(homes_routes.HOMES_INVEST_APARTMENT_PREF_URLS)
    assert len(called_urls) == 5
    for code in ("addr11=13", "addr11=14", "addr11=11", "addr11=12", "addr11=23"):
        assert any(code in u and "tbg[]=2" in u for u in called_urls)


def test_homes_invest_apartment_start_honors_explicit_post_url():
    """Explicit JSON url payload in POST pagination must dispatch only that page URL and return ('finish', 200)."""
    from flask import Flask

    app = Flask(__name__)
    called_urls: list[str] = []

    class _FakeRunner:
        def main(self, url: str):
            called_urls.append(url)
            return "page2_ok"

    next_url = "https://toushi.homes.co.jp/bukkensearch/addr11=13&tbg[]=2/?page=2"
    with (
        app.test_request_context("/api/homes/investment/apartment/start", method="POST", json={"url": next_url}),
        patch.object(homes_routes, "ParseHomesInvestApartmentStartAsync", return_value=_FakeRunner()),
    ):
        res = homes_routes.homes_invest_apartment_start()

    assert res == ("finish", 200)
    assert called_urls == [next_url]


def test_homes_invest_apartment_start_rejects_untrusted_post_url():
    """Untrusted or non-homes URLs must be rejected and fallback to default prefectures."""
    from flask import Flask

    app = Flask(__name__)
    called_urls: list[str] = []

    class _FakeRunner:
        def main(self, url: str):
            called_urls.append(url)
            return "ok"

    malicious_url = "https://evil.com/exploit?tbg[]=2"
    with (
        app.test_request_context("/api/homes/investment/apartment/start", method="POST", json={"url": malicious_url}),
        patch.object(homes_routes, "ParseHomesInvestApartmentStartAsync", return_value=_FakeRunner()),
    ):
        res = homes_routes.homes_invest_apartment_start()

    assert res == ("finish", 200)
    assert malicious_url not in called_urls
    assert called_urls == list(homes_routes.HOMES_INVEST_APARTMENT_PREF_URLS)

