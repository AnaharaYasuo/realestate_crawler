# ruff: noqa: E402
"""Router PPPoE Reconnect Controller (GL-MT3000 / OpenWrt LuCI).

Controls PPPoE interface reconnection on the local GL-MT3000 router to obtain
a fresh dynamic IPv4 address for sites requiring IP rotation (e.g. Kenbiya / F5 BIG-IP WAF),
while maintaining the primary cross-pass (ds-xpass) connection for all other traffic.
"""

from __future__ import annotations

import logging
import random
import time

from package.utils.kenbiya_config import (
    DEFAULT_LUCI_GOTO_TIMEOUT_MS,
    DEFAULT_PPPOE_CONNECT_TIMEOUT_SEC,
    DEFAULT_PROXY_PROBE_TIMEOUT_SEC,
    get_all_pppoe_interfaces,
    get_detail_pppoe_interface,
    get_list_pppoe_interface,
    get_router_host,
    get_router_password,
    is_cloud_environment,
)

logger = logging.getLogger(__name__)
_PASSWORD_INPUT_SELECTOR = "input[type=password]"

PPPOE_LIST_INTERFACE = get_list_pppoe_interface()
PPPOE_DETAIL_INTERFACE = get_detail_pppoe_interface()

def _generate_random_mac() -> str:
    """Generate a random locally-administered unicast MAC address (02:xx:xx:xx:xx:xx)."""
    octets = [0x02] + [random.randint(0x00, 0xFF) for _ in range(5)]
    return ":".join(f"{b:02x}" for b in octets)


def reconnect_router_pppoe(
    host: str | None = None,
    password: str | None = None,
    interface: str = PPPOE_LIST_INTERFACE,
    disconnect_wait_sec: float = 15.0,
    connect_timeout_sec: float = DEFAULT_PPPOE_CONNECT_TIMEOUT_SEC,
) -> dict[str, str | bool | None]:
    """Signals GL.iNet / OpenWrt LuCI to drop and reconnect PPPoE interface.

    Returns dict with status, previous_ip, and new_ip.
    """
    host = get_router_host(host)
    password = get_router_password(password)

    if not password:
        logger.info("GL_ROUTER_PASSWORD not configured. Skipping PPPoE reconnect.")
        return {"success": False, "skipped": True, "reason": "no_password"}

    # Cloud environment check: only execute in local / non-cloud environments
    if is_cloud_environment():
        logger.info("Cloud environment detected. Skipping local router PPPoE reconnect.")
        return {"success": False, "skipped": True, "reason": "cloud_environment"}

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        logger.warning("playwright not installed in current Python environment. Skipping PPPoE reconnect.")
        return {"success": False, "skipped": True, "reason": "playwright_not_installed"}

    result: dict[str, str | bool | None] = {
        "success": False,
        "interface": interface,
        "previous_ip": None,
        "new_ip": None,
    }

    try:
        logger.info("Connecting to GL-MT3000 LuCI at %s:8080 to reconnect %s...", host, interface)
        with sync_playwright() as p:
            from package.utils.playwright_utils import build_chromium_launch_kwargs

            browser = p.chromium.launch(**build_chromium_launch_kwargs(p.chromium, headless=True))
            page = browser.new_page()

            # 1. Login to LuCI (LuCI runs on local LAN router over HTTP port 8080)
            scheme = "http"  # nosonar: S5332 LAN-only router web interface
            login_url = f"{scheme}://{host}:8080/cgi-bin/luci/"
            page.goto(login_url, timeout=DEFAULT_LUCI_GOTO_TIMEOUT_MS)
            page.wait_for_timeout(1000)
            page.fill(_PASSWORD_INPUT_SELECTOR, password)
            page.press(_PASSWORD_INPUT_SELECTOR, "Enter")
            page.wait_for_timeout(2000)

            # 2. Navigate to Network Interfaces to initialize LuCI session & network models
            net_url = f"{scheme}://{host}:8080/cgi-bin/luci/admin/network/network"
            page.goto(net_url, timeout=DEFAULT_LUCI_GOTO_TIMEOUT_MS)
            page.wait_for_timeout(2000)

            # Get current IP
            prev_status = page.evaluate(f"""async () => {{
                const net = await L.resolveDefault(L.require('network'));
                const iface = await net.getNetwork('{interface}');
                return {{
                    isUp: iface ? iface.isUp() : false,
                    ip: iface ? iface.getIPAddr() : null
                }};
            }}""")
            result["previous_ip"] = prev_status.get("ip")
            logger.info("Current %s status: %s", interface, prev_status)

            # 3. Trigger /sbin/ifdown
            logger.info("Bringing down %s...", interface)
            page.evaluate(f"""async () => {{
                const fs = await L.resolveDefault(L.require('fs'));
                return await fs.exec('/sbin/ifdown', ['{interface}']);
            }}""")

            logger.info("Waiting %.1fs disconnected for ISP carrier-grade session timeout...", disconnect_wait_sec)
            time.sleep(disconnect_wait_sec)

            # 3.5. Randomize WAN MAC address before bringing up PPPoE
            new_mac = _generate_random_mac()
            logger.info("Updating router WAN MAC address to %s...", new_mac)
            try:
                page.evaluate(f"""async () => {{
                    const fs = await L.resolveDefault(L.require('fs'));
                    await fs.exec('/sbin/uci', ['set', 'network.wan.macaddr={new_mac}']);
                    await fs.exec('/sbin/uci', ['commit', 'network']);
                    return await fs.exec('/etc/init.d/network', ['reload']);
                }}""")
                result["new_mac"] = new_mac
            except Exception as mac_err:
                logger.warning("Failed to update router WAN MAC address (continuing with ifup): %s", mac_err)

            # 4. Trigger /sbin/ifup
            logger.info("Bringing up %s...", interface)
            page.evaluate(f"""async () => {{
                const fs = await L.resolveDefault(L.require('fs'));
                return await fs.exec('/sbin/ifup', ['{interface}']);
            }}""")

            # 5. Poll for interface to become active
            start_poll = time.time()
            new_ip = None
            while time.time() - start_poll < connect_timeout_sec:
                time.sleep(2)
                cur_status = page.evaluate(f"""async () => {{
                    const net = await L.resolveDefault(L.require('network'));
                    const iface = await net.getNetwork('{interface}');
                    return {{
                        isUp: iface ? iface.isUp() : false,
                        ip: iface ? iface.getIPAddr() : null
                    }};
                }}""")
                if cur_status.get("isUp") and cur_status.get("ip"):
                    new_ip = cur_status.get("ip")
                    break

            result["new_ip"] = new_ip
            result["success"] = bool(new_ip)

            # Reload VPN policy routing so it immediately updates its table with the interface
            if result["success"]:
                try:
                    page.evaluate("""async () => {
                        const fs = await L.resolveDefault(L.require('fs'));
                        return await fs.exec('/etc/init.d/vpn-policy-routing', ['reload']);
                    }""")
                    logger.info("PPPoE reconnect succeeded. %s -> %s (VPR rules reloaded)", result["previous_ip"], result["new_ip"])
                except Exception as vpr_err:
                    logger.warning(
                        "PPPoE reconnect succeeded (%s -> %s), but VPR reload timed out/failed (non-fatal): %s",
                        result["previous_ip"],
                        result["new_ip"],
                        vpr_err,
                    )
            else:
                logger.warning("PPPoE interface did not come up within timeout.")

            browser.close()
    except Exception as e:
        logger.exception("Failed to reconnect router PPPoE: %s", e)
        result["error"] = str(e)

    return result

def ensure_router_pppoe_reconnected() -> None:
    """Convenience helper called at the start of crawler pipeline execution.

    Safely attempts PPPoE reconnect if configured, never crashing caller on error.
    """
    if not get_router_password():
        return
    try:
        reconnect_router_pppoe()
    except Exception as e:
        logger.warning("Optional PPPoE pre-flight reconnect encountered non-fatal error: %s", e)


def disconnect_router_pppoe(
    host: str | None = None,
    password: str | None = None,
    interface: str = PPPOE_LIST_INTERFACE,
) -> dict:
    """Disconnect the PPPoE interface on the GL.iNet GL-MT3000 router via LuCI."""
    host = get_router_host(host)
    password = get_router_password(password)

    result = {"success": False, "error": None}
    if not host or not password or is_cloud_environment():
        return result

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        logger.warning("Playwright is not installed; skipping router PPPoE disconnect.")
        return result

    try:
        logger.info("Connecting to GL-MT3000 LuCI at %s:8080 to disconnect %s...", host, interface)
        with sync_playwright() as p:
            from package.utils.playwright_utils import build_chromium_launch_kwargs

            browser = p.chromium.launch(**build_chromium_launch_kwargs(p.chromium, headless=True))
            page = browser.new_page()
            scheme = "http"  # nosonar: S5332 LAN-only router web interface
            page.goto(f"{scheme}://{host}:8080/cgi-bin/luci/", timeout=DEFAULT_LUCI_GOTO_TIMEOUT_MS)
            page.wait_for_timeout(1000)
            page.fill(_PASSWORD_INPUT_SELECTOR, password)
            page.press(_PASSWORD_INPUT_SELECTOR, "Enter")
            page.wait_for_timeout(2000)
            page.goto(
                f"{scheme}://{host}:8080/cgi-bin/luci/admin/network/network",
                timeout=DEFAULT_LUCI_GOTO_TIMEOUT_MS,
            )
            page.wait_for_timeout(2000)

            res = page.evaluate(f"""async () => {{
                const fs = await L.resolveDefault(L.require('fs'));
                return await fs.exec('/sbin/ifdown', ['{interface}']);
            }}""")
            result["success"] = bool(res and res.get("code") == 0)
            logger.info("PPPoE disconnect completed for %s: %s", interface, res)
            browser.close()
    except Exception as e:
        logger.warning("Failed to disconnect router PPPoE: %s", e)
        result["error"] = str(e)

    return result


def ensure_router_pppoe_disconnected() -> None:
    """Safely disconnect both list and detail PPPoE interfaces at the end of local crawler execution."""
    if not get_router_password():
        return
    for iface in get_all_pppoe_interfaces():
        try:
            disconnect_router_pppoe(interface=iface)
        except Exception as e:
            logger.warning(
                "Optional PPPoE post-flight disconnect for %s encountered non-fatal error: %s",
                iface,
                e,
            )


def ensure_proxy_pppoe_up(
    proxy_url: str,
    interface: str,
    probe_timeout_sec: float = DEFAULT_PROXY_PROBE_TIMEOUT_SEC,
) -> bool:
    """Verify proxy_url is reachable; if not, reconnect the backing PPPoE interface."""
    if not proxy_url:
        return True
    import urllib.request  # noqa: PLC0415

    try:
        proxy = urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url})
        opener = urllib.request.build_opener(proxy)
        with opener.open("https://api.ipify.org", timeout=probe_timeout_sec) as resp:
            ip = resp.read().decode("utf-8", errors="ignore").strip()
        logger.info("[RouterPreflight] Proxy %s (%s) is reachable (ip=%s)", proxy_url, interface, ip)
        return True
    except Exception as e:
        logger.warning(
            "[RouterPreflight] Proxy %s (%s) unreachable (%s); reconnecting %s...",
            proxy_url,
            interface,
            e,
            interface,
        )
        res = reconnect_router_pppoe(interface=interface, disconnect_wait_sec=2.0)
        return bool(res.get("success"))

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    res = reconnect_router_pppoe()
    logger.info("Result: %s", res)
