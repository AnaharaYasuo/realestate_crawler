import asyncio
import sys
import types
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from package.parser.baseParser import ServerBusyException
from package.parser.kenbiyaParser import KenbiyaMansionParser, KenbiyaParserBase
from package.utils import playwright_utils, resource_limiter


def test_detect_memory_headroom_uses_min_of_windows_phys_and_commit():
    """Windows では物理空きメモリとコミット(ページファイル)残量の小さい方を返すこと。"""
    with (
        patch.object(resource_limiter, "_read_cgroup_limit_mb", return_value=None),
        patch.object(resource_limiter, "_read_proc_meminfo_mb", return_value=None),
        patch.object(resource_limiter, "_read_windows_memory_details_mb", return_value=(4200, 900)),
    ):
        assert resource_limiter.detect_memory_headroom_mb() == 900


def test_compute_dynamic_playwright_slots_scales_and_pauses():
    """メモリ余裕・1ブラウザ見積もり・外部稼働数から起動可能数を動的算出すること。"""
    # Below reserve (1024MB) -> 0 (pause)
    assert resource_limiter.compute_dynamic_playwright_slots(
        4, avail_mb=900, reserve_mb=1024, mb_per_browser=512
    ) == 0
    # Just above reserve (1400MB -> 376MB headroom) -> 1
    assert resource_limiter.compute_dynamic_playwright_slots(
        4, avail_mb=1400, reserve_mb=1024, mb_per_browser=512
    ) == 1
    # 2100MB -> 1076MB above reserve -> 2
    assert resource_limiter.compute_dynamic_playwright_slots(
        4, avail_mb=2100, reserve_mb=1024, mb_per_browser=512
    ) == 2
    # High memory -> capped by requested_max (4)
    assert resource_limiter.compute_dynamic_playwright_slots(
        4, avail_mb=8000, reserve_mb=1024, mb_per_browser=512
    ) == 4
    # Respects global_max_slots minus external running browsers
    assert resource_limiter.compute_dynamic_playwright_slots(
        4,
        avail_mb=8000,
        reserve_mb=1024,
        mb_per_browser=512,
        global_max_slots=3,
        active_external_browsers=2,
    ) == 1
    assert resource_limiter.compute_dynamic_playwright_slots(
        4,
        avail_mb=8000,
        reserve_mb=1024,
        mb_per_browser=512,
        global_max_slots=2,
        active_external_browsers=2,
    ) == 0


@pytest.mark.asyncio
async def test_dynamic_playwright_slot_gate_throttles_relaxes_and_prevents_oom():
    """縮小は即時、緩和はクールダウン毎+1、危険域継続時は OOM 防止例外で安全中断すること。"""
    now_ref = {"t": 100.0}
    mem_ref = {"mb": 400.0}

    gate = playwright_utils.DynamicPlaywrightSlotGate(
        max_slots=3,
        reserve_mb=1024.0,
        mb_per_browser=512.0,
        hard_floor_mb=512.0,
        poll_interval_sec=0.01,
        pause_max_wait_sec=0.05,
        relax_cooldown_sec=30.0,
        memory_reader=lambda: mem_ref["mb"],
        clock=lambda: now_ref["t"],
    )

    # Start in critical memory -> 0
    assert gate.evaluate_limit(400.0, now=100.0) == 0
    # Memory recovers -> stays 0 before cooldown, then +1 per cooldown
    assert gate.evaluate_limit(3500.0, now=110.0) == 0
    assert gate.evaluate_limit(3500.0, now=130.0) == 1
    assert gate.evaluate_limit(3500.0, now=160.0) == 2
    assert gate.evaluate_limit(3500.0, now=190.0) == 3
    # Sudden memory drop -> immediate throttle down to 0
    assert gate.evaluate_limit(400.0, now=191.0) == 0

    # Persistent critical memory below hard_floor_mb raises PlaywrightMemoryExhaustedError
    real_gate = playwright_utils.DynamicPlaywrightSlotGate(
        max_slots=2,
        reserve_mb=1024.0,
        mb_per_browser=512.0,
        hard_floor_mb=512.0,
        poll_interval_sec=0.01,
        pause_max_wait_sec=0.03,
        memory_reader=lambda: 300.0,
    )
    with pytest.raises(playwright_utils.PlaywrightMemoryExhaustedError):
        async with real_gate:
            pass
    assert real_gate.active_slots == 0


@pytest.mark.asyncio
async def test_managed_playwright_browser_reaps_leftover_child_pids():
    """browser.close 後に残存した子プロセス PID を確実に強制回収すること。"""
    browser = AsyncMock()
    pw = MagicMock()
    pw.chromium.launch = AsyncMock(return_value=browser)

    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=pw)
    cm.__aexit__ = AsyncMock(return_value=None)

    gate = playwright_utils.DynamicPlaywrightSlotGate(
        max_slots=2,
        memory_reader=lambda: 4096.0,
    )

    # Snapshot sequence: before launch -> after launch -> in finally before close -> after close still alive
    pid_snapshots = iter([set(), {4242, 4243}, {4242, 4243}, {4243}])
    reaped = []

    def fake_terminate(pids, **_kwargs):
        reaped.append(set(pids))
        return len(pids)

    with (
        patch("playwright.async_api.async_playwright", return_value=cm),
        patch.object(playwright_utils, "snapshot_child_playwright_pids", side_effect=lambda: next(pid_snapshots)),
        patch.object(playwright_utils, "terminate_playwright_pids", side_effect=fake_terminate),
    ):
        async with playwright_utils.managed_playwright_browser(
            launch_kwargs={"headless": True},
            gate=gate,
        ) as b:
            assert b is browser
            assert gate.active_slots == 1

    assert gate.active_slots == 0
    browser.close.assert_awaited_once()
    cm.__aexit__.assert_awaited_once()
    assert reaped == [{4243}]


@pytest.mark.asyncio
async def test_kenbiya_warmup_deduplicates_concurrent_browser_launches(monkeypatch):
    """並列ワーカーが同時に _warmup_detail_waf_cookies を呼んでもブラウザ起動は 1 回だけであること。"""
    KenbiyaParserBase._detail_waf_cookies = {}
    KenbiyaParserBase._detail_waf_cookies_fetched_at = 0.0
    KenbiyaParserBase._detail_waf_proxy_url = None
    KenbiyaParserBase._waf_warmup_locks = {}

    launch_count = 0

    async def fake_fetch(cls, proxy_url=None):
        nonlocal launch_count
        launch_count += 1
        await asyncio.sleep(0.05)
        return {"aws-waf-token": f"tok-{launch_count}"}, "Mozilla/5.0 LockTest"

    monkeypatch.setattr(KenbiyaParserBase, "_fetch_chrome_waf_cookies", classmethod(fake_fetch))

    try:
        await asyncio.gather(
            KenbiyaParserBase._warmup_detail_waf_cookies(proxy_url="http://192.168.8.1:8882"),
            KenbiyaParserBase._warmup_detail_waf_cookies(proxy_url="http://192.168.8.1:8882"),
            KenbiyaParserBase._warmup_detail_waf_cookies(proxy_url="http://192.168.8.1:8882"),
            KenbiyaParserBase._warmup_detail_waf_cookies(proxy_url="http://192.168.8.1:8882"),
        )
        assert launch_count == 1
        assert KenbiyaParserBase._detail_waf_cookies == {"aws-waf-token": "tok-1"}
    finally:
        KenbiyaParserBase._detail_waf_cookies = {}
        KenbiyaParserBase._detail_waf_cookies_fetched_at = 0.0
        KenbiyaParserBase._detail_waf_proxy_url = None


@pytest.mark.asyncio
async def test_kenbiya_fetch_with_playwright_converts_memory_exhaustion_to_server_busy(monkeypatch):
    """メモリ危険域での Playwright 起動中断が ServerBusyException に変換されること。"""
    gate = playwright_utils.DynamicPlaywrightSlotGate(
        max_slots=1,
        reserve_mb=1024.0,
        hard_floor_mb=512.0,
        poll_interval_sec=0.01,
        pause_max_wait_sec=0.02,
        memory_reader=lambda: 256.0,
    )
    monkeypatch.setattr(playwright_utils, "get_shared_playwright_slot_gate", lambda max_slots=None: gate)

    parser = KenbiyaMansionParser()
    with pytest.raises(ServerBusyException, match="low memory headroom"):
        await parser._fetch_with_playwright("https://www.kenbiya.com/pp1/s/tokyo/re_123/")


@pytest.mark.asyncio
async def test_kenbiya_detail_cffi_session_shared_across_parser_instances(monkeypatch):
    """URL 毎に新規生成されるパーサー間で curl_cffi AsyncSession が共有再利用されリークしないこと。"""
    created = []
    closed = []

    class _FakeSession:
        def __init__(self, impersonate=None):
            self.impersonate = impersonate
            self.cookies = {}
            created.append(self)

        async def close(self):
            closed.append(self)

    dummy_requests = types.SimpleNamespace(AsyncSession=_FakeSession)
    dummy_pkg = types.SimpleNamespace(requests=dummy_requests)
    monkeypatch.setitem(sys.modules, "curl_cffi", dummy_pkg)
    monkeypatch.setitem(sys.modules, "curl_cffi.requests", dummy_requests)

    await KenbiyaParserBase.close_shared_cffi_sessions()
    try:
        p1 = KenbiyaMansionParser()
        p2 = KenbiyaMansionParser()
        p3 = KenbiyaMansionParser()

        s1 = await p1._get_or_create_detail_cffi_session("chrome131", proxy_url="http://192.168.8.1:8882")
        s2 = await p2._get_or_create_detail_cffi_session("chrome131", proxy_url="http://192.168.8.1:8882")
        s3 = await p3._get_or_create_detail_cffi_session("chrome131", proxy_url="http://192.168.8.1:8882")

        assert s1 is s2 is s3
        assert len(created) == 1

        await KenbiyaParserBase.close_shared_cffi_sessions()
        assert closed == [s1]
    finally:
        await KenbiyaParserBase.close_shared_cffi_sessions()


def test_kenbiya_ttl_recrawl_clamps_playwright_concurrency_on_low_memory():
    """run_kenbiya_ttl_recrawl が低メモリ環境で --playwright-concurrency 4 を安全値に自動クランプすること。"""
    from scripts.ops import run_kenbiya_ttl_recrawl

    args = run_kenbiya_ttl_recrawl.build_arg_parser().parse_args(["--playwright-concurrency", "4"])
    with (
        patch.object(resource_limiter, "detect_memory_headroom_mb", return_value=1400),
        patch.object(resource_limiter, "count_running_playwright_browsers", return_value=0),
    ):
        ns = run_kenbiya_ttl_recrawl.build_recrawl_namespace(args)
    assert ns.playwright_concurrency == 1


def test_dynamic_slot_gate_slow_start_ramps_up_from_one():
    """初回メモリが十分でもスロースタートにより 1 -> 2 -> 3 と段階的に増枠し、逼迫時は即時縮小すること。"""
    gate = playwright_utils.DynamicPlaywrightSlotGate(
        max_slots=3,
        reserve_mb=1024.0,
        mb_per_browser=512.0,
        relax_cooldown_sec=30.0,
        slow_start=True,
        memory_reader=lambda: 6000.0,
    )
    # Cold start begins at 1 even though 6000MB allows 3
    assert gate.evaluate_limit(6000.0, now=100.0) == 1
    # Before cooldown -> stays 1
    assert gate.evaluate_limit(6000.0, now=120.0) == 1
    # After 1st cooldown -> ramps to 2
    assert gate.evaluate_limit(6000.0, now=130.0) == 2
    # After 2nd cooldown -> ramps to 3
    assert gate.evaluate_limit(6000.0, now=160.0) == 3
    # Sudden memory squeeze -> instant shrink to 1
    assert gate.evaluate_limit(1400.0, now=161.0) == 1


@pytest.mark.asyncio
async def test_dynamic_slot_gate_enforces_launch_stagger_interval():
    """連続起動時に launch_stagger_sec の間隔を空けて同時起動スパイクを防ぐこと。"""
    gate = playwright_utils.DynamicPlaywrightSlotGate(
        max_slots=2,
        reserve_mb=1024.0,
        mb_per_browser=512.0,
        slow_start=False,
        launch_stagger_sec=0.08,
        poll_interval_sec=0.02,
        memory_reader=lambda: 6000.0,
    )
    entered_times: list[float] = []

    async def worker():
        import time as _time

        async with gate:
            entered_times.append(_time.monotonic())
            await asyncio.sleep(0.15)

    await asyncio.gather(worker(), worker())
    assert len(entered_times) == 2
    assert (entered_times[1] - entered_times[0]) >= 0.06


def test_cross_process_coordinator_accounts_inflight_memory_and_stagger(tmp_path):
    """別プロセス間の起動予約メモリ差し引きとスタッガ間隔が機能すること。"""
    state_file = str(tmp_path / "pw_gate_state.json")
    coord = playwright_utils.CrossProcessPlaywrightCoordinator(
        state_path=state_file,
        inflight_ttl_sec=15.0,
        enabled=True,
    )

    # First process reserves 512MB out of 1500MB headroom -> granted
    granted1, wait1, tok1, adj1 = coord.inspect_and_reserve(
        stagger_sec=0.0,
        reserve_mb_for_browser=512.0,
        raw_avail_mb=1500.0,
        min_reserve_mb=1024.0,
    )
    assert granted1 is True
    assert wait1 == 0.0
    assert tok1 is not None
    assert adj1 == 1500.0

    # Second process inspects same raw 1500MB immediately -> adjusted 988MB < 1024MB -> denied!
    granted2, _wait2, tok2, adj2 = coord.inspect_and_reserve(
        stagger_sec=0.0,
        reserve_mb_for_browser=512.0,
        raw_avail_mb=1500.0,
        min_reserve_mb=1024.0,
    )
    assert granted2 is False
    assert tok2 is None
    assert adj2 == 988.0

    # After release, reservation is freed and next launch is granted
    coord.release_reservation(tok1)
    granted3, _, tok3, adj3 = coord.inspect_and_reserve(
        stagger_sec=0.0,
        reserve_mb_for_browser=512.0,
        raw_avail_mb=1500.0,
        min_reserve_mb=1024.0,
    )
    assert granted3 is True
    assert adj3 == 1500.0
    coord.release_reservation(tok3)

