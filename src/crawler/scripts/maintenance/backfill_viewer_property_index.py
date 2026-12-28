"""
ViewerPropertyIndex 初期バックフィル・再同期スクリプト (Issue #2504)

公開中（is_published=True, duplicate_of__isnull=True）の PropertyEvaluation を
チャンク単位で読み出し、ViewerPropertyIndex へ安全に同期する。
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path
from typing import Any

_CRAWLER_DIR = Path(__file__).resolve().parents[2]
if str(_CRAWLER_DIR) not in sys.path:
    sys.path.insert(0, str(_CRAWLER_DIR))

from realestateSettings import configure

configure()

from django.db import close_old_connections
from package.ml.viewer_index_sync import bulk_sync_viewer_index
from package.models.evaluation import PropertyEvaluation
from package.site_registry import SiteRegistry

logger = logging.getLogger(__name__)


def _fetch_props_for_batch(evaluations: list[PropertyEvaluation]) -> dict[int, Any]:
    grouped: dict[tuple[str, str], list[PropertyEvaluation]] = {}
    for ev in evaluations:
        key = ((ev.company or "").strip().lower(), (ev.property_type or "").strip().lower())
        grouped.setdefault(key, []).append(ev)

    resolved: dict[int, Any] = {}
    for (company, ptype), group_evals in grouped.items():
        model_cls = SiteRegistry.resolve_model_class(company, ptype)
        if model_cls is None:
            continue
        ids = [ev.property_id for ev in group_evals if ev.property_id is not None]
        by_pk = {obj.pk: obj for obj in model_cls.objects.filter(pk__in=ids)} if ids else {}
        missing = []
        for ev in group_evals:
            if ev.property_id in by_pk:
                resolved[ev.id] = by_pk[ev.property_id]
            elif ev.property_url:
                missing.append(ev)
        if missing:
            by_url = {
                obj.pageUrl: obj
                for obj in model_cls.objects.filter(pageUrl__in=[e.property_url for e in missing])
            }
            for ev in missing:
                if ev.property_url in by_url:
                    resolved[ev.id] = by_url[ev.property_url]
    return resolved


def backfill_viewer_index(
    *,
    batch_size: int = 500,
    limit: int | None = None,
    company: str | None = None,
    start_id: int = 0,
    recommended_only: bool = False,
    progress_state: dict[str, int] | None = None,
) -> int:
    """公開中の評価レコードを ViewerPropertyIndex へバックフィル同期する。"""
    qs = PropertyEvaluation.objects.filter(
        is_published=True,
        duplicate_of__isnull=True,
    ).order_by("id")
    if company:
        qs = qs.filter(company=company.strip().lower())
    if recommended_only:
        qs = qs.filter(is_slack_notified=True)

    total_synced = 0
    last_id = max(0, int(start_id))
    while True:
        remaining = (limit - total_synced) if limit is not None else batch_size
        if remaining <= 0:
            break
        fetch_size = min(batch_size, remaining)
        batch = list(qs.filter(id__gt=last_id)[:fetch_size])
        if not batch:
            break
        last_id = batch[-1].id
        prop_map = _fetch_props_for_batch(batch)
        synced = bulk_sync_viewer_index(batch, prop_map, batch_size=batch_size)
        total_synced += synced
        if progress_state is not None:
            progress_state["synced"] = total_synced
            progress_state["last_id"] = last_id
        logger.info("Synced %d rows (total=%d, last_id=%d)", synced, total_synced, last_id)
        close_old_connections()

    return total_synced


def main() -> int:
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO"),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    parser = argparse.ArgumentParser(description="Backfill ViewerPropertyIndex from PropertyEvaluation")
    parser.add_argument("--batch-size", type=int, default=500, help="Chunk size per DB roundtrip")
    parser.add_argument("--limit", type=int, default=None, help="Maximum evaluations to process")
    parser.add_argument("--company", type=str, default=None, help="Filter by specific company code")
    parser.add_argument("--start-id", type=int, default=0, help="Resume strictly after this PropertyEvaluation ID")
    parser.add_argument(
        "--recommended-only",
        action="store_true",
        help="Sync only Slack-notified (daily bargain pick) evaluations",
    )
    args = parser.parse_args()

    from package.utils.periodic_progress_reporter import PeriodicProgressReporter

    progress_state: dict[str, int] = {"synced": 0, "last_id": max(0, int(args.start_id))}
    with PeriodicProgressReporter(
        job_name="backfill_viewer_property_index",
        status_provider=lambda: dict(progress_state),
    ):
        total = backfill_viewer_index(
            batch_size=max(1, args.batch_size),
            limit=args.limit,
            company=args.company,
            start_id=args.start_id,
            recommended_only=args.recommended_only,
            progress_state=progress_state,
        )
    logger.info("Backfill completed: total_synced=%d", total)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
