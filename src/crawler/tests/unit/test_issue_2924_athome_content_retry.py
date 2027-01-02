"""Unit tests for Issue #2924: Athome Playwright page.content() navigation retry."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

import setup_env  # noqa: F401
from package.parser.athomeParser import AthomeMansionParser


def test_athome_read_content_retries_on_navigation_error():
    parser = AthomeMansionParser.__new__(AthomeMansionParser)
    page = MagicMock()
    page.content = AsyncMock(
        side_effect=[
            RuntimeError(
                "Page.content: Unable to retrieve content because the page is navigating and changing the content."
            ),
            "<html><body>OK</body></html>",
        ]
    )
    page.wait_for_load_state = AsyncMock()
    page.wait_for_timeout = AsyncMock()

    result = asyncio.run(
        parser._athome_read_content_with_retry(page, "https://www.athome.co.jp/tochi/123/", max_attempts=3)
    )

    assert result == "<html><body>OK</body></html>"
    assert page.content.await_count == 2
    page.wait_for_load_state.assert_awaited_once_with("domcontentloaded", timeout=3000)
    page.wait_for_timeout.assert_awaited_once_with(500)


def test_athome_read_content_raises_non_navigation_error_immediately():
    parser = AthomeMansionParser.__new__(AthomeMansionParser)
    page = MagicMock()
    page.content = AsyncMock(side_effect=RuntimeError("Target page, context or browser has been closed"))
    page.wait_for_load_state = AsyncMock()
    page.wait_for_timeout = AsyncMock()

    with pytest.raises(RuntimeError, match="Target page, context or browser has been closed"):
        asyncio.run(
            parser._athome_read_content_with_retry(page, "https://www.athome.co.jp/tochi/123/", max_attempts=3)
        )

    assert page.content.await_count == 1
    page.wait_for_load_state.assert_not_called()


def test_athome_read_content_raises_after_max_attempts():
    parser = AthomeMansionParser.__new__(AthomeMansionParser)
    page = MagicMock()
    page.content = AsyncMock(
        side_effect=RuntimeError(
            "Page.content: Unable to retrieve content because the page is navigating and changing the content."
        )
    )
    page.wait_for_load_state = AsyncMock()
    page.wait_for_timeout = AsyncMock()

    with pytest.raises(RuntimeError, match="navigating and changing the content"):
        asyncio.run(
            parser._athome_read_content_with_retry(page, "https://www.athome.co.jp/tochi/123/", max_attempts=3)
        )

    assert page.content.await_count == 3
    assert page.wait_for_load_state.await_count == 2
