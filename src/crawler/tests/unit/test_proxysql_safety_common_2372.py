"""Unit tests for shared infrastructure ProxySQL safety stop common module (Issue #2372)."""
from unittest.mock import MagicMock, patch

import pytest

from package.utils.proxysql_safety import (
    SafeStopResult,
    check_active_db_connections,
    safe_check_and_stop_proxysql,
)


def test_check_active_db_connections_protects_all_external_sessions(monkeypatch):
    """Verify system accounts (root, monitor, event_scheduler, cloudsqladmin) are ignored,
    while all external user connections (even Sleep) are counted by default to protect other sessions.
    """
    monkeypatch.setenv("DB_USER", "sumifu")
    monkeypatch.setenv("DB_PASSWORD", "dummy_pass")
    monkeypatch.setenv("DB_NAME", "real_estate")

    fake_rows = (
        (1, "event_scheduler", "localhost", None, "Daemon", 1000, "Waiting", None),
        (2, "root", "127.0.0.1:42030", None, "Sleep", 0, "", None),
        (3, "monitor", "10.0.0.10:60370", None, "Sleep", 0, "", None),
        (4, "cloudsqladmin", "localhost", None, "Sleep", 5, "", None),
        (5, "sumifu", "10.0.0.10:43028", "real_estate", "Sleep", 10, "", None),
        (6, "sumifu", "10.0.0.10:57162", "real_estate", "Query", 1, "executing", "SELECT 1"),
        (7, "sumifu", "10.0.0.10:36338", "real_estate", "Sleep", 900, "", None),  # idle > 300s
    )

    mock_conn = MagicMock()
    mock_cur = MagicMock()
    mock_cur.fetchall.return_value = fake_rows
    mock_conn.cursor.return_value = mock_cur

    with patch("MySQLdb.connect", return_value=mock_conn):
        # Default: all 3 sumifu connections counted (protect other sessions)
        count, desc = check_active_db_connections()
        assert count == 3
        assert "user 'sumifu'" in desc

        # With explicit max_idle_sec=300: only rows 5 and 6
        count_idle, _ = check_active_db_connections(max_idle_sec=300)
        assert count_idle == 2


def test_check_active_db_connections_fails_closed_on_missing_driver():
    """Verify missing MySQLdb returns -1 to fail closed (Issue #2531)."""
    with patch.dict("sys.modules", {"MySQLdb": None}):
        count, desc = check_active_db_connections()
        assert count == -1
        assert "fail-closed" in desc.lower()


def test_check_active_db_connections_fails_closed_on_connect_error(monkeypatch):
    """Verify DB connection error returns -1 to fail closed (Issue #2531)."""
    monkeypatch.setenv("DB_USER", "sumifu")
    monkeypatch.setenv("DB_PASSWORD", "dummy_pass")
    monkeypatch.setenv("DB_NAME", "real_estate")

    with patch("MySQLdb.connect", side_effect=Exception("Connection refused")):
        count, desc = check_active_db_connections()
        assert count == -1
        assert "failed" in desc.lower()


@pytest.fixture
def mock_safety_deps():
    with patch("package.utils.proxysql_safety._get_instance_status") as m_status, \
         patch("package.utils.proxysql_safety._get_active_cloud_run_jobs") as m_jobs, \
         patch("package.utils.proxysql_safety._get_network_traffic_bytes") as m_traffic, \
         patch("package.utils.proxysql_safety.check_active_db_connections_with_fallback") as m_conn, \
         patch("package.utils.proxysql_safety._execute_stop_instance") as m_stop:
        yield {
            "status": m_status,
            "jobs": m_jobs,
            "traffic": m_traffic,
            "conn": m_conn,
            "stop": m_stop,
        }


def test_safe_check_and_stop_skips_when_db_connections_active(mock_safety_deps):
    """Condition 3 failure: active external DB connections must prevent ProxySQL stop."""
    mock_safety_deps["status"].return_value = "RUNNING"
    mock_safety_deps["jobs"].return_value = ([], "")
    mock_safety_deps["traffic"].return_value = (50 * 1024, "")  # 50KB (below 1MB)
    mock_safety_deps["conn"].return_value = (2, "user 'sumifu' (2 active connections)")

    res = safe_check_and_stop_proxysql(
        project_id="sumifu",
        zone="asia-northeast1-a",
        instance_name="proxysql-instance-prod",
    )

    assert res.stopped is False
    assert res.skipped_reason == "active_db_connections"
    assert res.active_db_conns == 2
    mock_safety_deps["stop"].assert_not_called()


def test_safe_check_and_stop_skips_when_db_check_fails(mock_safety_deps):
    """Condition 3 failure: DB connection check error must prevent ProxySQL stop (fail-closed, Issue #2531)."""
    mock_safety_deps["status"].return_value = "RUNNING"
    mock_safety_deps["jobs"].return_value = ([], "")
    mock_safety_deps["traffic"].return_value = (50 * 1024, "")
    mock_safety_deps["conn"].return_value = (-1, "Connection refused (111)")

    res = safe_check_and_stop_proxysql(
        project_id="sumifu",
        zone="asia-northeast1-a",
        instance_name="proxysql-instance-prod",
    )

    assert res.stopped is False
    assert res.skipped_reason == "db_check_failed"
    assert res.active_db_conns == -1
    mock_safety_deps["stop"].assert_not_called()


def test_safe_check_and_stop_skips_when_job_check_fails(mock_safety_deps):
    """Condition 1 failure: Cloud Run job inspection error must prevent ProxySQL stop (fail-closed, Issue #2531)."""
    mock_safety_deps["status"].return_value = "RUNNING"
    mock_safety_deps["jobs"].return_value = ([], "GCP API 503 Service Unavailable")
    mock_safety_deps["traffic"].return_value = (50 * 1024, "")
    mock_safety_deps["conn"].return_value = (0, "")

    res = safe_check_and_stop_proxysql(
        project_id="sumifu",
        zone="asia-northeast1-a",
        instance_name="proxysql-instance-prod",
    )

    assert res.stopped is False
    assert res.skipped_reason == "job_check_failed"
    mock_safety_deps["stop"].assert_not_called()


def test_safe_check_and_stop_skips_when_traffic_unknown(mock_safety_deps):
    """Condition 2 failure: Traffic inspection error must prevent ProxySQL stop (fail-closed, Issue #2531)."""
    mock_safety_deps["status"].return_value = "RUNNING"
    mock_safety_deps["jobs"].return_value = ([], "")
    mock_safety_deps["traffic"].return_value = (None, "Monitoring API quota exceeded")
    mock_safety_deps["conn"].return_value = (0, "")

    res = safe_check_and_stop_proxysql(
        project_id="sumifu",
        zone="asia-northeast1-a",
        instance_name="proxysql-instance-prod",
    )

    assert res.stopped is False
    assert res.skipped_reason == "traffic_unknown"
    mock_safety_deps["stop"].assert_not_called()


def test_safe_check_and_stop_skips_when_traffic_high(mock_safety_deps):
    """Condition 2 failure: network traffic >= 1MB must prevent ProxySQL stop."""
    mock_safety_deps["status"].return_value = "RUNNING"
    mock_safety_deps["jobs"].return_value = ([], "")
    mock_safety_deps["traffic"].return_value = (2 * 1024 * 1024, "")  # 2MB
    mock_safety_deps["conn"].return_value = (0, "")

    res = safe_check_and_stop_proxysql(
        project_id="sumifu",
        zone="asia-northeast1-a",
        instance_name="proxysql-instance-prod",
    )

    assert res.stopped is False
    assert res.skipped_reason == "active_traffic"
    mock_safety_deps["stop"].assert_not_called()


def test_safe_check_and_stop_skips_when_jobs_active(mock_safety_deps):
    """Condition 1 failure: active Cloud Run jobs must prevent ProxySQL stop."""
    mock_safety_deps["status"].return_value = "RUNNING"
    mock_safety_deps["jobs"].return_value = (["realestate-crawler-pipeline-prod-123"], "")
    mock_safety_deps["traffic"].return_value = (50 * 1024, "")
    mock_safety_deps["conn"].return_value = (0, "")

    res = safe_check_and_stop_proxysql(
        project_id="sumifu",
        zone="asia-northeast1-a",
        instance_name="proxysql-instance-prod",
    )

    assert res.stopped is False
    assert res.skipped_reason == "job_running"
    mock_safety_deps["stop"].assert_not_called()


def test_safe_check_and_stop_executes_when_all_conditions_met(mock_safety_deps):
    """All 3 conditions met: stops instance safely."""
    mock_safety_deps["status"].return_value = "RUNNING"
    mock_safety_deps["jobs"].return_value = ([], "")
    mock_safety_deps["traffic"].return_value = (50 * 1024, "")
    mock_safety_deps["conn"].return_value = (0, "")
    mock_safety_deps["stop"].return_value = True

    res = safe_check_and_stop_proxysql(
        project_id="sumifu",
        zone="asia-northeast1-a",
        instance_name="proxysql-instance-prod",
    )

    assert res.stopped is True
    assert res.skipped_reason == "stopped"
    mock_safety_deps["stop"].assert_called_once_with("sumifu", "asia-northeast1-a", "proxysql-instance-prod")


def test_safe_check_and_stop_already_stopped(mock_safety_deps):
    """Already TERMINATED instance returns stopped=False, skipped_reason='already_stopped' without invoking stop."""
    mock_safety_deps["status"].return_value = "TERMINATED"

    res = safe_check_and_stop_proxysql(
        project_id="sumifu",
        zone="asia-northeast1-a",
        instance_name="proxysql-instance-prod",
    )

    assert res.stopped is False
    assert res.skipped_reason == "already_stopped"
    mock_safety_deps["stop"].assert_not_called()


def test_run_safe_proxysql_stop_check_calls_safe_check_and_stop():
    """Verify run_ttl_expired_recrawl._run_safe_proxysql_stop_check calls safe_check_and_stop_proxysql."""
    from scripts.ops import run_ttl_expired_recrawl as ttl_recrawl

    with patch(
        "package.utils.proxysql_safety.safe_check_and_stop_proxysql",
        return_value=SafeStopResult(stopped=False, skipped_reason="active_traffic"),
    ) as mock_safe:
        ttl_recrawl._run_safe_proxysql_stop_check(skip_traffic_check=False)
        mock_safe.assert_called_once_with(skip_traffic_check=False)


def test_gcp_resources_stop_proxysql_instance_delegates_to_safe_check():
    """Verify gcp_resources.stop_proxysql_instance delegates to safe_check_and_stop_proxysql by default."""
    from package.utils import gcp_resources

    with patch.dict("os.environ", {"IS_CLOUD": "true"}), \
         patch(
             "package.utils.proxysql_safety.safe_check_and_stop_proxysql",
             return_value=SafeStopResult(stopped=True, skipped_reason="stopped"),
         ) as mock_safe:
        ok = gcp_resources.stop_proxysql_instance(
            project_id="sumifu",
            zone="asia-northeast1-a",
            instance_name="proxysql-instance-prod",
        )
        assert ok is True
        mock_safe.assert_called_once_with(
            project_id="sumifu",
            zone="asia-northeast1-a",
            instance_name="proxysql-instance-prod",
            skip_traffic_check=False,
            dry_run=False,
        )
