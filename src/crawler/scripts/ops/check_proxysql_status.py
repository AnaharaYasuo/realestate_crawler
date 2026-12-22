#!/usr/bin/env python3
"""Pure-Python ProxySQL Instance and Safety Status Checker.

Provides a standalone CLI to inspect the status of the shared ProxySQL GCE instance
(proxysql-instance-prod) and its safety conditions without relying on the gcloud CLI.

Usage:
    python3 src/crawler/scripts/ops/check_proxysql_status.py [--zone asia-northeast1-a] [--instance proxysql-instance-prod] [--verbose]
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path

# Ensure package is on sys.path
_CRAWLER_ROOT = Path(__file__).resolve().parents[2]
if str(_CRAWLER_ROOT) not in sys.path:
    sys.path.insert(0, str(_CRAWLER_ROOT))

from package.utils.gcp_iap_tunnel import GceRestClient
from package.utils.proxysql_safety import (
    DEFAULT_INSTANCE_NAME,
    DEFAULT_ZONE,
    safe_check_and_stop_proxysql,
)

logger = logging.getLogger("check_proxysql_status")


def _resolve_project_id() -> str:
    """Resolve GCP project ID from credentials or environment."""
    for env_var in ("GCP_PROJECT", "GOOGLE_CLOUD_PROJECT", "CLOUDSDK_CORE_PROJECT"):
        val = os.getenv(env_var, "").strip()
        if val:
            return val

    cred_path = os.getenv("GOOGLE_APPLICATION_CREDENTIALS", "/tmp/gcp_sa.json").strip()
    if cred_path and os.path.isfile(cred_path):
        try:
            with open(cred_path, encoding="utf-8") as f:
                data = json.load(f)
                project_id = data.get("project_id", "").strip()
                if project_id:
                    return project_id
        except Exception as e:
            logger.debug("Failed to read project_id from %s: %s", cred_path, e)

    return "realestate-crawler"


def get_proxysql_status(
    project_id: str | None = None,
    zone: str = DEFAULT_ZONE,
    instance_name: str = DEFAULT_INSTANCE_NAME,
) -> str:
    """Query GCE instance status via Pure-Python REST client (no gcloud)."""
    pid = project_id or _resolve_project_id()
    client = GceRestClient()
    return client.get_instance_status(pid, zone, instance_name)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Check ProxySQL GCE instance status and safety metrics using Pure-Python (no gcloud)."
    )
    parser.add_argument("--project", default=None, help="GCP project ID (default: auto-detected)")
    parser.add_argument("--zone", default=DEFAULT_ZONE, help=f"GCE zone (default: {DEFAULT_ZONE})")
    parser.add_argument("--instance", default=DEFAULT_INSTANCE_NAME, help=f"GCE instance name (default: {DEFAULT_INSTANCE_NAME})")
    parser.add_argument("--check-safety", action="store_true", help="Also evaluate the 3 safety conditions for stopping")
    parser.add_argument("--verbose", "-v", action="store_true", help="Enable verbose logging")

    args = parser.parse_args()

    log_level = logging.DEBUG if args.verbose else logging.INFO
    logging.basicConfig(level=log_level, format="%(asctime)s [%(levelname)s] %(message)s")

    try:
        status = get_proxysql_status(args.project, args.zone, args.instance)
        print(f"ProxySQL instance '{args.instance}' status: {status}")

        if args.check_safety:
            print("\nEvaluating 3 safety conditions for ProxySQL...")
            safety_res = safe_check_and_stop_proxysql(dry_run=True)
            print(f"Safety Gate Verdict: stopped={safety_res.stopped}, skipped_reason={safety_res.skipped_reason}")
            print(f"Details: {safety_res.details}")
            if safety_res.active_jobs is not None:
                print(f"Active Cloud Run Jobs: {safety_res.active_jobs}")
            if safety_res.traffic_bytes is not None:
                print(f"Recent Network Traffic: {safety_res.traffic_bytes} bytes")
            print(f"Active External DB Connections: {safety_res.active_db_conns}")

        return 0
    except Exception as e:
        logger.error("Failed to query ProxySQL status: %s", e)
        print(f"ERROR: Failed to query ProxySQL status: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
