"""Unit tests for check_proxysql_status.py (Issue #2372).

Verifies Pure-Python ProxySQL status inspection without relying on gcloud CLI.
"""
from __future__ import annotations

from unittest.mock import MagicMock, patch

from scripts.ops.check_proxysql_status import (
    _resolve_project_id,
    get_proxysql_status,
    main,
)


def test_resolve_project_id_from_env(monkeypatch):
    monkeypatch.setenv("GCP_PROJECT", "test-project-123")
    assert _resolve_project_id() == "test-project-123"


def test_get_proxysql_status_pure_python():
    with patch("scripts.ops.check_proxysql_status.GceRestClient") as mock_cls:
        mock_client = MagicMock()
        mock_client.get_instance_status.return_value = "RUNNING"
        mock_cls.return_value = mock_client

        status = get_proxysql_status(
            project_id="test-proj",
            zone="asia-northeast1-a",
            instance_name="proxysql-instance-prod",
        )
        assert status == "RUNNING"
        mock_client.get_instance_status.assert_called_once_with(
            "test-proj", "asia-northeast1-a", "proxysql-instance-prod"
        )


def test_main_cli_success(capsys):
    with patch("scripts.ops.check_proxysql_status.get_proxysql_status", return_value="RUNNING"), \
         patch("sys.argv", ["check_proxysql_status.py", "--project", "test-proj"]):
        exit_code = main()
        assert exit_code == 0
        captured = capsys.readouterr()
        assert "ProxySQL instance 'proxysql-instance-prod' status: RUNNING" in captured.out


def test_main_cli_with_check_safety(capsys):
    from package.utils.proxysql_safety import SafeStopResult

    dummy_result = SafeStopResult(
        stopped=False,
        skipped_reason="active_traffic",
        details="1.50 MB received",
        active_jobs=None,
        traffic_bytes=1500000,
        active_db_conns=0,
    )
    with patch("scripts.ops.check_proxysql_status.get_proxysql_status", return_value="RUNNING"), \
         patch("scripts.ops.check_proxysql_status.safe_check_and_stop_proxysql", return_value=dummy_result), \
         patch("sys.argv", ["check_proxysql_status.py", "--check-safety"]):
        exit_code = main()
        assert exit_code == 0
        captured = capsys.readouterr()
        assert "Safety Gate Verdict: stopped=False, skipped_reason=active_traffic" in captured.out
