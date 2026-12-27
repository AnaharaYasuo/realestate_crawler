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


def _is_external_connection(row: tuple[object, ...], max_idle_sec: int | None = None) -> tuple[bool, str]:
    """Check if a SHOW PROCESSLIST row represents an active external connection.

    Issue #2531: Any connection from a non-system user (even in Sleep state) indicates
    an active session, developer interactive session, or worker pool from another job.
    Never terminate ProxySQL if such connections exist unless max_idle_sec is explicitly provided.
    """
    u = str(row[1] if len(row) > 1 else "").strip().lower()
    cmd = str(row[4] if len(row) > 4 else "").strip()
    elapsed_time = int(row[5]) if len(row) > 5 and row[5] is not None else 0
    if u in SYSTEM_DB_USERS or cmd == "Binlog Dump":
        return False, ""
    if max_idle_sec is not None and cmd == "Sleep" and elapsed_time > max_idle_sec:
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
    max_idle_sec: int | None = None,
) -> tuple[int, str]:
    """Inspect active external DB connections via SHOW PROCESSLIST (Issue #2372, #2531).

    Fail-closed principle: Returns count=-1 on connection error, unconfigured credentials,
    or missing driver so safety gates will NEVER stop ProxySQL when status cannot be confirmed.

    Returns:
        tuple[int, str]: (count of active external connections or -1 on error, description/error message)
    """
    params = _get_db_conn_params(host, port, user, password, db)
    if params is None:
        return -1, "DB credentials not fully configured; cannot verify active DB connections (fail-closed)"
    db_host, db_port, db_user, db_password, db_name = params

    try:
        import MySQLdb
    except ImportError:
        return -1, "MySQLdb not installed; cannot verify active DB connections (fail-closed)"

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
        return -1, f"Failed to query DB SHOW PROCESSLIST: {e}"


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


def check_active_db_connections_with_fallback(
    host: str | None = None,
    port: int | None = None,
    user: str | None = None,
    password: str | None = None,
    db: str | None = None,
    max_idle_sec: int | None = None,
    project_id: str | None = None,
    zone: str | None = None,
    instance_name: str | None = None,
) -> tuple[int, str]:
    """Inspect active external DB connections, with fail-closed guarantee (Issue #2531).

    If direct local connection fails (e.g. self-started tunnel already closed),
    attempts to establish a temporary pure-Python IAP tunnel to verify DB processlist
    before failing closed.
    """
    count, desc = check_active_db_connections(
        host=host, port=port, user=user, password=password, db=db, max_idle_sec=max_idle_sec
    )
    if count >= 0:
        return count, desc

    # Attempt automatic pure-Python IAP tunnel fallback if local port is unreachable
    target_host = host or os.environ.get("DB_HOST", "127.0.0.1")
    if target_host in ("127.0.0.1", "localhost"):
        try:
            from package.utils.gcp_iap_tunnel import (
                GceRestClient,
                PurePythonIapTunnelServer,
            )

            proj = project_id or os.getenv("GCP_PROJECT") or os.getenv("GOOGLE_CLOUD_PROJECT", "sumifu")
            inst_zone = zone or os.getenv("PROXYSQL_ZONE", "asia-northeast1-a")
            inst_name = instance_name or os.getenv("PROXYSQL_INSTANCE_NAME", "proxysql-instance-prod")

            client = GceRestClient(proj)
            if client.is_authenticated():
                temp_port = 16033
                tunnel = PurePythonIapTunnelServer(
                    client=client,
                    project=proj,
                    zone=inst_zone,
                    instance=inst_name,
                    remote_port=6033,
                    local_host="127.0.0.1",
                    local_port=temp_port,
                )
                tunnel.start()
                try:
                    import time
                    time.sleep(1.0)
                    t_count, t_desc = check_active_db_connections(
                        host="127.0.0.1",
                        port=temp_port,
                        user=user,
                        password=password,
                        db=db,
                        max_idle_sec=max_idle_sec,
                    )
                    if t_count >= 0:
                        return t_count, f"[via fallback IAP tunnel] {t_desc}"
                finally:
                    tunnel.stop()
        except Exception as tunnel_e:  # noqa: BLE001
            logger.debug("Fallback IAP tunnel inspection failed: %s", tunnel_e)

    return count, desc


def _evaluate_jobs_safety(project_id: str, zone: str) -> SafeStopResult | None:
    """Evaluates Condition 1: Active Cloud Run Jobs."""
    region = "-".join(zone.split("-")[:2]) if zone else "asia-northeast1"
    active_jobs, job_err = _get_active_cloud_run_jobs(project_id, region)
    if job_err:
        logger.warning(
            "ProxySQL stop skipped: Cloud Run jobs inspection failed (%s). Failing-closed to protect potential running jobs.",
            job_err,
        )
        return SafeStopResult(
            stopped=False,
            skipped_reason="job_check_failed",
            details=job_err,
        )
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
    return None


def _evaluate_traffic_safety(
    project_id: str,
    zone: str,
    instance_name: str,
    *,
    window_sec: float,
    threshold_bytes: int,
) -> tuple[SafeStopResult | None, int | None]:
    """Evaluates Condition 2: Network Traffic."""
    traffic_bytes, traffic_err = _get_network_traffic_bytes(
        project_id, zone, instance_name, window_sec=window_sec
    )
    if traffic_bytes is None:
        logger.warning(
            "ProxySQL stop skipped: network traffic inspection failed (%s). Failing-closed to protect active sessions.",
            traffic_err,
        )
        return (
            SafeStopResult(
                stopped=False,
                skipped_reason="traffic_unknown",
                details=traffic_err or "Unknown traffic",
            ),
            None,
        )
    if traffic_bytes >= threshold_bytes:
        traffic_mb = traffic_bytes / (1024 * 1024)
        logger.warning(
            "ProxySQL stop skipped: active network traffic detected (%.2f MB >= 1MB in last %ds)",
            traffic_mb,
            int(window_sec),
        )
        return (
            SafeStopResult(
                stopped=False,
                skipped_reason="active_traffic",
                details=f"{traffic_mb:.2f} MB received in last {int(window_sec)}s",
                traffic_bytes=traffic_bytes,
            ),
            traffic_bytes,
        )
    return None, traffic_bytes


def _evaluate_db_conns_safety(
    project_id: str,
    zone: str,
    instance_name: str,
    *,
    max_idle_sec: int | None,
) -> tuple[SafeStopResult | None, int]:
    """Evaluates Condition 3: Active External DB Connections."""
    active_db_conns, db_desc = check_active_db_connections_with_fallback(
        max_idle_sec=max_idle_sec,
        project_id=project_id,
        zone=zone,
        instance_name=instance_name,
    )
    if active_db_conns < 0:
        logger.warning(
            "ProxySQL stop skipped: DB connection check failed (%s). Failing-closed to protect potential active sessions.",
            db_desc,
        )
        return (
            SafeStopResult(
                stopped=False,
                skipped_reason="db_check_failed",
                details=db_desc,
                active_db_conns=active_db_conns,
            ),
            active_db_conns,
        )
    if active_db_conns > 0:
        logger.warning(
            "ProxySQL stop skipped: active external DB connections detected (%d connections: %s)",
            active_db_conns,
            db_desc,
        )
        return (
            SafeStopResult(
                stopped=False,
                skipped_reason="active_db_connections",
                details=db_desc,
                active_db_conns=active_db_conns,
            ),
            active_db_conns,
        )
    return None, active_db_conns


def safe_check_and_stop_proxysql(
    project_id: str | None = None,
    zone: str | None = None,
    instance_name: str | None = None,
    *,
    skip_traffic_check: bool = False,
    dry_run: bool = False,
    traffic_threshold_bytes: int = DEFAULT_TRAFFIC_THRESHOLD_BYTES,
    traffic_window_sec: float = DEFAULT_TRAFFIC_WINDOW_SEC,
    max_idle_sec: int | None = None,
) -> SafeStopResult:
    """Enforces the 3-condition mechanical safety gate before stopping ProxySQL (Issue #2372, #2531).

    Fail-closed & other-session protection principles:
    - Never stop ProxySQL if other sessions (agents, developers, runners) are connected.
    - If any condition check fails or cannot be verified, stop is strictly REJECTED.

    Conditions evaluated before stopping:
    1. Cloud Run Jobs: No active executions (check failure -> reject stop)
    2. Network Traffic: Received bytes in the last traffic_window_sec < traffic_threshold_bytes (1MB)
    3. DB Connections: Zero active non-system client connections (check failure -> reject stop)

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
    job_gate_result = _evaluate_jobs_safety(proj, inst_zone)
    if job_gate_result is not None:
        return job_gate_result

    # Condition 2: Network Traffic check (unless explicitly bypassed)
    if not skip_traffic_check:
        traffic_gate_result, _ = _evaluate_traffic_safety(
            proj,
            inst_zone,
            inst_name,
            window_sec=traffic_window_sec,
            threshold_bytes=traffic_threshold_bytes,
        )
        if traffic_gate_result is not None:
            return traffic_gate_result

    # Condition 3: Active External DB Connections (SHOW PROCESSLIST)
    db_gate_result, _ = _evaluate_db_conns_safety(
        proj,
        inst_zone,
        inst_name,
        max_idle_sec=max_idle_sec,
    )
    if db_gate_result is not None:
        return db_gate_result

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
