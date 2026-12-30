from __future__ import annotations

import asyncio
from unittest.mock import patch

from package.parser.athomeParser import (
    AthomeMansionParser,
    AthomeParser,
    _ATHOME_CHALLENGE_MARKERS,
)


class _ChallengeThenOkParser(AthomeMansionParser):
    def __init__(self):
        self.calls = 0

    async def _athome_fetch_once_in_browser(self, browser, url: str) -> str:
        self.calls += 1
        if self.calls == 1:
            return f"<html>{_ATHOME_CHALLENGE_MARKERS[0]}</html>"
        return "<html>物件詳細OK</html>"


def test_athome_proxy_passed_to_shared_pool_and_rotates_on_challenge(monkeypatch):
    AthomeParser._athome_shutdown_shared_browser()
    AthomeParser._athome_pw_pool = None
    AthomeParser._athome_pppoe_lock = None
    AthomeParser._athome_last_rotate_ts = 0.0

    monkeypatch.setenv("ATHOME_PROXY", "http://192.168.8.1:8882")
    monkeypatch.setenv("GL_ROUTER_ATHOME_INTERFACE", "wan_pp2")
    monkeypatch.setenv("ATHOME_PPPOE_ROTATE_WAIT_SEC", "1")
    monkeypatch.setenv("ATHOME_CHALLENGE_MAX_RETRIES", "2")

    rotate_calls: list[tuple[str, float]] = []

    def _fake_reconnect(*, interface: str, wait_sec: float):
        rotate_calls.append((interface, wait_sec))

    parser = _ChallengeThenOkParser()
    try:
        pool = AthomeMansionParser._athome_get_pw_pool()
        assert pool._proxy == {"server": "http://192.168.8.1:8882"}

        with (
            patch.object(AthomeMansionParser, "_athome_get_shared_browser", return_value=(object(), None)),
            patch.object(AthomeMansionParser, "_athome_get_available_memory_mb", return_value=4096.0),
            patch("package.utils.router_controller.reconnect_router_pppoe", side_effect=_fake_reconnect),
        ):
            result = asyncio.run(
                parser._athome_fetch_with_playwright("https://www.athome.co.jp/mansion/12345/")
            )

        assert result == "<html>物件詳細OK</html>".encode("utf-8")
        assert parser.calls == 2
        assert rotate_calls == [("wan_pp2", 1.0)]
    finally:
        AthomeParser._athome_shutdown_shared_browser()
        AthomeParser._athome_pw_pool = None
        AthomeParser._athome_pppoe_lock = None
        AthomeParser._athome_last_rotate_ts = 0.0
