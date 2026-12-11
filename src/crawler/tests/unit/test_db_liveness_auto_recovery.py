from unittest.mock import MagicMock, patch

from scripts.ops.run_all_crawlers import DbLivenessMonitor


def test_db_liveness_monitor_recovers_local_proxysql_before_fast_fail():
    """DbLivenessMonitor should invoke ProxySQL auto-recovery on 127.0.0.1:6033 and reset failures on success."""
    attempts = {"count": 0}

    def fake_connector(addr, timeout=3.0):
        attempts["count"] += 1
        if attempts["count"] <= 3:
            raise ConnectionRefusedError("10061 refused")
        cm = MagicMock()
        cm.__enter__.return_value = None
        cm.__exit__.return_value = None
        return cm

    ticks = iter([0.0, 20.0, 40.0])
    monitor = DbLivenessMonitor(
        host="127.0.0.1",
        port=6033,
        interval_sec=15.0,
        max_failures=3,
        connector=fake_connector,
        clock=lambda: next(ticks),
    )

    with patch("package.api.kenbiya._ensure_proxysql_tunnel_ready") as mock_recover:
        assert monitor.is_lost() is False
        assert monitor.is_lost() is False
        # 3rd failure triggers recovery, then re-probe succeeds (attempt 4)
        assert monitor.is_lost() is False
        assert monitor.consecutive_failures == 0
        mock_recover.assert_called_once()


def test_db_liveness_monitor_reports_lost_when_recovery_still_fails():
    """If re-probe still fails after recovery, is_lost() must return True."""
    def always_fail(addr, timeout=3.0):
        raise ConnectionRefusedError("10061 refused")

    ticks = iter([0.0])
    monitor = DbLivenessMonitor(
        host="127.0.0.1",
        port=6033,
        interval_sec=15.0,
        max_failures=1,
        connector=always_fail,
        clock=lambda: next(ticks),
    )

    with patch("package.api.kenbiya._ensure_proxysql_tunnel_ready") as mock_recover:
        assert monitor.is_lost() is True
        mock_recover.assert_called_once()
