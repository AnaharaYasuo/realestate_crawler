"""Safe GL-MT3000 Router PPPoE Inspection & Provider Swap Tool (Issue #2623).

Provides:
- ``--status``: Read-only inspection of ``wan_pp1`` / ``wan_pp2`` usernames and live IPs via LuCI.
- ``--swap``: Swaps ``wan_pp1`` and ``wan_pp2`` PPPoE credentials via LuCI ``uci`` RPC using
  ``uci.apply(0)`` (no silent 10s rollback), then waits and performs a read-only readback
  verification to confirm persistence. Never prints passwords.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[4]
_CRAWLER_SRC = _REPO_ROOT / "src" / "crawler"
if str(_CRAWLER_SRC) not in sys.path:
    sys.path.insert(0, str(_CRAWLER_SRC))


def _load_env() -> None:
    try:
        from dotenv import load_dotenv

        load_dotenv(_REPO_ROOT / ".env")
    except ImportError:
        return


def _open_luci_network_page(page: Any, host: str, password: str) -> None:
    scheme = "http"  # nosonar: S5332 LAN-only router web interface
    page.goto(f"{scheme}://{host}:8080/cgi-bin/luci/", timeout=30000)
    page.wait_for_timeout(1000)
    page.fill('input[type="password"]', password)
    page.press('input[type="password"]', "Enter")
    page.wait_for_timeout(2000)
    page.goto(f"{scheme}://{host}:8080/cgi-bin/luci/admin/network/network", timeout=30000)
    page.wait_for_timeout(2000)


def read_pppoe_status(host: str | None = None, password: str | None = None) -> dict[str, Any]:
    """Read-only inspection of wan_pp1 and wan_pp2 usernames and live status."""
    _load_env()
    from playwright.sync_api import sync_playwright
    from package.utils.kenbiya_config import get_router_host, get_router_password
    from package.utils.playwright_utils import build_chromium_launch_kwargs

    resolved_host = get_router_host(host)
    resolved_pw = get_router_password(password)
    with sync_playwright() as p:
        browser = p.chromium.launch(**build_chromium_launch_kwargs(p.chromium, headless=True))
        try:
            page = browser.new_page()
            _open_luci_network_page(page, resolved_host, resolved_pw)
            return page.evaluate(
                """async () => {
                    const uci = await L.require('uci');
                    const net = await L.resolveDefault(L.require('network'));
                    await uci.load('network');
                    const pp1 = await net.getNetwork('wan_pp1');
                    const pp2 = await net.getNetwork('wan_pp2');
                    return {
                        wan_pp1: {
                            username: uci.get('network', 'wan_pp1', 'username'),
                            isUp: pp1 ? pp1.isUp() : false,
                            ip: pp1 ? pp1.getIPAddr() : null,
                        },
                        wan_pp2: {
                            username: uci.get('network', 'wan_pp2', 'username'),
                            isUp: pp2 ? pp2.isUp() : false,
                            ip: pp2 ? pp2.getIPAddr() : null,
                        },
                    };
                }"""
            )
        finally:
            browser.close()


def swap_pppoe_providers(
    host: str | None = None,
    password: str | None = None,
    verify_delay_sec: float = 12.0,
) -> dict[str, Any]:
    """Swap wan_pp1 and wan_pp2 PPPoE credentials and verify persistence via readback."""
    _load_env()
    from playwright.sync_api import sync_playwright
    from package.utils.kenbiya_config import get_router_host, get_router_password
    from package.utils.playwright_utils import build_chromium_launch_kwargs

    resolved_host = get_router_host(host)
    resolved_pw = get_router_password(password)
    with sync_playwright() as p:
        browser = p.chromium.launch(**build_chromium_launch_kwargs(p.chromium, headless=True))
        try:
            page = browser.new_page()
            _open_luci_network_page(page, resolved_host, resolved_pw)
            swap_res = page.evaluate(
                """async () => {
                    const uci = await L.require('uci');
                    await uci.load('network');
                    const pp1User = uci.get('network', 'wan_pp1', 'username');
                    const pp1Pass = uci.get('network', 'wan_pp1', 'password');
                    const pp2User = uci.get('network', 'wan_pp2', 'username');
                    const pp2Pass = uci.get('network', 'wan_pp2', 'password');
                    if (!pp1User || !pp2User) {
                        return { ok: false, error: 'Missing username on wan_pp1 or wan_pp2' };
                    }
                    uci.set('network', 'wan_pp1', 'username', pp2User);
                    uci.set('network', 'wan_pp1', 'password', pp2Pass);
                    uci.set('network', 'wan_pp2', 'username', pp1User);
                    uci.set('network', 'wan_pp2', 'password', pp1Pass);
                    await uci.save();
                    await uci.apply(0);
                    return { ok: true, before: { wan_pp1: pp1User, wan_pp2: pp2User } };
                }"""
            )
            if not swap_res.get("ok"):
                return swap_res
        finally:
            browser.close()

    if verify_delay_sec > 0:
        time.sleep(verify_delay_sec)
    after_status = read_pppoe_status(host=resolved_host, password=resolved_pw)
    persisted = (
        after_status["wan_pp1"]["username"] == swap_res["before"]["wan_pp2"]
        and after_status["wan_pp2"]["username"] == swap_res["before"]["wan_pp1"]
    )
    return {
        "ok": persisted,
        "persisted": persisted,
        "before": swap_res["before"],
        "after": after_status,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Safe GL-MT3000 PPPoE inspection & swap tool")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--status", action="store_true", help="Read-only inspection of wan_pp1/wan_pp2")
    group.add_argument("--swap", action="store_true", help="Swap wan_pp1/wan_pp2 credentials with readback verify")
    parser.add_argument("--verify-delay-sec", type=float, default=12.0, help="Seconds before readback verification")
    args = parser.parse_args(argv)

    if args.status:
        print(json.dumps(read_pppoe_status(), ensure_ascii=False))
        return 0
    result = swap_pppoe_providers(verify_delay_sec=args.verify_delay_sec)
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
