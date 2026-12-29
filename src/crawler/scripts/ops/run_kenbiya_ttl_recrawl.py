"""Dedicated local-only runner for Kenbiya 14-day TTL-expired property recrawl (Issue #2349).

Kenbiya returns HTTP 503 to cloud/datacenter IP ranges and relies on the local
GL.iNet router PPPoE proxy rotation. This script runs Kenbiya TTL-expired
recrawls independently on the local machine while reusing the shared core
engine in ``run_ttl_expired_recrawl``.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path

_CUR_FILE = Path(__file__).resolve()
for _parent in _CUR_FILE.parents:
    if (_parent / "setup_env.py").exists():
        if str(_parent) not in sys.path:
            sys.path.insert(0, str(_parent))
        break

from scripts.ops import run_ttl_expired_recrawl as ttl_recrawl  # noqa: E402

logger = logging.getLogger(__name__)

KENBIYA_COMPANY = "kenbiya"
DEFAULT_KENBIYA_COMPANY_RATIO_QUOTA: int | None = None
DEFAULT_KENBIYA_CONCURRENCY = 1
DEFAULT_KENBIYA_DB_CONCURRENCY = 4
DEFAULT_KENBIYA_DB_BATCH_SIZE = 50


def _ensure_router_pppoe_reconnected() -> None:
    """Reconnect local router PPPoE proxies before live Kenbiya TTL recrawl."""
    try:
        from package.utils.router_controller import ensure_router_pppoe_reconnected

        ensure_router_pppoe_reconnected()
    except Exception as exc:
        logger.warning("[KenbiyaTTLRecrawl] Router PPPoE reconnect helper warning: %s", exc)


def _ensure_router_pppoe_disconnected() -> None:
    """Disconnect local router PPPoE proxies after Kenbiya TTL recrawl exits."""
    try:
        from package.utils.router_controller import ensure_router_pppoe_disconnected

        ensure_router_pppoe_disconnected()
    except Exception as exc:
        logger.warning("[KenbiyaTTLRecrawl] Router PPPoE disconnect helper warning: %s", exc)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Dedicated local runner for Kenbiya TTL-expired direct-URL recrawl (with router PPPoE lifecycle)."
    )
    parser.add_argument(
        "--ttl-days",
        type=int,
        default=int(os.getenv("DIFFERENTIAL_TTL_DAYS", str(ttl_recrawl.DEFAULT_TTL_DAYS))),
        help=f"Detail freshness TTL in days (default: {ttl_recrawl.DEFAULT_TTL_DAYS}).",
    )
    parser.add_argument(
        "--company-ratio-quota",
        type=int,
        default=DEFAULT_KENBIYA_COMPANY_RATIO_QUOTA,
        help="Optional ratio cap dividing Kenbiya expired count per day (default: None = all expired targets).",
    )
    parser.add_argument(
        "--daily-quota",
        type=int,
        default=None,
        help="Optional hard cap on daily Kenbiya TTL targets.",
    )
    parser.add_argument(
        "--company-quota",
        type=int,
        default=None,
        help="Optional fixed max target count for Kenbiya.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Maximum number of expired URLs to crawl (for smoke testing).",
    )
    parser.add_argument(
        "--playwright-concurrency",
        type=int,
        default=DEFAULT_KENBIYA_CONCURRENCY,
        help=f"Concurrent Playwright workers for Kenbiya (default: {DEFAULT_KENBIYA_CONCURRENCY}).",
    )
    parser.add_argument(
        "--db-concurrency",
        type=int,
        default=DEFAULT_KENBIYA_DB_CONCURRENCY,
        help=f"Parallel Django ORM persistence threads (default: {DEFAULT_KENBIYA_DB_CONCURRENCY}).",
    )
    parser.add_argument(
        "--db-batch-size",
        type=int,
        default=DEFAULT_KENBIYA_DB_BATCH_SIZE,
        help=f"Buffered items per bulk DB flush (default: {DEFAULT_KENBIYA_DB_BATCH_SIZE}).",
    )
    parser.add_argument(
        "--timeout-sec",
        type=int,
        default=ttl_recrawl.DEFAULT_TIMEOUT_SEC,
        help=f"Per-URL timeout seconds (default: {ttl_recrawl.DEFAULT_TIMEOUT_SEC}).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Only query and print Kenbiya TTL-expired target counts without fetching URLs.",
    )
    parser.add_argument(
        "--ensure-local-prod-infra",
        action="store_true",
        help="Ensure GCE ProxySQL is RUNNING and open headless IAP tunnel (127.0.0.1:6033).",
    )
    parser.add_argument(
        "--stop-at-jst",
        type=str,
        default=None,
        help="Gracefully stop popping new URLs and flush pending DB batch at HH:MM Asia/Tokyo.",
    )
    parser.add_argument(
        "--stop-proxysql-on-exit",
        action="store_true",
        help="Invoke ensure_resources_stopped.py --skip-traffic-check on exit.",
    )
    parser.add_argument(
        "--no-stop-proxysql-on-exit",
        action="store_true",
        help="Do not stop ProxySQL on exit even if started by this script.",
    )
    parser.add_argument(
        "--no-router-pppoe",
        action="store_true",
        help="Skip local router PPPoE reconnect/disconnect lifecycle management.",
    )
    parser.add_argument(
        "--infra-backend",
        choices=("python",),
        default="python",
        help="Infra control backend for GCE/IAP tunnel (pure-Python Compute Engine REST API & IAP WebSocket v4).",
    )
    return parser


def _resolve_memory_safe_playwright_concurrency(requested: int) -> int:
    """Clamp requested Playwright concurrency to live OS memory headroom to avoid OOM/DWM crashes."""
    from package.utils.resource_limiter import (
        compute_dynamic_playwright_slots,
        count_running_playwright_browsers,
        detect_memory_headroom_mb,
    )

    req = max(1, int(requested))
    headroom_mb = detect_memory_headroom_mb()
    if headroom_mb is None:
        return req
    safe_slots = compute_dynamic_playwright_slots(
        requested_max=req,
        avail_mb=headroom_mb,
        active_external_browsers=count_running_playwright_browsers(),
    )
    effective = max(1, safe_slots)
    if effective < req:
        logger.warning(
            "[KenbiyaTTLRecrawl] Clamped --playwright-concurrency %d -> %d based on live memory headroom (%dMB).",
            req,
            effective,
            headroom_mb,
        )
    return effective


def build_recrawl_namespace(args: argparse.Namespace) -> argparse.Namespace:
    """Convert Kenbiya-specific CLI args into a run_ttl_expired_recrawl Namespace."""
    safe_pw_concurrency = _resolve_memory_safe_playwright_concurrency(args.playwright_concurrency)
    return argparse.Namespace(
        ttl_days=args.ttl_days,
        company=KENBIYA_COMPANY,
        exclude_company=None,
        include_kenbiya=True,
        skip_portals=False,
        limit=args.limit,
        daily_quota=args.daily_quota,
        company_quota=args.company_quota,
        company_ratio_quota=args.company_ratio_quota,
        concurrency=DEFAULT_KENBIYA_CONCURRENCY,
        domain_concurrency=DEFAULT_KENBIYA_CONCURRENCY,
        weak_domain_concurrency=DEFAULT_KENBIYA_CONCURRENCY,
        playwright_concurrency=safe_pw_concurrency,
        db_concurrency=args.db_concurrency,
        db_batch_size=args.db_batch_size,
        timeout_sec=args.timeout_sec,
        dry_run=args.dry_run,
        ensure_local_prod_infra=args.ensure_local_prod_infra,
        stop_at_jst=args.stop_at_jst,
        stop_proxysql_on_exit=args.stop_proxysql_on_exit,
        no_stop_proxysql_on_exit=args.no_stop_proxysql_on_exit,
        infra_backend=args.infra_backend,
    )


def _execute_recrawl(recrawl_args: argparse.Namespace) -> dict:
    if recrawl_args.ensure_local_prod_infra:
        with ttl_recrawl.LocalProdInfraContext(
            stop_if_idle_on_exit=not recrawl_args.no_stop_proxysql_on_exit,
            force_stop_proxysql_on_exit=bool(
                recrawl_args.stop_proxysql_on_exit and not recrawl_args.no_stop_proxysql_on_exit
            ),
            infra_backend=recrawl_args.infra_backend,
        ):
            return ttl_recrawl._run_job_body(recrawl_args)
    return ttl_recrawl._run_job_body(recrawl_args)


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    args = build_arg_parser().parse_args(argv)
    recrawl_args = build_recrawl_namespace(args)
    manage_pppoe = not args.dry_run and not args.no_router_pppoe

    if manage_pppoe:
        _ensure_router_pppoe_reconnected()
    try:
        summary = _execute_recrawl(recrawl_args)
    finally:
        if manage_pppoe:
            _ensure_router_pppoe_disconnected()

    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
