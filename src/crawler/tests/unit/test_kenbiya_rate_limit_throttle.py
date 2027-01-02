import os
import time
import pytest
import asyncio
from unittest.mock import patch, AsyncMock

from package.api.api import ParseDetailPageAsyncBase
from package.api.adaptive_concurrency import AdaptiveConcurrencyController
from package.parser.kenbiyaParser import KenbiyaParserBase


def test_kenbiya_site_download_delays():
    """ParseDetailPageAsyncBase.SITE_DOWNLOAD_DELAYS に kenbiya が2.0秒以上で登録されていること"""
    assert "kenbiya" in ParseDetailPageAsyncBase.SITE_DOWNLOAD_DELAYS
    assert ParseDetailPageAsyncBase.SITE_DOWNLOAD_DELAYS["kenbiya"] >= 2.0


def test_kenbiya_concurrency_cap():
    """AdaptiveConcurrencyController.SITE_CONCURRENCY_CAPS に kenbiya が1で登録されていること"""
    assert "kenbiya" in AdaptiveConcurrencyController.SITE_CONCURRENCY_CAPS
    assert AdaptiveConcurrencyController.SITE_CONCURRENCY_CAPS["kenbiya"] == 1


@pytest.mark.asyncio
async def test_kenbiya_throttle_before_request_default_enabled(monkeypatch):
    """環境変数なし（ローカル環境）でも _throttle_before_request がスロットルを実行すること"""
    monkeypatch.delenv("K_SERVICE", raising=False)
    monkeypatch.delenv("CLOUD_RUN_JOB", raising=False)
    monkeypatch.delenv("KENBIYA_THROTTLE", raising=False)
    monkeypatch.delenv("KENBIYA_THROTTLE_DISABLED", raising=False)
    monkeypatch.setenv("KENBIYA_MIN_INTERVAL", "0.2")

    # Reset last request time
    KenbiyaParserBase._last_request_time = time.monotonic()

    with patch("asyncio.sleep", new_callable=AsyncMock) as mock_sleep:
        await KenbiyaParserBase._throttle_before_request()
        # sleep should have been called because elapsed < min_interval
        assert mock_sleep.called
        assert mock_sleep.call_args[0][0] > 0


@pytest.mark.asyncio
async def test_kenbiya_throttle_disabled_via_env(monkeypatch):
    """KENBIYA_THROTTLE_DISABLED=true の場合はスロットルをスキップすること"""
    monkeypatch.setenv("KENBIYA_THROTTLE_DISABLED", "true")
    monkeypatch.setenv("KENBIYA_MIN_INTERVAL", "1.0")

    KenbiyaParserBase._last_request_time = time.monotonic()

    with patch("asyncio.sleep", new_callable=AsyncMock) as mock_sleep:
        await KenbiyaParserBase._throttle_before_request()
        assert not mock_sleep.called


@pytest.mark.asyncio
async def test_kenbiya_handle_curl_cffi_response_200():
    from package.parser.kenbiyaParser import KenbiyaMansionParser

    parser = KenbiyaMansionParser()
    res = await parser._handle_curl_cffi_response(200, b"<html>ok</html>", "https://www.kenbiya.com/test")
    assert res == b"<html>ok</html>"


@pytest.mark.asyncio
async def test_kenbiya_handle_curl_cffi_response_404_and_429():
    from unittest.mock import AsyncMock, patch
    from package.parser.kenbiyaParser import KenbiyaMansionParser
    from package.parser.baseParser import ListingEndedException, LoadPropertyPageException

    parser = KenbiyaMansionParser()
    with pytest.raises(ListingEndedException):
        await parser._handle_curl_cffi_response(404, b"", "https://www.kenbiya.com/test")

    with patch("asyncio.sleep", new=AsyncMock()) as mock_sleep:
        res = await parser._handle_curl_cffi_response(429, b"", "https://www.kenbiya.com/test")
        assert res is None
        mock_sleep.assert_awaited_once_with(3)

    with patch("asyncio.sleep", new=AsyncMock()) as mock_sleep_500:
        res_500 = await parser._handle_curl_cffi_response(500, b"", "https://www.kenbiya.com/test")
        assert res_500 is None
        mock_sleep_500.assert_awaited_once_with(3)
    from package.parser.baseParser import ServerBusyException
    with pytest.raises(ServerBusyException):
        await parser._handle_curl_cffi_response(503, b"", "https://www.kenbiya.com/test")


@pytest.mark.asyncio
async def test_kenbiya_throttle_default_interval_is_1s(monkeypatch):
    from unittest.mock import AsyncMock, patch
    from package.parser.kenbiyaParser import KenbiyaMansionParser, KenbiyaParserBase

    monkeypatch.delenv("KENBIYA_MIN_INTERVAL", raising=False)
    monkeypatch.delenv("KENBIYA_THROTTLE_DISABLED", raising=False)
    KenbiyaParserBase._last_request_time = 100.0
    with patch("time.monotonic", return_value=100.0), patch("random.uniform", return_value=0.3), patch(
        "asyncio.sleep", new=AsyncMock()
    ) as mock_sleep:
        await KenbiyaMansionParser._throttle_before_request()
        mock_sleep.assert_awaited_once_with(pytest.approx(6.3))


def test_kenbiya_throttle_works_across_multiple_event_loops(monkeypatch):
    import asyncio
    from package.parser.kenbiyaParser import KenbiyaMansionParser

    monkeypatch.setenv("KENBIYA_MIN_INTERVAL", "0.01")
    monkeypatch.delenv("KENBIYA_THROTTLE_DISABLED", raising=False)
    asyncio.run(KenbiyaMansionParser._throttle_before_request())
    asyncio.run(KenbiyaMansionParser._throttle_before_request())


@pytest.mark.asyncio
async def test_kenbiya_throttle_jitter_range_05_to_15(monkeypatch):
    from unittest.mock import AsyncMock, patch
    from package.parser.kenbiyaParser import KenbiyaMansionParser, KenbiyaParserBase

    monkeypatch.delenv("KENBIYA_MIN_INTERVAL", raising=False)
    monkeypatch.delenv("KENBIYA_THROTTLE_DISABLED", raising=False)
    KenbiyaParserBase._last_request_time = 100.0
    with patch("time.monotonic", return_value=100.0), patch("random.uniform", return_value=1.0) as mock_rand, patch(
        "asyncio.sleep", new=AsyncMock()
    ) as mock_sleep:
        await KenbiyaMansionParser._throttle_before_request()
        mock_rand.assert_called_once_with(1.5, 2.5)
        mock_sleep.assert_awaited_once_with(pytest.approx(7.0))


@pytest.mark.asyncio
async def test_kenbiya_waf_cookie_warmup_skip_and_reset(monkeypatch):
    from unittest.mock import AsyncMock, patch
    from package.parser.kenbiyaParser import KenbiyaMansionParser, KenbiyaParserBase

    KenbiyaParserBase._waf_cookies = {"session": "abc"}
    KenbiyaParserBase._waf_user_agent = "Mozilla/5.0"

    await KenbiyaMansionParser._warmup_waf_cookies()
    assert KenbiyaParserBase._waf_cookies == {"session": "abc"}

    parser = KenbiyaMansionParser()
    with patch("asyncio.sleep", new=AsyncMock()):
        res = await parser._handle_curl_cffi_response(429, b"", "https://www.kenbiya.com/")
    assert res is None
    assert KenbiyaParserBase._waf_cookies == {}


def test_resolve_min_interval_splits_list_and_detail_defaults(monkeypatch):
    monkeypatch.delenv("KENBIYA_LIST_MIN_INTERVAL", raising=False)
    monkeypatch.delenv("KENBIYA_DETAIL_MIN_INTERVAL", raising=False)
    monkeypatch.delenv("KENBIYA_MIN_INTERVAL", raising=False)

    assert KenbiyaParserBase._resolve_min_interval("https://www.kenbiya.com/pp1/s/tokyo/n-2/") == 6.0
    assert (
        KenbiyaParserBase._resolve_min_interval("https://www.kenbiya.com/pp1/s/tokyo/minato-ku/re_12345abc/")
        == 0.8
    )


def test_resolve_min_interval_respects_specific_and_legacy_env(monkeypatch):
    monkeypatch.setenv("KENBIYA_MIN_INTERVAL", "2.5")
    monkeypatch.delenv("KENBIYA_LIST_MIN_INTERVAL", raising=False)
    monkeypatch.delenv("KENBIYA_DETAIL_MIN_INTERVAL", raising=False)

    assert KenbiyaParserBase._resolve_min_interval("https://www.kenbiya.com/pp1/s/tokyo/") == 2.5
    assert KenbiyaParserBase._resolve_min_interval("https://www.kenbiya.com/pp1/s/tokyo/re_999/") == 2.5

    monkeypatch.setenv("KENBIYA_LIST_MIN_INTERVAL", "7.0")
    monkeypatch.setenv("KENBIYA_DETAIL_MIN_INTERVAL", "0.9")
    assert KenbiyaParserBase._resolve_min_interval("https://www.kenbiya.com/pp1/s/tokyo/") == 7.0
    assert KenbiyaParserBase._resolve_min_interval("https://www.kenbiya.com/pp1/s/tokyo/re_999/") == 0.9


def test_kenbiya_start_base_disables_deferred_dispatch_by_default(monkeypatch):
    from package.api.kenbiya import ParseKenbiyaMansionStartAsync

    monkeypatch.delenv("KENBIYA_DEFER_DETAIL_DISPATCH", raising=False)
    start = ParseKenbiyaMansionStartAsync.__new__(ParseKenbiyaMansionStartAsync)
    assert start._defer_detail_dispatch_until_list_complete() is False

    monkeypatch.setenv("KENBIYA_DEFER_DETAIL_DISPATCH", "true")
    assert start._defer_detail_dispatch_until_list_complete() is True


def test_release_kenbiya_pppoe_if_last_process():
    from unittest.mock import patch
    import main as crawler_main

    # Non-kenbiya should do nothing
    with patch("package.utils.router_controller.ensure_router_pppoe_disconnected") as disc_mock:
        assert crawler_main._release_kenbiya_pppoe_if_last_process("sumifu") is False
        disc_mock.assert_not_called()

    # Another kenbiya process running -> do not disconnect
    with patch.object(crawler_main, "_has_other_kenbiya_processes", return_value=True), patch(
        "package.utils.router_controller.ensure_router_pppoe_disconnected"
    ) as disc_mock:
        assert crawler_main._release_kenbiya_pppoe_if_last_process("kenbiya") is False
        disc_mock.assert_not_called()

    # No other kenbiya process running -> disconnect wan_pppoe
    with patch.object(crawler_main, "_has_other_kenbiya_processes", return_value=False), patch(
        "package.utils.router_controller.ensure_router_pppoe_disconnected"
    ) as disc_mock:
        assert crawler_main._release_kenbiya_pppoe_if_last_process("kenbiya") is True
        disc_mock.assert_called_once()


def test_sync_ip_rotation_invalidates_stale_waf_cookies():
    KenbiyaParserBase._waf_cookies = {"cf_clearance": "old-ip-cookie"}
    KenbiyaParserBase._waf_cookies_fetched_at = 999.0
    initial_version = KenbiyaParserBase._waf_cookie_version
    KenbiyaParserBase._last_seen_ip_rotated_at = 1000.0

    # Same timestamp -> keep cookies and version
    assert KenbiyaParserBase._sync_ip_rotation_cookie_invalidation({"ip_rotated_at": 1000.0}) is False
    assert KenbiyaParserBase._waf_cookies == {"cf_clearance": "old-ip-cookie"}
    assert KenbiyaParserBase._waf_cookie_version == initial_version

    # Newer IP rotation timestamp from another process -> invalidate cookies & bump version
    assert KenbiyaParserBase._sync_ip_rotation_cookie_invalidation({"ip_rotated_at": 2000.0}) is True
    assert KenbiyaParserBase._waf_cookies == {}
    assert KenbiyaParserBase._waf_cookies_fetched_at == 0.0
    assert KenbiyaParserBase._waf_cookie_version == initial_version + 1
    assert KenbiyaParserBase._last_seen_ip_rotated_at == 2000.0


def test_stale_tokyo_fallback_skips_redundant_pppoe_rotation_on_final_attempt():
    import asyncio
    from unittest.mock import AsyncMock, patch

    from package.parser.kenbiyaParser import KenbiyaMansionParser

    parser = KenbiyaMansionParser.__new__(KenbiyaMansionParser)
    with patch.object(
        KenbiyaParserBase, "_handle_503_with_pppoe_recovery", new_callable=AsyncMock
    ) as recovery_mock:
        asyncio.run(
            parser._handle_stale_tokyo_fallback(
                "https://www.kenbiya.com/pp1/s/tokyo/n-2/", attempt=1, is_last_attempt=False
            )
        )
        assert recovery_mock.await_count == 1

        asyncio.run(
            parser._handle_stale_tokyo_fallback(
                "https://www.kenbiya.com/pp1/s/tokyo/n-2/", attempt=3, is_last_attempt=True
            )
        )
        assert recovery_mock.await_count == 1


def test_sleep_recovery_resume_jitter_respects_env(monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock, patch

    monkeypatch.setenv("KENBIYA_RECOVERY_RESUME_JITTER_MAX", "0")
    with patch("asyncio.sleep", new_callable=AsyncMock) as sleep_mock:
        asyncio.run(KenbiyaParserBase._sleep_recovery_resume_jitter("https://www.kenbiya.com/pp1/s/tokyo/n-2/"))
        sleep_mock.assert_not_awaited()

    monkeypatch.setenv("KENBIYA_RECOVERY_RESUME_JITTER_MAX", "30")
    with patch("asyncio.sleep", new_callable=AsyncMock) as sleep_mock:
        asyncio.run(KenbiyaParserBase._sleep_recovery_resume_jitter("https://www.kenbiya.com/pp1/s/tokyo/n-2/"))
        sleep_mock.assert_awaited_once()
        delay = sleep_mock.await_args.args[0]
        assert 0.0 <= delay <= 30.0


def test_resolve_detail_proxy_url_isolates_detail_from_list(monkeypatch):
    monkeypatch.setenv("KENBIYA_DETAIL_PROXY", "http://192.168.8.1:8882")
    assert KenbiyaParserBase._resolve_detail_proxy_url("https://www.kenbiya.com/pp1/s/tokyo/n-2/") is None
    assert (
        KenbiyaParserBase._resolve_detail_proxy_url("https://www.kenbiya.com/pp1/s/tokyo/minato-ku/re_12345abc/")
        == "http://192.168.8.1:8882"
    )
    monkeypatch.delenv("KENBIYA_DETAIL_PROXY", raising=False)
    assert (
        KenbiyaParserBase._resolve_detail_proxy_url("https://www.kenbiya.com/pp1/s/tokyo/minato-ku/re_12345abc/")
        is None
    )


def test_resolve_list_proxy_url_and_pppoe_interface_constants(monkeypatch):
    from package.utils.router_controller import PPPOE_DETAIL_INTERFACE, PPPOE_LIST_INTERFACE

    assert PPPOE_LIST_INTERFACE == "wan_pp2"
    assert PPPOE_DETAIL_INTERFACE == "wan_pp1"

    monkeypatch.setenv("KENBIYA_LIST_PROXY", "http://192.168.8.1:8881")
    assert KenbiyaParserBase._resolve_list_proxy_url("https://www.kenbiya.com/pp1/s/tokyo/n-2/") == "http://192.168.8.1:8881"
    assert KenbiyaParserBase._resolve_list_proxy_url("https://www.kenbiya.com/pp1/s/tokyo/re_123/") is None

    monkeypatch.setenv("KENBIYA_DETAIL_PROXY", "http://192.168.8.1:8882")
    list_state = KenbiyaParserBase._get_state_path_for_url("https://www.kenbiya.com/pp1/s/tokyo/n-2/")
    detail_state = KenbiyaParserBase._get_state_path_for_url("https://www.kenbiya.com/pp1/s/tokyo/re_123/")
    assert list_state != detail_state
    assert detail_state.endswith("_detail.json")


def test_ensure_proxy_pppoe_up_reconnects_only_when_unreachable():
    from unittest.mock import MagicMock, patch
    from package.utils.router_controller import ensure_proxy_pppoe_up

    mock_resp = MagicMock()
    mock_resp.__enter__.return_value.read.return_value = b"1.2.3.4"
    mock_opener = MagicMock()
    mock_opener.open.return_value = mock_resp

    # Reachable -> should not call reconnect_router_pppoe
    with patch("urllib.request.build_opener", return_value=mock_opener), patch(
        "package.utils.router_controller.reconnect_router_pppoe"
    ) as reconnect_mock:
        assert ensure_proxy_pppoe_up("http://192.168.8.1:8881", "wan_pp1") is True
        reconnect_mock.assert_not_called()

    # Unreachable -> should call reconnect_router_pppoe(interface="wan_pp1")
    mock_opener.open.side_effect = OSError("connection refused")
    with patch("urllib.request.build_opener", return_value=mock_opener), patch(
        "package.utils.router_controller.reconnect_router_pppoe",
        return_value={"success": True},
    ) as reconnect_mock:
        assert ensure_proxy_pppoe_up("http://192.168.8.1:8881", "wan_pp1") is True
        reconnect_mock.assert_called_once_with(interface="wan_pp1", disconnect_wait_sec=2.0)


def test_ensure_kenbiya_proxies_ready_checks_configured_proxies(monkeypatch):
    from unittest.mock import patch
    import main as crawler_main

    monkeypatch.setenv("GL_ROUTER_PASSWORD", "dummy")
    monkeypatch.setenv("KENBIYA_LIST_PROXY", "http://192.168.8.1:8882")
    monkeypatch.setenv("KENBIYA_DETAIL_PROXY", "http://192.168.8.1:8881")
    monkeypatch.setenv("GL_ROUTER_LIST_INTERFACE", "wan_pp2")
    monkeypatch.setenv("GL_ROUTER_DETAIL_INTERFACE", "wan_pp1")

    with patch("package.utils.router_controller.ensure_proxy_pppoe_up", return_value=True) as up_mock:
        crawler_main._ensure_kenbiya_proxies_ready("sumifu")
        up_mock.assert_not_called()

        crawler_main._ensure_kenbiya_proxies_ready("kenbiya")
        assert up_mock.call_count == 2
        up_mock.assert_any_call("http://192.168.8.1:8882", "wan_pp2")
        up_mock.assert_any_call("http://192.168.8.1:8881", "wan_pp1")


def test_resolve_pppoe_rotate_wait_sec_splits_list_and_detail(monkeypatch):
    monkeypatch.setenv("KENBIYA_LIST_PPPOE_ROTATE_WAIT_SEC", "15")
    monkeypatch.setenv("KENBIYA_DETAIL_PPPOE_ROTATE_WAIT_SEC", "600")
    assert KenbiyaParserBase._resolve_pppoe_rotate_wait_sec("https://www.kenbiya.com/pp1/s/tokyo/n-2/") == 15.0
    assert KenbiyaParserBase._resolve_pppoe_rotate_wait_sec("https://www.kenbiya.com/pp1/s/tokyo/re_123/") == 600.0

    monkeypatch.delenv("KENBIYA_LIST_PPPOE_ROTATE_WAIT_SEC", raising=False)
    monkeypatch.setenv("KENBIYA_PPPOE_ROTATE_WAIT_SEC", "120")
    assert KenbiyaParserBase._resolve_pppoe_rotate_wait_sec("https://www.kenbiya.com/pp1/s/tokyo/n-2/") == 120.0


def test_handle_transport_error_applies_grace_period_for_proxy_errors():
    import asyncio
    from unittest.mock import AsyncMock, patch
    from package.parser.kenbiyaParser import KenbiyaMansionParser

    parser = KenbiyaMansionParser.__new__(KenbiyaMansionParser)
    parser.consecutive_timeouts = 0
    proxy_exc = OSError("curl: (7) Failed to connect to www.kenbiya.com:443 over proxy 192.168.8.1")
    timeout_exc = OSError("curl: (28) Operation timed out after 15003 milliseconds with 0 bytes received")

    with patch.object(KenbiyaMansionParser, "get_active_rotation_remaining_seconds", return_value=0.0), patch.object(
        KenbiyaMansionParser, "_handle_503_with_pppoe_recovery", new_callable=AsyncMock, return_value=False
    ) as recovery_mock, patch(
        "asyncio.sleep", new_callable=AsyncMock
    ) as sleep_mock:
        for exc in (proxy_exc, timeout_exc, timeout_exc):
            asyncio.run(parser._handle_transport_error(exc, "https://www.kenbiya.com/pp1/s/tokyo/n-2/", 3))
        assert parser.consecutive_timeouts == 3
        assert recovery_mock.await_count == 2
        assert sleep_mock.await_count == 3
        assert sleep_mock.await_args.args[0] == 10.0

    parser.consecutive_timeouts = 1
    with patch.object(KenbiyaMansionParser, "get_active_rotation_remaining_seconds", return_value=0.0), patch.object(
        KenbiyaMansionParser, "_handle_503_with_pppoe_recovery", new_callable=AsyncMock, return_value=True
    ) as recovery_mock, patch(
        "asyncio.sleep", new_callable=AsyncMock
    ) as sleep_mock:
        asyncio.run(parser._handle_transport_error(timeout_exc, "https://www.kenbiya.com/pp1/s/tokyo/n-2/", 3))
        assert recovery_mock.await_count == 1
        assert sleep_mock.await_count == 0


def test_is_wait_timeout_exceeded_suppresses_drain_timeout_during_pppoe_rotation():
    from unittest.mock import patch
    from package.api import api as crawler_api

    with patch.object(crawler_api, "_is_kenbiya_pppoe_rotation_active", return_value=True):
        assert crawler_api._is_wait_timeout_exceeded(100.0, 350.0, 43200.0, 300.0) is False
        assert crawler_api._is_wait_timeout_exceeded(43201.0, 350.0, 43200.0, 300.0) is True

    with patch.object(crawler_api, "_is_kenbiya_pppoe_rotation_active", return_value=False):
        assert crawler_api._is_wait_timeout_exceeded(100.0, 350.0, 43200.0, 300.0) is True


def test_is_pppoe_rotation_active_detects_detail_interface_rotation():
    from unittest.mock import patch
    from package.api import api as crawler_api
    from package.parser.kenbiyaParser import KenbiyaParserBase

    def _fake_remaining(url: str = "") -> float:
        return 580.0 if "/re_" in url else 0.0

    with patch.object(KenbiyaParserBase, "get_active_rotation_remaining_seconds", side_effect=_fake_remaining):
        assert crawler_api._is_pppoe_rotation_active() is True


def test_resolve_kenbiya_route_switches_detail_to_wan_pp2_when_no_list_active(monkeypatch, tmp_path):
    from package.utils import kenbiya_config as kc

    monkeypatch.setenv("KENBIYA_LIST_PROXY", "http://192.168.8.1:8882")
    monkeypatch.setenv("KENBIYA_DETAIL_PROXY", "http://192.168.8.1:8881")
    monkeypatch.setenv("GL_ROUTER_LIST_INTERFACE", "wan_pp2")
    monkeypatch.setenv("GL_ROUTER_DETAIL_INTERFACE", "wan_pp1")
    monkeypatch.setenv("KENBIYA_LIST_PPPOE_ROTATE_WAIT_SEC", "15")
    monkeypatch.setenv("KENBIYA_DETAIL_PPPOE_ROTATE_WAIT_SEC", "600")
    monkeypatch.setattr(kc, "_LIST_ACTIVE_MARKER_DIR", tmp_path)

    detail_url = "https://www.kenbiya.com/pp1/s/tokyo/re_12345/"

    # While a list crawl is active, detail uses wan_pp1 (600s)
    kc.register_list_crawl_active()
    try:
        assert kc.is_any_list_crawl_active() is True
        route_during_list = kc.resolve_kenbiya_route_for_url(detail_url)
        assert route_during_list.proxy_url == "http://192.168.8.1:8881"
        assert route_during_list.interface == "wan_pp1"
        assert route_during_list.rotate_wait_sec == 600.0
    finally:
        kc.unregister_list_crawl_active()

    # After all list crawls finish, detail fails over to wan_pp2 (15s)
    assert kc.is_any_list_crawl_active() is False
    route_after_list = kc.resolve_kenbiya_route_for_url(detail_url)
    assert route_after_list.proxy_url == "http://192.168.8.1:8882"
    assert route_after_list.interface == "wan_pp2"
    assert route_after_list.rotate_wait_sec == 15.0


def test_is_any_list_crawl_active_cleans_stale_reused_pid_markers(monkeypatch, tmp_path):
    """Issue #2384: Non-python or mismatched create_time markers must be treated as stale."""
    import json
    from package.utils import kenbiya_config as kc

    monkeypatch.setattr(kc, "_LIST_ACTIVE_MARKER_DIR", tmp_path)
    monkeypatch.setattr(kc, "_is_pid_alive", lambda pid: True)

    # Case 1: Legacy plain-PID marker whose PID was reused by a non-python process (e.g. Antigravity.exe)
    non_py_marker = tmp_path / f"{kc._LIST_ACTIVE_MARKER_PREFIX}988.marker"
    non_py_marker.write_text("988", encoding="utf-8")
    monkeypatch.setattr(kc, "_get_process_identity", lambda pid: ("antigravity.exe", 1700000000.0))

    assert kc.is_any_list_crawl_active() is False
    assert not non_py_marker.exists()

    # Case 2: JSON marker whose PID was reused by another python process with a different create_time
    reused_py_marker = tmp_path / f"{kc._LIST_ACTIVE_MARKER_PREFIX}1234.marker"
    reused_py_marker.write_text(
        json.dumps({"pid": 1234, "name": "python.exe", "create_time": 1700000000.0}),
        encoding="utf-8",
    )
    monkeypatch.setattr(kc, "_get_process_identity", lambda pid: ("python.exe", 1700009999.0))

    assert kc.is_any_list_crawl_active() is False
    assert not reused_py_marker.exists()

    # Case 3: Matching python process & create_time stays active
    valid_marker = tmp_path / f"{kc._LIST_ACTIVE_MARKER_PREFIX}5678.marker"
    valid_marker.write_text(
        json.dumps({"pid": 5678, "name": "python.exe", "create_time": 1700009999.0}),
        encoding="utf-8",
    )
    assert kc.is_any_list_crawl_active() is True
    assert valid_marker.exists()


def test_is_pid_alive_does_not_call_os_kill_on_windows(monkeypatch):
    import os
    from unittest.mock import patch
    from package.utils import kenbiya_config as kc

    if os.name != "nt":
        return

    with patch("os.kill", side_effect=AssertionError("os.kill must not be called on Windows")):
        assert kc._is_pid_alive(os.getpid()) is True
        assert kc._is_pid_alive(99999999) is False


@pytest.mark.asyncio
async def test_handle_curl_cffi_response_retries_500_502_504_without_server_busy():
    from unittest.mock import AsyncMock, patch
    from package.parser.kenbiyaParser import KenbiyaMansionParser

    parser = KenbiyaMansionParser()
    url = "https://www.kenbiya.com/pp1/s/tokyo/re_12345/"
    with patch("package.parser.kenbiyaParser.asyncio.sleep", new_callable=AsyncMock) as sleep_mock:
        for code in (500, 502, 504):
            res = await parser._handle_curl_cffi_response(code, b"", url, attempt=0)
            assert res is None
        assert sleep_mock.await_count == 3


def test_check_wait_results_does_not_raise_timeout_when_server_busy_abort_set():
    from unittest.mock import MagicMock
    from package.api import api as crawler_api

    fake_future = MagicMock()
    fake_future.done.return_value = False
    crawler_api._server_busy_abort_event.set()
    with crawler_api._active_threads_lock:
        crawler_api._active_fire_and_forget_futures.add(fake_future)
    try:
        # Must not raise TimeoutError when _server_busy_abort_event is set
        crawler_api._check_wait_results(43200.0, crawler_api.threading.current_thread())
    finally:
        crawler_api._server_busy_abort_event.clear()
        with crawler_api._active_threads_lock:
            crawler_api._active_fire_and_forget_futures.discard(fake_future)


def test_kenbiya_config_centralized_defaults_and_resolvers(monkeypatch):
    from package.utils import kenbiya_config as kc

    for key in (
        "GL_ROUTER_LIST_INTERFACE",
        "GL_ROUTER_DETAIL_INTERFACE",
        "KENBIYA_LIST_PROXY",
        "KENBIYA_DETAIL_PROXY",
        "KENBIYA_LIST_PPPOE_ROTATE_WAIT_SEC",
        "KENBIYA_DETAIL_PPPOE_ROTATE_WAIT_SEC",
        "KENBIYA_PPPOE_ROTATE_WAIT_SEC",
    ):
        monkeypatch.delenv(key, raising=False)

    assert kc.get_list_pppoe_interface() == "wan_pp2"
    assert kc.get_detail_pppoe_interface() == "wan_pp1"
    assert kc.get_all_pppoe_interfaces() == ["wan_pp2", "wan_pp1"]
    assert kc.is_kenbiya_detail_url("https://www.kenbiya.com/pp1/s/tokyo/re_12345/") is True
    assert kc.is_kenbiya_detail_url("https://www.kenbiya.com/pp1/s/tokyo/n-2/") is False
    assert kc.resolve_pppoe_rotate_wait_sec("https://www.kenbiya.com/pp1/s/tokyo/n-2/") == 600.0

    monkeypatch.setenv("KENBIYA_LIST_PROXY", "http://192.168.8.1:8882")
    monkeypatch.setenv("KENBIYA_DETAIL_PROXY", "http://192.168.8.1:8881")
    assert kc.get_proxy_interface_pairs() == [
        ("http://192.168.8.1:8882", "wan_pp2"),
        ("http://192.168.8.1:8881", "wan_pp1"),
    ]


def test_rotate_pppoe_ip_uses_url_specific_interface(monkeypatch, tmp_path):
    """詳細URLの503ローテーションでは詳細IF(wan_pp1)、一覧URLでは一覧IF(wan_pp2)が操作されることを検証"""
    from unittest.mock import MagicMock, patch
    from package.parser.kenbiyaParser import KenbiyaMansionParser

    monkeypatch.setenv("KENBIYA_LIST_PROXY", "http://192.168.8.1:8882")
    monkeypatch.setenv("KENBIYA_DETAIL_PROXY", "http://192.168.8.1:8881")
    monkeypatch.delenv("GL_ROUTER_LIST_INTERFACE", raising=False)
    monkeypatch.delenv("GL_ROUTER_DETAIL_INTERFACE", raising=False)

    state_file = str(tmp_path / "kenbiya_state.json")
    lock_file = f"{state_file}.lock"

    disconnect_mock = MagicMock()
    reconnect_mock = MagicMock()
    ip_mock = MagicMock(side_effect=["1.1.1.1", "2.2.2.2", "3.3.3.3", "4.4.4.4"])
    tunnel_mock = MagicMock()

    with patch("package.api.kenbiya.disconnect_wan_pppoe", disconnect_mock), patch(
        "package.api.kenbiya.reconnect_wan_pppoe", reconnect_mock
    ), patch("package.api.kenbiya._get_wan_pppoe_ip", ip_mock), patch(
        "package.api.kenbiya._ensure_proxysql_tunnel_ready", tunnel_mock
    ):
        asyncio.run(
            KenbiyaMansionParser._rotate_pppoe_ip(
                "https://www.kenbiya.com/pp8/s/tokyo/adachi-ku/re_4868618t1b/",
                0.0,
                state_file,
                lock_file,
            )
        )
        disconnect_mock.assert_called_with(interface="wan_pp1")
        reconnect_mock.assert_called_with(interface="wan_pp1")

        asyncio.run(
            KenbiyaMansionParser._rotate_pppoe_ip(
                "https://www.kenbiya.com/pp1/s/tokyo/n-101/",
                0.0,
                state_file,
                lock_file,
            )
        )
        disconnect_mock.assert_called_with(interface="wan_pp2")
        reconnect_mock.assert_called_with(interface="wan_pp2")


def test_detail_cffi_session_resets_on_waf_cookie_version_change():
    """IPローテーションによる _waf_cookie_version 更新時に詳細用 curl_cffi セッションが破棄・再作成されることを検証"""
    import sys
    import types
    from unittest.mock import AsyncMock, MagicMock, patch
    from package.parser.kenbiyaParser import KenbiyaMansionParser, KenbiyaParserBase

    parser = KenbiyaMansionParser()
    created_sessions = []

    def fake_async_session(impersonate=None):
        sess = MagicMock()
        sess.close = AsyncMock()
        sess.cookies = {}
        sess.impersonate = impersonate
        created_sessions.append(sess)
        return sess

    fake_requests_mod = types.ModuleType("curl_cffi.requests")
    fake_requests_mod.AsyncSession = fake_async_session
    fake_curl_cffi_mod = types.ModuleType("curl_cffi")
    fake_curl_cffi_mod.requests = fake_requests_mod

    async def _run():
        KenbiyaParserBase._detail_waf_cookies = {"aws-waf-token": "tok-1"}
        try:
            with patch.dict(
                sys.modules,
                {"curl_cffi": fake_curl_cffi_mod, "curl_cffi.requests": fake_requests_mod},
            ):
                s1 = await parser._get_or_create_detail_cffi_session(
                    "chrome131", proxy_url="http://192.168.8.1:8881"
                )
                s2 = await parser._get_or_create_detail_cffi_session(
                    "chrome131", proxy_url="http://192.168.8.1:8881"
                )
                assert s1 is s2
                assert len(created_sessions) == 1
                assert s1.cookies == {"aws-waf-token": "tok-1"}

                # IPローテーション相当: 全プロセス共通の _invalidate_waf_cookies() で一覧・詳細両方のCookie破棄＆バージョン更新
                KenbiyaParserBase._invalidate_waf_cookies()
                assert KenbiyaParserBase._detail_waf_cookies == {}

                KenbiyaParserBase._detail_waf_cookies = {"aws-waf-token": "tok-2"}
                s3 = await parser._get_or_create_detail_cffi_session(
                    "chrome131", proxy_url="http://192.168.8.1:8882"
                )
                assert s3 is not s1
                assert len(created_sessions) == 2
                s1.close.assert_awaited_once()
                assert s3.cookies == {"aws-waf-token": "tok-2"}
        finally:
            KenbiyaParserBase._detail_waf_cookies = {}

    asyncio.run(_run())


@pytest.mark.asyncio
async def test_rotate_pppoe_ip_skips_recently_banned_ip(tmp_path, monkeypatch):
    import time
    from unittest.mock import AsyncMock, MagicMock, patch
    from package.api import kenbiya as kenbiya_api
    from package.parser.kenbiyaParser import KenbiyaParserBase

    state_file = tmp_path / "kenbiya_banned_state.json"
    lock_file = f"{state_file}.lock"
    monkeypatch.setenv("KENBIYA_BANNED_IP_TTL_SEC", "14400")
    KenbiyaParserBase._write_shared_state(
        str(state_file),
        {
            "last_request_time": 0.0,
            "circuit_open_until": 0.0,
            "rotating_until": 0.0,
            "cooldown_window_start": 0.0,
            "request_timestamps": [],
            "total_requests": 0,
            "banned_ips": {"2.2.2.2": time.time() - 60.0},
        },
    )

    ips = iter(["1.1.1.1", "2.2.2.2", "3.3.3.3"])
    disconnect_mock = MagicMock()
    reconnect_mock = MagicMock()
    with (
        patch.object(kenbiya_api, "_get_wan_pppoe_ip", side_effect=lambda *a, **kw: next(ips)),
        patch.object(kenbiya_api, "disconnect_wan_pppoe", disconnect_mock),
        patch.object(kenbiya_api, "reconnect_wan_pppoe", reconnect_mock),
        patch.object(kenbiya_api, "_ensure_proxysql_tunnel_ready", return_value=True),
        patch("package.parser.kenbiyaParser.asyncio.sleep", new_callable=AsyncMock),
    ):
        await KenbiyaParserBase._rotate_pppoe_ip(
            "https://www.kenbiya.com/pp1/s/tokyo/",
            1.0,
            str(state_file),
            lock_file,
            interface="wan_pp2",
        )

    assert disconnect_mock.call_count == 2
    assert reconnect_mock.call_count == 2
    saved = KenbiyaParserBase._read_shared_state(str(state_file))
    assert "1.1.1.1" in saved["banned_ips"]
    assert "2.2.2.2" in saved["banned_ips"]
    assert "3.3.3.3" not in saved["banned_ips"]


@pytest.mark.asyncio
async def test_rotate_pppoe_ip_allows_expired_banned_ip(tmp_path, monkeypatch):
    import time
    from unittest.mock import AsyncMock, MagicMock, patch
    from package.api import kenbiya as kenbiya_api
    from package.parser.kenbiyaParser import KenbiyaParserBase

    state_file = tmp_path / "kenbiya_banned_expired.json"
    lock_file = f"{state_file}.lock"
    monkeypatch.setenv("KENBIYA_BANNED_IP_TTL_SEC", "300")
    KenbiyaParserBase._write_shared_state(
        str(state_file),
        {
            "last_request_time": 0.0,
            "circuit_open_until": 0.0,
            "rotating_until": 0.0,
            "cooldown_window_start": 0.0,
            "request_timestamps": [],
            "total_requests": 0,
            "banned_ips": {"2.2.2.2": time.time() - 600.0},
        },
    )

    ips = iter(["1.1.1.1", "2.2.2.2"])
    disconnect_mock = MagicMock()
    reconnect_mock = MagicMock()
    with (
        patch.object(kenbiya_api, "_get_wan_pppoe_ip", side_effect=lambda *a, **kw: next(ips)),
        patch.object(kenbiya_api, "disconnect_wan_pppoe", disconnect_mock),
        patch.object(kenbiya_api, "reconnect_wan_pppoe", reconnect_mock),
        patch.object(kenbiya_api, "_ensure_proxysql_tunnel_ready", return_value=True),
        patch("package.parser.kenbiyaParser.asyncio.sleep", new_callable=AsyncMock),
    ):
        await KenbiyaParserBase._rotate_pppoe_ip(
            "https://www.kenbiya.com/pp1/s/tokyo/",
            1.0,
            str(state_file),
            lock_file,
            interface="wan_pp2",
        )

    assert disconnect_mock.call_count == 1
    assert reconnect_mock.call_count == 1
    saved = KenbiyaParserBase._read_shared_state(str(state_file))
    assert "1.1.1.1" in saved["banned_ips"]
    assert "2.2.2.2" not in saved["banned_ips"]


@pytest.mark.asyncio
async def test_get_content_exceeded_max_retries_includes_last_status(monkeypatch):
    from unittest.mock import AsyncMock, patch
    import aiohttp
    from package.parser.baseParser import LoadPropertyPageException
    from package.parser.kenbiyaParser import KenbiyaMansionParser

    monkeypatch.setenv("KENBIYA_USE_CURL_CFFI", "true")
    monkeypatch.setenv("KENBIYA_THROTTLE_DISABLED", "true")
    parser = KenbiyaMansionParser()
    url = "https://www.kenbiya.com/pp1/s/tokyo/re_12345/"

    async with aiohttp.ClientSession() as session:
        with (
            patch.object(parser, "_get_with_curl_cffi", new_callable=AsyncMock, return_value=(503, b"Server is busy.")),
            patch.object(parser, "_handle_curl_cffi_response", new_callable=AsyncMock, return_value=None),
            patch("package.parser.kenbiyaParser.asyncio.sleep", new_callable=AsyncMock),
        ):
            with pytest.raises(LoadPropertyPageException, match=r"last_status=503"):
                await parser._getContent(session, url)
