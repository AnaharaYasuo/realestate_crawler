"""
Issue #2877: _async_fetch_kenbiya_via_parser が finally で
KenbiyaParserBase.close_shared_cffi_sessions() を呼び、ソケットリークを防止する単体テスト。
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from package.parser.kenbiyaParser import KenbiyaParserBase
from scripts.ops import fetch_stage2_property_images as fetch_mod


def test_async_fetch_kenbiya_closes_shared_cffi_sessions_on_success():
    fake_parser = AsyncMock()
    fake_parser._getContent.return_value = b"<html>ok</html>"

    with (
        patch("package.utils.url_router.UrlRouter.create_parser", return_value=fake_parser),
        patch.object(KenbiyaParserBase, "close_shared_cffi_sessions", new_callable=AsyncMock) as mock_close,
    ):
        result = asyncio.run(fetch_mod._async_fetch_kenbiya_via_parser("https://www.kenbiya.com/pp2/re_1/"))

    assert result == b"<html>ok</html>"
    mock_close.assert_awaited_once()


def test_async_fetch_kenbiya_closes_shared_cffi_sessions_on_timeout():
    fake_parser = AsyncMock()
    fake_parser._getContent.side_effect = TimeoutError("slow response")

    with (
        patch("package.utils.url_router.UrlRouter.create_parser", return_value=fake_parser),
        patch.object(KenbiyaParserBase, "close_shared_cffi_sessions", new_callable=AsyncMock) as mock_close,
    ):
        with pytest.raises(TimeoutError):
            asyncio.run(fetch_mod._async_fetch_kenbiya_via_parser("https://www.kenbiya.com/pp2/re_1/"))

    mock_close.assert_awaited_once()
