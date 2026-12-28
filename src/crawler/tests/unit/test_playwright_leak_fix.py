import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from package.parser.kenbiyaParser import KenbiyaParserBase


def test_fetch_chrome_waf_cookies_always_closes_browser_and_context_on_success() -> None:
    page = AsyncMock()
    page.evaluate = AsyncMock(return_value="Mozilla/5.0 TestUA")

    context = AsyncMock()
    context.new_page = AsyncMock(return_value=page)
    context.cookies = AsyncMock(return_value=[{"name": "sid", "value": "abc"}])

    browser = AsyncMock()
    browser.new_context = AsyncMock(return_value=context)

    pw = MagicMock()
    pw.chromium.launch = AsyncMock(return_value=browser)

    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=pw)
    cm.__aexit__ = AsyncMock(return_value=None)

    with patch("playwright.async_api.async_playwright", return_value=cm):
        cookies, ua = asyncio.run(KenbiyaParserBase._fetch_chrome_waf_cookies(proxy_url="http://192.168.8.1:8882"))

    assert cookies == {"sid": "abc"}
    assert ua == "Mozilla/5.0 TestUA"
    context.close.assert_awaited_once()
    browser.close.assert_awaited_once()
    cm.__aexit__.assert_awaited_once()


def test_fetch_chrome_waf_cookies_closes_browser_and_context_on_goto_error() -> None:
    page = AsyncMock()
    page.goto = AsyncMock(side_effect=RuntimeError("ERR_TUNNEL_CONNECTION_FAILED"))

    context = AsyncMock()
    context.new_page = AsyncMock(return_value=page)

    browser = AsyncMock()
    browser.new_context = AsyncMock(return_value=context)

    pw = MagicMock()
    pw.chromium.launch = AsyncMock(return_value=browser)

    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=pw)
    cm.__aexit__ = AsyncMock(return_value=None)

    with patch("playwright.async_api.async_playwright", return_value=cm):
        with pytest.raises(RuntimeError, match="ERR_TUNNEL_CONNECTION_FAILED"):
            asyncio.run(KenbiyaParserBase._fetch_chrome_waf_cookies())

    context.close.assert_awaited_once()
    browser.close.assert_awaited_once()
    cm.__aexit__.assert_awaited_once()
