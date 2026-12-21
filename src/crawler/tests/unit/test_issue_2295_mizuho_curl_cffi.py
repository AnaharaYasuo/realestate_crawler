# -*- coding: utf-8 -*-
"""Regression tests for Mizuho Akamai WAF bypass via curl_cffi (#2295-#2298)."""
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from package.parser.baseParser import ListingEndedException
from package.parser.mizuhoParser import MizuhoMansionParser
from package.utils import mizuho_bypass


@pytest.mark.asyncio
async def test_fetch_sitemap_text_prefers_curl_cffi():
    xml = "<urlset><url><loc>https://www.mizuho-re.co.jp/buyers/property/001/</loc></url></urlset>"
    session = MagicMock()
    session.get = MagicMock(side_effect=AssertionError("aiohttp should not be called"))

    with patch(
        "package.utils.mizuho_bypass.fetch_mizuho_via_curl_cffi",
        new=AsyncMock(return_value=(200, xml)),
    ):
        result = await mizuho_bypass._fetch_sitemap_text(
            session, "https://www.mizuho-re.co.jp/sitemap_detail_mansion.xml"
        )

    assert result == xml


@pytest.mark.asyncio
async def test_fetch_sitemap_text_falls_back_to_aiohttp_on_403():
    xml = "<urlset><url><loc>https://www.mizuho-re.co.jp/buyers/property/002/</loc></url></urlset>"
    resp = AsyncMock()
    resp.status = 200
    resp.text = AsyncMock(return_value=xml)
    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=resp)
    cm.__aexit__ = AsyncMock(return_value=None)
    session = MagicMock()
    session.get = MagicMock(return_value=cm)

    with patch(
        "package.utils.mizuho_bypass.fetch_mizuho_via_curl_cffi",
        new=AsyncMock(return_value=(403, "")),
    ):
        result = await mizuho_bypass._fetch_sitemap_text(
            session, "https://www.mizuho-re.co.jp/sitemap_detail_mansion.xml"
        )

    assert result == xml


@pytest.mark.asyncio
async def test_mizuho_parser_detail_uses_curl_cffi_before_playwright():
    parser = MizuhoMansionParser()
    url = "https://www.mizuho-re.co.jp/buyers/property/001300898696/"
    with (
        patch(
            "package.utils.mizuho_bypass.fetch_mizuho_via_curl_cffi",
            new=AsyncMock(return_value=(200, "<html><body>mizuho ok</body></html>")),
        ),
        patch(
            "package.utils.mizuho_bypass.get_mizuho_page_html",
            new=AsyncMock(side_effect=AssertionError("Playwright should not be called")),
        ),
    ):
        html = await parser._playwright_bypass_or_raise(url, 403)

    assert b"mizuho ok" in html


@pytest.mark.asyncio
async def test_mizuho_parser_detail_404_via_curl_cffi_raises_listing_ended():
    parser = MizuhoMansionParser()
    url = "https://www.mizuho-re.co.jp/buyers/property/000000000000/"
    with patch(
        "package.utils.mizuho_bypass.fetch_mizuho_via_curl_cffi",
        new=AsyncMock(return_value=(404, "<html>Not Found</html>")),
    ):
        with pytest.raises(ListingEndedException):
            await parser._playwright_bypass_or_raise(url, 403)
