from unittest.mock import patch

import pytest

from scripts.ensure_resources_stopped import (
    DEFAULT_MAX_UPTIME_SEC,
    check_and_stop_proxysql_instance,
)


@pytest.fixture
def mock_deps():
    with patch("scripts.ensure_resources_stopped._get_instance_info") as m_info, \
         patch("scripts.ensure_resources_stopped._get_active_cloud_run_executions") as m_active, \
         patch("scripts.ensure_resources_stopped._get_instance_network_received_bytes") as m_traffic, \
         patch("scripts.ensure_resources_stopped._get_active_db_connections", return_value=(0, "")) as m_conn, \
         patch("scripts.ensure_resources_stopped._stop_instance") as m_stop, \
         patch("scripts.ensure_resources_stopped.send_slack_alert") as m_slack, \
         patch("scripts.ensure_resources_stopped.send_slack_info") as m_info_slack:
        yield {
            "info": m_info,
            "active": m_active,
            "traffic": m_traffic,
            "conn": m_conn,
            "stop": m_stop,
            "slack": m_slack,
            "info_slack": m_info_slack,
        }


def test_active_traffic_skips_stop(mock_deps):
    """Cloud Run Job が 0件でも、直近10分間の受信トラフィックが1MB以上あれば停止をスキップする"""
    mock_deps["info"].return_value = ("RUNNING", "", 1800.0)  # 30分稼働
    mock_deps["active"].return_value = ([], "")  # Cloud Run Job 0件
    mock_deps["traffic"].return_value = (2 * 1024 * 1024, "")  # 2 MB 受信

    result = check_and_stop_proxysql_instance(
        project_id="sumifu",
        zone="asia-northeast1-a",
        instance_name="proxysql-instance-prod",
    )

    assert result.was_leaked is False
    assert result.forced_stop is False
    assert result.skipped_reason == "active_traffic"
    mock_deps["stop"].assert_not_called()
    mock_deps["info_slack"].assert_called_once()
    mock_deps["slack"].assert_not_called()


def test_low_traffic_triggers_stop(mock_deps):
    """Cloud Run Job が 0件で、受信トラフィックがヘルスチェック程度（1MB未満）の場合は停止する"""
    mock_deps["info"].return_value = ("RUNNING", "", 1800.0)
    mock_deps["active"].return_value = ([], "")
    mock_deps["traffic"].return_value = (50 * 1024, "")  # 50 KB 受信 (ヘルスチェックのみ)
    mock_deps["stop"].return_value = ""  # 正常停止

    result = check_and_stop_proxysql_instance(
        project_id="sumifu",
        zone="asia-northeast1-a",
        instance_name="proxysql-instance-prod",
    )

    assert result.was_leaked is True
    assert result.forced_stop is True
    mock_deps["stop"].assert_called_once_with("sumifu", "asia-northeast1-a", "proxysql-instance-prod")


def test_default_max_uptime_covers_full_daily_crawl_window():
    """DEFAULT_MAX_UPTIME_SEC は日次フルクロール窓 (--stop-time=21:30 JST) をカバーする 20時間 (72,000s) であること (#2216)"""
    assert DEFAULT_MAX_UPTIME_SEC == 72_000.0


def test_long_running_crawl_over_8h_with_active_traffic_skips_stop(mock_deps):
    """稼働時間が8時間超（例: 9時間 = 32,400s）でも20時間上限内かつアクティブ通信中なら誤停止しない (#2216)"""
    mock_deps["info"].return_value = ("RUNNING", "", 32_400.0)  # 9時間稼働 (2026-12-15 事象再現)
    mock_deps["active"].return_value = ([], "")
    mock_deps["traffic"].return_value = (2 * 1024 * 1024, "")  # 2 MB 受信

    result = check_and_stop_proxysql_instance(
        project_id="sumifu",
        zone="asia-northeast1-a",
        instance_name="proxysql-instance-prod",
    )

    assert result.was_leaked is False
    assert result.forced_stop is False
    assert result.skipped_reason == "active_traffic"
    mock_deps["stop"].assert_not_called()
    mock_deps["info_slack"].assert_called_once()
    mock_deps["slack"].assert_not_called()


def test_long_running_crawl_over_8h_with_low_traffic_triggers_stop(mock_deps):
    """稼働時間が8時間超でも受信トラフィックが閾値未満（アイドル）なら即座に停止しゾンビ課金を防ぐ (#2216)"""
    mock_deps["info"].return_value = ("RUNNING", "", 32_400.0)  # 9時間稼働
    mock_deps["active"].return_value = ([], "")
    mock_deps["traffic"].return_value = (50 * 1024, "")  # 50 KB 受信 (アイドル)
    mock_deps["stop"].return_value = ""

    result = check_and_stop_proxysql_instance(
        project_id="sumifu",
        zone="asia-northeast1-a",
        instance_name="proxysql-instance-prod",
    )

    assert result.was_leaked is True
    assert result.forced_stop is True
    mock_deps["stop"].assert_called_once_with("sumifu", "asia-northeast1-a", "proxysql-instance-prod")


def test_max_uptime_exceeded_forces_stop(mock_deps):
    """稼働時間が20時間上限を超過した場合は、トラフィックがあってもハング防止のため強制停止する"""
    mock_deps["info"].return_value = ("RUNNING", "", DEFAULT_MAX_UPTIME_SEC + 100.0)  # 20時間超
    mock_deps["active"].return_value = ([], "")
    mock_deps["stop"].return_value = ""

    result = check_and_stop_proxysql_instance(
        project_id="sumifu",
        zone="asia-northeast1-a",
        instance_name="proxysql-instance-prod",
    )

    assert result.was_leaked is True
    assert result.forced_stop is True
    assert result.skipped_reason == "max_uptime_exceeded"
    mock_deps["stop"].assert_called_once_with("sumifu", "asia-northeast1-a", "proxysql-instance-prod")
    mock_deps["traffic"].assert_not_called()  # 上限超過時は即時停止


def test_traffic_api_error_defers_stop(mock_deps):
    """Cloud Monitoring API がエラーを返した場合は、稼働中インスタンス誤停止防止のため停止を保留する"""
    mock_deps["info"].return_value = ("RUNNING", "", 1800.0)
    mock_deps["active"].return_value = ([], "")
    mock_deps["traffic"].return_value = (None, "Monitoring API unavailable")
    mock_deps["stop"].return_value = ""

    result = check_and_stop_proxysql_instance(
        project_id="sumifu",
        zone="asia-northeast1-a",
        instance_name="proxysql-instance-prod",
    )

    assert result.was_leaked is False
    assert result.forced_stop is False
    assert result.skipped_reason == "traffic_unknown"
    mock_deps["stop"].assert_not_called()


def test_cli_max_uptime_sec_forwarded():
    """CLI の --max-uptime-sec 引数が check_and_stop_proxysql_instance へ正しく伝播する (#2216)"""
    from scripts.ensure_resources_stopped import ResourceInspectionResult, main

    with (
        patch(
            "sys.argv",
            [
                "ensure_resources_stopped.py",
                "--project-id=sumifu",
                "--instance-name=proxysql-instance-prod",
                "--zone=asia-northeast1-a",
                "--max-uptime-sec=54000",
            ],
        ),
        patch(
            "scripts.ensure_resources_stopped.check_and_stop_proxysql_instance",
            return_value=ResourceInspectionResult(was_leaked=False, forced_stop=False, leaked_size=0),
        ) as m_check,
        patch(
            "scripts.ensure_resources_stopped._get_active_cloud_run_executions",
            return_value=([], ""),
        ),
        patch("scripts.ensure_resources_stopped.check_daily_recommendation_delivery", return_value=False),
    ):
        rc = main()

    assert rc == 0
    assert m_check.call_args.kwargs["max_uptime_sec"] == 54000.0


def test_active_db_connections_skips_stop(mock_deps):
    """Cloud Run Job が 0件でトラフィックが低くても、外部DBアクティブ接続が存在すれば停止をスキップする (Issue #2372)"""
    mock_deps["info"].return_value = ("RUNNING", "", 1800.0)
    mock_deps["active"].return_value = ([], "")
    mock_deps["traffic"].return_value = (50 * 1024, "")  # 50 KB (低トラフィック)
    mock_deps["conn"].return_value = (2, "user 'sumifu' (2 active connections)")  # 外部接続あり

    result = check_and_stop_proxysql_instance(
        project_id="sumifu",
        zone="asia-northeast1-a",
        instance_name="proxysql-instance-prod",
    )

    assert result.was_leaked is False
    assert result.forced_stop is False
    assert result.skipped_reason == "active_db_connections"
    mock_deps["stop"].assert_not_called()
    mock_deps["info_slack"].assert_called_once()
    assert "外部DB接続" in mock_deps["info_slack"].call_args[0][0]
