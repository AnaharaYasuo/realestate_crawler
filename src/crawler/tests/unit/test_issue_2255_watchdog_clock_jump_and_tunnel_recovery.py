"""Unit tests for Issue #2255: watchdog clock-jump adjustment and parent-managed IAP tunnel guard."""

from unittest.mock import MagicMock, patch

from package.api import kenbiya as kenbiya_api
from package.utils.crawler_watchdog import (
    adjust_watchdog_for_clock_jump,
    check_job_hung,
)


class TestAdjustWatchdogForClockJump:
    """Verify VM suspend / wall-clock jump shifts active job timestamps without masking real hangs."""

    def test_no_shift_on_first_tick_or_normal_loop_interval(self):
        proc = MagicMock()
        active = {1: (proc, "mitsui", "mansion", 1000.0, None, 1050.0, 5, 1045.0)}

        assert adjust_watchdog_for_clock_jump(active, None, 1060.0) == 0.0
        assert active[1][3] == 1000.0
        assert active[1][5] == 1050.0

        assert adjust_watchdog_for_clock_jump(active, 1055.0, 1060.0) == 0.0
        assert active[1][3] == 1000.0
        assert active[1][5] == 1050.0

    def test_shifts_active_jobs_on_vm_suspend_preventing_false_hang_kill(self):
        proc = MagicMock()
        # Job was active 10s before an 825s VM suspend (1000 -> 1825).
        active = {
            1: (proc, "mitsui", "mansion", 900.0, None, 990.0, 10, 985.0),
            2: (proc, "sumifu", "mansion", 910.0, None, 995.0, 20, 990.0),
        }

        delta = adjust_watchdog_for_clock_jump(active, prev_loop_now=1000.0, now=1825.0)
        assert delta == 825.0

        # After shift, effective silence is still 10s and 5s (NOT 835s / 830s).
        assert active[1][3] == 1725.0
        assert active[1][5] == 1815.0
        assert active[1][7] == 1810.0
        assert not check_job_hung(
            active[1][5], current_time=1825.0, threshold_sec=300.0, prev_db_cnt=10, start_time=active[1][3]
        )
        assert not check_job_hung(
            active[2][5], current_time=1825.0, threshold_sec=300.0, prev_db_cnt=20, start_time=active[2][3]
        )

    def test_preserves_pre_suspend_silence_so_genuinely_hung_job_still_detected(self):
        proc = MagicMock()
        # Job was ALREADY silent for 295s before a 600s suspend.
        active = {1: (proc, "tokyu", "mansion", 500.0, None, 705.0, 3, 700.0)}

        delta = adjust_watchdog_for_clock_jump(active, prev_loop_now=1000.0, now=1600.0)
        assert delta == 600.0

        # Immediately on resume: 295s silent (< 300s), not yet hung.
        assert not check_job_hung(
            active[1][5], current_time=1600.0, threshold_sec=300.0, prev_db_cnt=3, start_time=active[1][3]
        )
        # 10s later with still no progress: 305s silent (> 300s), genuinely hung -> detected!
        assert check_job_hung(
            active[1][5], current_time=1610.0, threshold_sec=300.0, prev_db_cnt=3, start_time=active[1][3]
        )


class TestParentManagedProxySqlTunnelGuard:
    """Verify child processes do not invoke gcloud when parent manages the IAP tunnel."""

    def test_skips_gcloud_and_retries_select1_when_parent_manages_tunnel(self, monkeypatch):
        monkeypatch.setenv("DB_HOST", "127.0.0.1")
        monkeypatch.setenv("DB_PORT", "6033")
        monkeypatch.setenv("CRAWLER_PARENT_MANAGES_PROXYSQL_TUNNEL", "1")

        # First check fails (transient 2013), retry succeeds when parent tunnel recovers.
        select_results = iter([False, False, True])

        with (
            patch.object(kenbiya_api, "_check_proxysql_select1", side_effect=lambda h, p: next(select_results)),
            patch.object(kenbiya_api, "_start_proxysql_vm_if_needed") as mock_vm,
            patch.object(kenbiya_api, "_launch_proxysql_iap_tunnel") as mock_tunnel,
            patch.object(kenbiya_api.time, "sleep") as mock_sleep,
        ):
            ok = kenbiya_api._ensure_proxysql_tunnel_ready()

        assert ok is True
        mock_vm.assert_not_called()
        mock_tunnel.assert_not_called()
        assert mock_sleep.call_count == 2

    def test_returns_false_quickly_without_gcloud_when_parent_tunnel_unavailable(self, monkeypatch):
        monkeypatch.setenv("DB_HOST", "127.0.0.1")
        monkeypatch.setenv("DB_PORT", "6033")
        monkeypatch.setenv("CRAWLER_PARENT_MANAGES_PROXYSQL_TUNNEL", "1")

        with (
            patch.object(kenbiya_api, "_check_proxysql_select1", return_value=False),
            patch.object(kenbiya_api, "_start_proxysql_vm_if_needed") as mock_vm,
            patch.object(kenbiya_api, "_launch_proxysql_iap_tunnel") as mock_tunnel,
            patch.object(kenbiya_api.time, "sleep") as mock_sleep,
        ):
            ok = kenbiya_api._ensure_proxysql_tunnel_ready()

        assert ok is False
        mock_vm.assert_not_called()
        mock_tunnel.assert_not_called()
        assert mock_sleep.call_count == 3
