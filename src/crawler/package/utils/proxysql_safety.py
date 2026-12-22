"""Shared Infrastructure Protection for ProxySQL (Issue #2372).

Single Source of Truth (SSOT) module for safely checking and stopping ProxySQL instances.
Enforces the 3-condition safety gate across all runners and scripts:
1. No active Cloud Run jobs (crawlers, ML pipelines, etc.)
2. ProxySQL network traffic < 1MB in the last 10 minutes
3. Zero active external DB connections in MySQL (SHOW PROCESSLIST)
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass

logger = logging.getLogger(__name__)

# システム監視・内部デーモンアカウント (外部接続判定から除外)
SYSTEM_DB_USERS: frozenset[str] = frozenset(
    {"event_scheduler", "root", "cloudsqladmin", "monitor"}
)

DEFAULT_TRAFFIC_THRESHOLD_BYTES: int = 1_048_576  # 1MB
DEFAULT_TRAFFIC_WINDOW_SEC: float = 600.0  # 10 minutes
DEFAULT_ZONE: str = "asia-northeast1-a"
DEFAULT_INSTANCE_NAME: str = "proxysql-instance-prod"


@dataclass
class SafeStopResult:
    stopped: bool
    skipped_reason: str
    details: str = ""
    active_jobs: list[str] | None = None
    traffic_bytes: int | None = None
    active_db_conns: int = 0


def _is_external_connection(row: tuple[object, ...], max_idle_sec: int) -> tuple[bool, str]:
    """Check if a SHOW PROCESSLIST row represents an active external connection."""
    u = str(row[1] if len(row) > 1 else "").strip().lower()
    cmd = str(row[4] if len(row) > 4 else "").strip()
    elapsed_time = int(row[5]) if len(row) > 5 and row[5] is not None else 0
    if u in SYSTEM_DB_USERS or cmd == "Binlog Dump":
        return False, ""
    if cmd == "Sleep" and elapsed_time > max_idle_sec:
        return False, ""
    return True, f"user '{u}' (cmd: {cmd}, time: {elapsed_time}s)"


def _get_db_conn_params(
    host: str | None,
    port: int | None,
    user: str | None,
    password: str | None,
    db: str | None,
) -> tuple[str, int, str, str, str] | None:
    """Resolve database connection parameters from args or environment."""
    db_host = host or os.environ.get("DB_HOST", "127.0.0.1")
    port_raw = port or os.environ.get("DB_PORT", "6033")
    try:
        db_port = int(port_raw)
    except (ValueError, TypeError):
        db_port = 6033
    db_user = user or os.environ.get("DB_USER")
    db_password = password or os.environ.get("DB_PASSWORD")
    db_name = db or os.environ.get("DB_NAME")
    if not (db_user and db_password and db_name):
        return None
    return db_host, db_port, db_user, db_password, db_name


def check_active_db_connections(
    host: str | None = None,
    port: int | None = None,
    user: str | None = None,
    password: str | None = None,
    db: str | None = None,
    max_idle_sec: int = 300,
) -> tuple[int, str]:
    """Inspect active external DB connections via SHOW PROCESSLIST (Issue #2372).

    Returns:
        tuple[int, str]: (count of active external connections, description/error message)
    """
    params = _get_db_conn_params(host, port, user, password, db)
    if params is None:
        return 0, "DB credentials not fully configured; skipping DB connection check"
    db_host, db_port, db_user, db_password, db_name = params

    try:
        import MySQLdb
    except ImportError:
        return 0, "MySQLdb not installed; skipping DB connection check"

    try:
        conn = MySQLdb.connect(
            host=db_host,
            port=db_port,
            user=db_user,
            passwd=db_password,
            db=db_name,
            connect_timeout=3,
        )
        cur = conn.cursor()
        cur.execute("SHOW PROCESSLIST")
        rows = cur.fetchall()
        cur.close()
        conn.close()

        external_conns: list[str] = []
        for row in rows:
            is_ext, desc = _is_external_connection(row, max_idle_sec)
            if is_ext:
                external_conns.append(desc)

        count = len(external_conns)
        desc = ", ".join(external_conns[:5])
        if count > 5:
            desc += f" (and {count - 5} more)"
        return count, desc
    except Exception as e:  # noqa: BLE001
        logger.warning("Failed to query DB SHOW PROCESSLIST: %s", e)
        return 0, f"DB connection check skipped due to error: {e}"


def _get_instance_status(project_id: str, zone: str, instance_name: str) -> str:
    """Retrieve GCE instance status."""
    from package.utils.gcp_resources import get_instance_status

    status, _ = get_instance_status(project_id, zone, instance_name)
    return status.upper() if status else "UNKNOWN"


def _get_active_cloud_run_jobs(
    project_id: str,
    region: str,
    job_prefixes: tuple[str, ...] = (
        "realestate-crawler-pipeline",
        "realestate-ml-pipeline",
        "realestate-migrate",
    ),
) -> tuple[list[str], str]:
    """Retrieve active Cloud Run job execution names."""
    try:
        from scripts.ensure_resources_stopped import _get_active_cloud_run_executions

        jobs, err = _get_active_cloud_run_executions(project_id, region, job_prefixes=job_prefixes)
        names = [getattr(j, "name", str(j)) for j in jobs]
        return names, err or ""
    except Exception as e:  # noqa: BLE001
        logger.debug("Failed to inspect Cloud Run executions: %s", e)
        return [], str(e)


def _get_network_traffic_bytes(
    project_id: str,
    zone: str,
    instance_name: str,
    window_sec: float = DEFAULT_TRAFFIC_WINDOW_SEC,
) -> tuple[int | None, str]:
    """Retrieve received network traffic bytes from Cloud Monitoring."""
    try:
        from scripts.ensure_resources_stopped import (
            _get_instance_network_received_bytes,
        )

        return _get_instance_network_received_bytes(project_id, zone, instance_name, window_sec=window_sec)
    except Exception as e:  # noqa: BLE001
        return None, str(e)


def _execute_stop_instance(project_id: str, zone: str, instance_name: str) -> bool:
    """Execute raw stop on GCE instance via compute_v1 or REST API."""
    from package.utils.gcp_resources import (
        _execute_instance_action,
        compute_v1,
        get_gcp_access_token,
    )

    return _execute_instance_action("stop", project_id, zone, instance_name, compute_v1, get_gcp_access_token)


def safe_check_and_stop_proxysql(
    project_id: str | None = None,
    zone: str | None = None,
    instance_name: str | None = None,
    *,
    skip_traffic_check: bool = False,
    dry_run: bool = False,
    traffic_threshold_bytes: int = DEFAULT_TRAFFIC_THRESHOLD_BYTES,
    traffic_window_sec: float = DEFAULT_TRAFFIC_WINDOW_SEC,
    max_idle_sec: int = 300,
) -> SafeStopResult:
    """Enforces the 3-condition mechanical safety gate before stopping ProxySQL (Issue #2372).

    Conditions evaluated before stopping:
    1. Cloud Run Jobs: No active executions
    2. Network Traffic: Received bytes in the last traffic_window_sec < traffic_threshold_bytes (1MB)
    3. DB Connections: No active non-system client connections in SHOW PROCESSLIST

    Returns:
        SafeStopResult: indicates whether instance was stopped or why stop was skipped.
    """
    proj = project_id or os.getenv("GCP_PROJECT") or os.getenv("GOOGLE_CLOUD_PROJECT", "sumifu")
    reg = os.getenv("GCP_REGION", "asia-northeast1")
    inst_zone = zone or os.getenv("PROXYSQL_ZONE", f"{reg}-a")
    inst_name = instance_name or os.getenv(
        "PROXYSQL_INSTANCE_NAME",
        f"proxysql-instance-{os.getenv('ENVIRONMENT', 'prod')}",
    )

    status = _get_instance_status(proj, inst_zone, inst_name)
    logger.info("ProxySQL '%s' status: %s (safe_stop check initiated)", inst_name, status)

    if status in ("TERMINATED", "STOPPED", "STOPPING"):
        logger.info("ProxySQL instance '%s' is already %s.", inst_name, status)
        return SafeStopResult(stopped=False, skipped_reason="already_stopped", details=f"status: {status}")

    # Condition 1: Active Cloud Run Jobs
    region = "-".join(inst_zone.split("-")[:2]) if inst_zone else "asia-northeast1"
    active_jobs, _job_err = _get_active_cloud_run_jobs(proj, region)
    if active_jobs:
        logger.warning(
            "ProxySQL stop skipped: active Cloud Run jobs detected (%s)",
            active_jobs,
        )
        return SafeStopResult(
            stopped=False,
            skipped_reason="job_running",
            details=", ".join(active_jobs),
            active_jobs=active_jobs,
        )

    # Condition 2: Network Traffic check (unless explicitly bypassed)
    traffic_bytes = None
    if not skip_traffic_check:
        traffic_bytes, _traffic_err = _get_network_traffic_bytes(
            proj, inst_zone, inst_name, window_sec=traffic_window_sec
        )
        if traffic_bytes is not None and traffic_bytes >= traffic_threshold_bytes:
            traffic_mb = traffic_bytes / (1024 * 1024)
            logger.warning(
                "ProxySQL stop skipped: active network traffic detected (%.2f MB >= 1MB in last %ds)",
                traffic_mb,
                int(traffic_window_sec),
            )
            return SafeStopResult(
                stopped=False,
                skipped_reason="active_traffic",
                details=f"{traffic_mb:.2f} MB received in last {int(traffic_window_sec)}s",
                traffic_bytes=traffic_bytes,
            )

    # Condition 3: Active External DB Connections (SHOW PROCESSLIST)
    active_db_conns, db_desc = check_active_db_connections(max_idle_sec=max_idle_sec)
    if active_db_conns > 0:
        logger.warning(
            "ProxySQL stop skipped: active external DB connections detected (%d connections: %s)",
            active_db_conns,
            db_desc,
        )
        return SafeStopResult(
            stopped=False,
            skipped_reason="active_db_connections",
            details=db_desc,
            active_db_conns=active_db_conns,
        )

    # All 3 conditions satisfied! Proceed to stop
    if dry_run:
        logger.info("[Dry-run] ProxySQL instance '%s' stop check passed (mocked stop).", inst_name)
        return SafeStopResult(stopped=True, skipped_reason="dry_run", details="[Dry-run] stop simulated")

    logger.info("All 3 safety conditions passed. Stopping ProxySQL instance '%s'...", inst_name)
    ok = _execute_stop_instance(proj, inst_zone, inst_name)
    return SafeStopResult(
        stopped=bool(ok),
        skipped_reason="stopped" if ok else "stop_failed",
        details="Stop operation submitted" if ok else "Stop operation failed",
    )
