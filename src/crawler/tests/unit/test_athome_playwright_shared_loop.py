from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

from package.parser.athomeParser import AthomeMansionParser


class _DummyAthomeParser(AthomeMansionParser):
    async def _athome_settle_page(self, page, url: str) -> None:
        return None

    async def _athome_reload_if_challenge(self, page, url: str, content_str: str) -> str:
        return content_str


def test_athome_shared_loop_reuses_single_browser_across_multiple_event_loops():
    """Calling _athome_fetch_with_playwright from separate asyncio.run() loops must reuse 1 driver/browser."""
    AthomeMansionParser._athome_shutdown_shared_browser()

    start_calls = 0
    launch_calls = 0
    closed_browsers = 0
    stopped_pws = 0

    class _FakePage:
        async def route(self, *_args, **_kwargs):
            return None

        async def content(self):
            return "<html>ok</html>"

        async def close(self):
            return None

    class _FakeContext:
        async def add_init_script(self, *_args, **_kwargs):
            return None

        async def new_page(self):
            return _FakePage()

        async def close(self):
            return None

    class _FakeBrowser:
        def __init__(self):
            self._connected = True

        def is_connected(self):
            return self._connected

        async def new_context(self, **_kwargs):
            return _FakeContext()

        async def close(self):
            nonlocal closed_browsers
            self._connected = False
            closed_browsers += 1

    class _FakeChromium:
        async def launch(self, **_kwargs):
            nonlocal launch_calls
            launch_calls += 1
            return _FakeBrowser()

    class _FakePW:
        def __init__(self):
            self.chromium = _FakeChromium()

        async def stop(self):
            nonlocal stopped_pws
            stopped_pws += 1

    class _FakeAsyncPlaywright:
        async def start(self):
            nonlocal start_calls
            start_calls += 1
            return _FakePW()

    parser = _DummyAthomeParser.__new__(_DummyAthomeParser)

    try:
        with (
            patch("playwright.async_api.async_playwright", return_value=_FakeAsyncPlaywright()),
            patch("package.utils.playwright_utils.build_chromium_launch_kwargs", side_effect=lambda _c, **kw: kw),
            patch.object(AthomeMansionParser, "_athome_get_available_memory_mb", return_value=4096.0),
        ):
            # Simulate 5 separate fire-and-forget worker threads each calling asyncio.run()
            for idx in range(5):
                result = asyncio.run(
                    parser._athome_fetch_with_playwright(f"https://www.athome.co.jp/mansion/{idx}/")
                )
                assert result == b"<html>ok</html>"

        assert start_calls == 1, f"Expected 1 Playwright driver start, got {start_calls}"
        assert launch_calls == 1, f"Expected 1 Chromium launch, got {launch_calls}"
        assert len(AthomeMansionParser._athome_pw_state) == 1
    finally:
        AthomeMansionParser._athome_shutdown_shared_browser()

    assert closed_browsers == 1
    assert stopped_pws == 1
    assert len(AthomeMansionParser._athome_pw_state) == 0
