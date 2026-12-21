# -*- coding: utf-8 -*-
"""Regression tests for Issue #2305:
1. UrlRouter resolves https://ls1.odakyu-chukai.com/properties/<id> to OdakyuInvestmentParser.
2. Mizuho Playwright bypass propagates ListingEndedException on genuine HTTP 404/410 even when initial aiohttp returned 403.
"""
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from package.parser.baseParser import ListingEndedException, LoadPropertyPageException
from package.parser.mizuhoParser import MizuhoMansionParser
from package.utils.mizuho_bypass import get_mizuho_page_html
from package.utils.url_router import UrlRouter


def _session_with_status(status: int, body: bytes = b"") -> AsyncMock:
    session = AsyncMock()
    resp = AsyncMock()
    resp.status = status
    resp.read = AsyncMock(return_value=body)
    resp.__aenter__ = AsyncMock(return_value=resp)
    resp.__aexit__ = AsyncMock(return_value=None)
    session.get = MagicMock(return_value=resp)
    return session


@pytest.mark.parametrize(
    "url",
    [
        "https://ls1.odakyu-chukai.com/properties/164932",
        "https://ls1.odakyu-chukai.com/properties/144554",
        "https://www.odakyu-chukai.com/invest/detail/12345/",
    ],
)
def test_url_router_resolves_odakyu_ls1_investment_urls(url: str):
    route = UrlRouter.resolve(url)
    assert route is not None, f"UrlRouter failed to resolve {url}"
    assert route["site"] == "odakyu"
    assert route["property_type"] == "apartment"
    assert route["parser_cls"] == "OdakyuInvestmentParser"
    assert route["model_cls"] == "OdakyuInvestment"


@pytest.mark.asyncio
async def test_get_mizuho_page_html_propagates_listing_ended_on_404():
    page = AsyncMock()
    page.goto = AsyncMock(side_effect=[MagicMock(status=200), MagicMock(status=404)])
    page.wait_for_timeout = AsyncMock()
    page.title = AsyncMock(return_value="404")
    page.content = AsyncMock(return_value="<html><title>404</title></html>")

    context = AsyncMock()
    context.new_page = AsyncMock(return_value=page)
    context.add_init_script = AsyncMock()
    context.close = AsyncMock()

    browser = AsyncMock()
    browser.new_context = AsyncMock(return_value=context)
    browser.close = AsyncMock()

    chromium = MagicMock()
    chromium.launch = AsyncMock(return_value=browser)

    playwright = MagicMock()
    playwright.chromium = chromium
    playwright.__aenter__ = AsyncMock(return_value=playwright)
    playwright.__aexit__ = AsyncMock(return_value=None)

    with patch("package.utils.mizuho_bypass.async_playwright", return_value=playwright):
        with pytest.raises(ListingEndedException):
            await get_mizuho_page_html("https://www.mizuho-re.co.jp/buyers/property/002301186801/")


@pytest.mark.asyncio
async def test_mizuho_403_then_playwright_404_raises_listing_ended():
    parser = MizuhoMansionParser()
    session = _session_with_status(403)
    with patch(
        "package.utils.mizuho_bypass.get_mizuho_page_html",
        new_callable=AsyncMock,
        side_effect=ListingEndedException("MizuhoBypass: Listing ended HTTP 404"),
    ):
        with pytest.raises(ListingEndedException):
            await parser._getContent(
                session, "https://www.mizuho-re.co.jp/buyers/property/002301186801/"
            )


@pytest.mark.asyncio
async def test_mizuho_403_then_playwright_empty_still_raises_load_error():
    parser = MizuhoMansionParser()
    session = _session_with_status(403)
    with (
        patch(
            "package.utils.mizuho_bypass.fetch_mizuho_via_curl_cffi",
            new=AsyncMock(return_value=(None, "")),
        ),
        patch(
            "package.utils.mizuho_bypass.get_mizuho_page_html",
            new_callable=AsyncMock,
            return_value=b"",
        ),
    ):
        with pytest.raises(LoadPropertyPageException):
            await parser._getContent(
                session, "https://www.mizuho-re.co.jp/buyers/property/002301186801/"
            )
