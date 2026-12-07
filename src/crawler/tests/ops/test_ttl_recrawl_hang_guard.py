"""Regression tests for Issue #2035: Playwright hang guard and deadline grace cancellation."""

from __future__ import annotations

import asyncio
import datetime
from unittest.mock import AsyncMock, patch

import pytest

from package.parser.athomeParser import AthomeMansionParser
from scripts.ops.run_ttl_expired_recrawl import _await_workers_with_deadline_grace


@pytest.mark.asyncio
async def test_await_workers_with_deadline_grace_cancels_hung_worker() -> None:
    """Hung worker tasks must be cancelled after deadline + grace_sec so batch flush can proceed."""
    cancelled_flag = False

    async def hung_worker() -> None:
        nonlocal cancelled_flag
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            cancelled_flag = True
            raise

    async def fast_worker() -> None:
        await asyncio.sleep(0.01)

    workers = [
        asyncio.create_task(hung_worker()),
        asyncio.create_task(fast_worker()),
    ]
    past_deadline = datetime.datetime.now(datetime.UTC) - datetime.timedelta(seconds=1)

    await _await_workers_with_deadline_grace(workers, deadline_utc=past_deadline, grace_sec=0.15)

    assert cancelled_flag is True
    assert all(w.done() for w in workers)


@pytest.mark.asyncio
async def test_athome_get_content_times_out_hung_playwright_and_falls_back() -> None:
    """AthomeParser._getContent must enforce total timeout on Playwright and fall back to HTTP."""
    parser = AthomeMansionParser()
    parser._ATHOME_PLAYWRIGHT_TOTAL_TIMEOUT_SEC = 0.1

    async def hung_playwright(_url: str) -> bytes:
        await asyncio.sleep(3600)
        return b""

    with (
        patch.object(parser, "_athome_fetch_with_playwright", side_effect=hung_playwright),
        patch(
            "package.parser.baseParser.ParserBase._getContent",
            new=AsyncMock(return_value=b"<html>fallback</html>"),
        ) as mock_super_get,
    ):
        result = await parser._getContent(None, "https://www.athome.co.jp/mansion/123/")

    assert result == b"<html>fallback</html>"
    mock_super_get.assert_awaited_once()
