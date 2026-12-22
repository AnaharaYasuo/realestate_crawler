from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from package.parser.baseParser import AccessBlockedException, ServerBusyException
from package.parser.mizuhoParser import MizuhoMansionParser
from package.parser.smtrcParser import SmtrcMansionParser
from package.utils import mizuho_bypass


@pytest.mark.asyncio
async def test_mizuho_bypass_raises_server_busy_when_waf_403_blocks_all():
    """#2295-#2298: Akamai WAF 403 が sitemap / Playwright 双方を遮断した場合 ServerBusyException を送出する。"""
    mock_page = AsyncMock()
    mock_page.title = AsyncMock(return_value="403")
    mock_page.url = "https://www.mizuho-re.co.jp/buyers/search/area/type_Mansion/pref_13/list/"
    mock_page.goto = AsyncMock(return_value=MagicMock(status=200))
    mock_page.wait_for_timeout = AsyncMock()
    mock_page.evaluate = AsyncMock(return_value=[])
    mock_page.route = AsyncMock()
    mock_page.set_extra_http_headers = AsyncMock()
    mock_page.mouse = AsyncMock()

    mock_context = AsyncMock()
    mock_context.new_page = AsyncMock(return_value=mock_page)
    mock_context.add_init_script = AsyncMock()
    mock_context.close = AsyncMock()

    mock_browser = AsyncMock()
    mock_browser.new_context = AsyncMock(return_value=mock_context)
    mock_browser.close = AsyncMock()

    mock_pw = MagicMock()
    mock_pw.chromium.launch = AsyncMock(return_value=mock_browser)

    mock_cm = AsyncMock()
    mock_cm.__aenter__ = AsyncMock(return_value=mock_pw)
    mock_cm.__aexit__ = AsyncMock(return_value=None)

    with (
        patch.object(mizuho_bypass, "async_playwright", return_value=mock_cm),
        patch.object(
            mizuho_bypass,
            "get_mizuho_links_from_sitemap",
            new=AsyncMock(return_value=[]),
        ),
    ):
        with pytest.raises(ServerBusyException, match="Akamai WAF 403"):
            await mizuho_bypass._get_mizuho_links_once(
                "https://www.mizuho-re.co.jp/buyers/search/area/type_Mansion/pref_13/list/"
            )


@pytest.mark.asyncio
async def test_mizuho_parser_propagates_server_busy_from_bypass():
    """#2295-#2298: MizuhoParser._execute_playwright_bypass_links は ServerBusyException を握りつぶさない。"""
    parser = MizuhoMansionParser()
    with patch(
        "package.parser.mizuhoParser.get_mizuho_links",
        new=AsyncMock(side_effect=ServerBusyException("WAF 403")),
    ):
        with pytest.raises(ServerBusyException):
            await parser._execute_playwright_bypass_links()


@pytest.mark.asyncio
async def test_smtrc_get_content_uses_curl_cffi_before_playwright_on_403():
    """#2075: SmtrcParser._getContent は 403 発生時に Playwright より先に curl_cffi を試行し成功時は即返却する。"""
    parser = SmtrcMansionParser()
    valid_html = b"<html><body>" + b"a" * 1500 + b"</body></html>"
    url = "https://smtrc.jp/list/listViewLive/index?search=city&prefcode=13&bukenkind=2"

    with (
        patch(
            "package.parser.baseParser.ParserBase._getContent",
            new=AsyncMock(side_effect=AccessBlockedException("HTTP Status 403 Forbidden")),
        ),
        patch.object(
            parser,
            "_smtrc_fetch_with_curl_cffi",
            new=AsyncMock(return_value=valid_html),
        ) as mock_cffi,
        patch.object(
            parser,
            "_smtrc_fetch_with_playwright",
            new=AsyncMock(return_value=b"blocked"),
        ) as mock_pw,
    ):
        result = await parser._getContent(MagicMock(), url)

    assert result == valid_html
    mock_cffi.assert_awaited_once_with(url)
    mock_pw.assert_not_awaited()


@pytest.mark.asyncio
async def test_smtrc_get_content_raises_server_busy_when_both_curl_cffi_and_playwright_blocked():
    """#2075: curl_cffi・Playwright 双方がブロックされた場合は ServerBusyException を送出する。"""
    parser = SmtrcMansionParser()
    url = "https://smtrc.jp/list/listViewLive/index?search=city&prefcode=13&bukenkind=2"

    with (
        patch(
            "package.parser.baseParser.ParserBase._getContent",
            new=AsyncMock(side_effect=AccessBlockedException("HTTP Status 403 Forbidden")),
        ),
        patch.object(
            parser,
            "_smtrc_fetch_with_curl_cffi",
            new=AsyncMock(return_value=b""),
        ),
        patch.object(
            parser,
            "_smtrc_fetch_with_playwright",
            new=AsyncMock(return_value=b"blocked"),
        ),
        patch("asyncio.sleep", new=AsyncMock()),
    ):
        with pytest.raises(ServerBusyException):
            await parser._getContent(MagicMock(), url)
