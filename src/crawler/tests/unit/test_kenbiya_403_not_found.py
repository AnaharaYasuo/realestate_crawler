"""Tests for Kenbiya HTTP 403 / not_found page detection as ListingEndedException."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

from bs4 import BeautifulSoup
import pytest

from package.parser.baseParser import ListingEndedException, ServerBusyException
from package.parser.kenbiyaParser import KenbiyaMansionParser


KENBIYA_NOT_FOUND_HTML = """<!DOCTYPE html>
<html lang="ja">
  <head>
    <meta charset="UTF-8" />
    <title>【健美家】不動産投資と収益物件の情報サイト</title>
    <script>pushDataLayer('error_datalayer_parameter_notfound');</script>
  </head>
  <body id="not_found">
    <div id="container">
      <p>ページが見つかりませんでした</p>
      <p>大変申し訳ありません。お探しの情報は見つかりませんでした。</p>
    </div>
  </body>
</html>
"""


def test_is_not_found_html_detects_kenbiya_not_found_page():
    assert KenbiyaMansionParser._is_not_found_html(KENBIYA_NOT_FOUND_HTML.encode("utf-8")) is True
    assert KenbiyaMansionParser._is_not_found_html(KENBIYA_NOT_FOUND_HTML) is True
    assert KenbiyaMansionParser._is_not_found_html(b"<html><body>403 Forbidden</body></html>") is False


@pytest.mark.asyncio
async def test_handle_response_or_403_raises_listing_ended_on_403_not_found_without_playwright():
    parser = KenbiyaMansionParser()
    parser._try_playwright_on_403 = AsyncMock(return_value=b"should not be called")

    response = MagicMock()
    response.status = 403
    response.read = AsyncMock(return_value=KENBIYA_NOT_FOUND_HTML.encode("utf-8"))

    session = MagicMock()
    url = "https://www.kenbiya.com/pp1/s/tokyo/taito-ku/re_4764494jft/"

    with pytest.raises(ListingEndedException):
        await parser._handle_response_or_403(session, response, url, attempt=0, max_timeouts=3)

    parser._try_playwright_on_403.assert_not_awaited()


@pytest.mark.asyncio
async def test_handle_response_or_403_still_raises_server_busy_on_waf_403():
    parser = KenbiyaMansionParser()
    parser._try_playwright_on_403 = AsyncMock(return_value=None)

    response = MagicMock()
    response.status = 403
    response.read = AsyncMock(return_value=b"<html><body>403 Forbidden</body></html>")

    session = MagicMock()
    url = "https://www.kenbiya.com/pp1/s/tokyo/taito-ku/re_4764494jft/"

    with pytest.raises(ServerBusyException):
        await parser._handle_response_or_403(session, response, url, attempt=0, max_timeouts=3)

    parser._try_playwright_on_403.assert_awaited_once()


def test_populate_common_fields_raises_listing_ended_on_not_found_soup():
    parser = KenbiyaMansionParser()
    item = parser.createEntity()
    item.pageUrl = "https://www.kenbiya.com/pp1/s/tokyo/taito-ku/re_4764494jft/"
    soup = BeautifulSoup(KENBIYA_NOT_FOUND_HTML, "html.parser")

    with pytest.raises(ListingEndedException):
        parser._populate_common_fields(item, soup)
