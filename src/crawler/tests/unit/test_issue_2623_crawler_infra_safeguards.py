from unittest.mock import patch

import pytest
from bs4 import BeautifulSoup

from package.parser.kenbiyaParser import KenbiyaParserBase
from package.utils.kenbiya_config import KenbiyaRoute
from package.utils.playwright_utils import normalize_playwright_html_charset
from scripts.ops import router_pppoe_tool


def test_shared_normalize_playwright_html_charset_handles_eucjp_and_shiftjis():
    for charset in ("EUC-JP", "Shift_JIS", "cp932"):
        html = (
            f'<!DOCTYPE html><html><head><meta charset="{charset}">'
            f"<title>収益物件一覧</title></head><body><h1>物件</h1></body></html>"
        )
        normalized = normalize_playwright_html_charset(html)
        soup = BeautifulSoup(normalized, "lxml")
        assert soup.title is not None
        assert soup.title.get_text() == "収益物件一覧"
        assert soup.find("h1").get_text() == "物件"


@pytest.mark.asyncio
async def test_kenbiya_503_recovery_aborts_wan_pp1_wait_when_wan_pp2_becomes_available(tmp_path):
    state_path = str(tmp_path / "state.json")
    lock_path = str(tmp_path / "state.lock")
    detail_url = "https://www.kenbiya.com/pp5/s/tokyo/meguro-ku/re_4931821s8d/"

    # First call (during wait chunk 1): route switches from wan_pp1 -> wan_pp2
    routes = iter(
        [
            KenbiyaRoute(proxy_url="http://192.168.8.1:8882", interface="wan_pp2", rotate_wait_sec=15.0),
        ]
    )

    sleep_calls = []

    async def fake_sleep(sec: float) -> None:
        sleep_calls.append(sec)

    with (
        patch.object(KenbiyaParserBase, "_resolve_pppoe_interface_for_url", return_value="wan_pp1"),
        patch("package.parser.kenbiyaParser.resolve_kenbiya_route_for_url", side_effect=lambda _u: next(routes)),
        patch("package.api.kenbiya._get_wan_pppoe_ip", return_value="222.229.239.68"),
        patch("package.api.kenbiya.disconnect_wan_pppoe") as mock_disconnect,
        patch("package.api.kenbiya.reconnect_wan_pppoe") as mock_reconnect,
        patch("package.api.kenbiya._ensure_proxysql_tunnel_ready"),
        patch("package.parser.kenbiyaParser.asyncio.sleep", side_effect=fake_sleep),
    ):
        await KenbiyaParserBase._rotate_pppoe_ip(
            trigger_url=detail_url,
            wait_sec=600.0,
            state_path=state_path,
            lock_path=lock_path,
        )

    # Aborted after a single 15s chunk instead of sleeping 600s x 24 attempts.
    assert sleep_calls == [15.0]
    assert mock_disconnect.call_count == 1
    assert mock_reconnect.call_count == 0


def test_router_pppoe_tool_status_cli_outputs_json(capsys):
    fake_status = {
        "wan_pp1": {"username": "user1@example.jp", "isUp": True, "ip": "1.2.3.4"},
        "wan_pp2": {"username": "user2@example.jp", "isUp": True, "ip": "5.6.7.8"},
    }
    with patch.object(router_pppoe_tool, "read_pppoe_status", return_value=fake_status):
        code = router_pppoe_tool.main(["--status"])
    assert code == 0
    out = capsys.readouterr().out
    assert "user1@example.jp" in out
    assert "user2@example.jp" in out
