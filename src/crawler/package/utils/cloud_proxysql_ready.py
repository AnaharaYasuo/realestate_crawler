"""Cloud Run ジョブ向けの ProxySQL オンデマンド起動・疎通待機ヘルパー (Issue #2856)。"""

from __future__ import annotations

import os

from package.utils.gcp_resources import (
    start_proxysql_instance,
    wait_for_proxysql_health,
)


def ensure_cloud_proxysql_ready(
    timeout_sec: int = 240,
    dry_run: bool = False,
) -> bool:
    """Cloud Run 実行時に ProxySQL インスタンスを起動し、ポート疎通まで待機する。"""
    if dry_run or not bool(
        os.getenv("IS_CLOUD") or os.getenv("K_SERVICE") or os.getenv("CLOUD_RUN_JOB")
    ):
        return True
    if not start_proxysql_instance(dry_run=dry_run):
        raise RuntimeError("ProxySQL startup failed before Cloud Run job execution.")
    if not wait_for_proxysql_health(timeout_sec=timeout_sec):
        raise RuntimeError("ProxySQL health check timed out before Cloud Run job execution.")
    return True
