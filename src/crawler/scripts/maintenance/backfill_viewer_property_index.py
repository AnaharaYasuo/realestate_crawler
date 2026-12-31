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
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

_CRAWLER_DIR = Path(__file__).resolve().parents[2]
if str(_CRAWLER_DIR) not in sys.path:
    sys.path.insert(0, str(_CRAWLER_DIR))

from realestateSettings import configure

configure()

from django.db import (
    InterfaceError,
    OperationalError,
    close_old_connections,
    connection,
)
from package.ml.viewer_index_sync import bulk_sync_viewer_index
from package.models.evaluation import PropertyEvaluation
from package.site_registry import SiteRegistry

logger = logging.getLogger(__name__)
_T = TypeVar("_T")


def _execute_with_db_retry(
    fn: Callable[[], _T],
    *,
    label: str = "viewer_index_query",
    max_retries: int = 3,
    base_delay: float = 2.0,
) -> _T:
    """DB 一時切断 (OperationalError 2013/2006 等) 時に接続をリセットして指数バックオフ再試行する (Issue #2753)。"""
    last_exc: Exception | None = None
    for attempt in range(max_retries):
        try:
            return fn()
        except (OperationalError, InterfaceError) as exc:
            last_exc = exc
            logger.warning(
                "[ViewerIndexSync] Transient DB error during %s (attempt %d/%d): %s",
                label,
                attempt + 1,
                max_retries,
                exc,
            )
            try:
                close_old_connections()
                connection.close()
            except Exception as close_exc:  # noqa: BLE001
                logger.debug("Ignoring connection close error during retry: %s", close_exc)
            if attempt + 1 < max_retries:
                time.sleep(base_delay * (2**attempt))
    if last_exc is not None:
        raise last_exc
    raise RuntimeError(f"Unexpected retry termination for {label}")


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


def _sync_queryset_in_chunks(
    qs,
    *,
    batch_size: int = 100,
    limit: int | None = None,
    start_id: int = 0,
    progress_state: dict[str, int] | None = None,
) -> int:
    """PropertyEvaluation QuerySet を ID カーソルでチャンク読込し、bulk_sync_viewer_index で同期する。"""
    total_synced = 0
    last_id = max(0, int(start_id))
    while True:
        remaining = (limit - total_synced) if limit is not None else batch_size
        if remaining <= 0:
            break
        fetch_size = min(batch_size, remaining)
        batch = _execute_with_db_retry(
            lambda lid=last_id, fsz=fetch_size: list(qs.filter(id__gt=lid)[:fsz]),
            label=f"sync_chunk(id>{last_id})",
        )
        if not batch:
            break
        last_id = batch[-1].id
        prop_map = _execute_with_db_retry(
            lambda b=batch: _fetch_props_for_batch(b),
            label=f"fetch_props(last_id={last_id})",
        )
        synced = _execute_with_db_retry(
            lambda b=batch, pm=prop_map: bulk_sync_viewer_index(b, pm, batch_size=batch_size),
            label=f"bulk_sync(last_id={last_id})",
        )
        total_synced += synced
        if progress_state is not None:
            progress_state["synced"] = total_synced
            progress_state["last_id"] = last_id
        logger.info("Synced %d rows (total=%d, last_id=%d)", synced, total_synced, last_id)
        close_old_connections()

    return total_synced


def backfill_viewer_index(
    *,
    batch_size: int = 100,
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

    return _sync_queryset_in_chunks(
        qs,
        batch_size=batch_size,
        limit=limit,
        start_id=start_id,
        progress_state=progress_state,
    )


def _reconcile_delisted_condition(ViewerPropertyIndex, cond_kwargs: dict[str, Any], ts, chunk_limit: int) -> int:
    """JOIN による全件スキャン（120s タイムアウト / MySQL 2013）を避けるため、
    ViewerPropertyIndex を PK ウィンドウ単位で分割走査し、PropertyEvaluation を id__in で照合する (Issue #2772)。
    """
    eval_cond = {k.removeprefix("evaluation__"): v for k, v in cond_kwargs.items()}
    scan_window = max(chunk_limit * 10, 2000)
    total_updated = 0
    last_pk = 0
    while True:
        window_rows = _execute_with_db_retry(
            lambda lp=last_pk: list(
                ViewerPropertyIndex.objects.filter(is_published=True, pk__gt=lp)
                .order_by("pk")
                .values_list("pk", "evaluation_id")[:scan_window]
            ),
            label=f"delist_window({cond_kwargs}, pk>{last_pk})",
        )
        if not window_rows:
            break
        last_pk = window_rows[-1][0]
        eval_to_pk = {eval_id: pk for pk, eval_id in window_rows if eval_id is not None}
        if not eval_to_pk:
            continue
        eval_ids = list(eval_to_pk.keys())
        matched_eval_ids = _execute_with_db_retry(
            lambda eids=eval_ids: list(
                PropertyEvaluation.objects.filter(id__in=eids, **eval_cond).values_list("id", flat=True)
            ),
            label=f"delist_eval_lookup({eval_cond}, count={len(eval_ids)})",
        )
        matched_pks = [eval_to_pk[eid] for eid in matched_eval_ids if eid in eval_to_pk]
        for idx in range(0, len(matched_pks), chunk_limit):
            sub_pks = matched_pks[idx : idx + chunk_limit]
            updated = _execute_with_db_retry(
                lambda pks=sub_pks: ViewerPropertyIndex.objects.filter(pk__in=pks, is_published=True).update(
                    is_published=False, delisted_at=ts, synced_at=ts
                ),
                label=f"delist_update(last_pk={sub_pks[-1]})",
            )
            total_updated += int(updated)
        close_old_connections()
    return total_updated


def reconcile_delisted_viewer_index(*, now_utc=None, batch_size: int = 100) -> int:
    """掲載終了または名寄せ重複統合された PropertyEvaluation を ViewerPropertyIndex へチャンク単位で反映する (Issue #2615, #2635, #2753)。"""
    import datetime

    from package.models.viewer import ViewerPropertyIndex

    ts = now_utc or datetime.datetime.now(datetime.UTC)
    chunk_limit = max(1, int(batch_size))
    total_updated = 0
    for cond in ({"evaluation__is_published": False}, {"evaluation__duplicate_of__isnull": False}):
        total_updated += _reconcile_delisted_condition(ViewerPropertyIndex, cond, ts, chunk_limit)
    logger.info("Reconciled delisted/duplicated ViewerPropertyIndex rows: %d", total_updated)
    return total_updated


def sync_missing_or_revived_viewer_index(
    *,
    batch_size: int = 100,
    company: str | None = None,
    progress_state: dict[str, int] | None = None,
) -> int:
    """未登録・復活（名寄せ昇格・再掲載・オンデマンド評価）レコードを LEFT JOIN で漏れなく回収同期する (Issue #2615)。"""
    from django.db.models import Q

    qs = (
        PropertyEvaluation.objects.filter(
            is_published=True,
            duplicate_of__isnull=True,
        )
        .filter(Q(viewer_index__isnull=True) | Q(viewer_index__is_published=False))
        .order_by("id")
    )
    if company:
        qs = qs.filter(company=company.strip().lower())
    return _sync_queryset_in_chunks(qs, batch_size=batch_size, progress_state=progress_state)


def sync_delta_viewer_index(
    *,
    lookback_hours: int = 36,
    batch_size: int = 100,
    company: str | None = None,
    now_utc=None,
    progress_state: dict[str, int] | None = None,
) -> int:
    """直近 N 時間に更新された評価・再クロール・Slack 配信・値下げ履歴の差分を一括 Upsert する (Issue #2615)。"""
    import datetime

    from django.db.models import Q
    from package.models.evaluation import PropertyPriceHistory

    ts = now_utc or datetime.datetime.now(datetime.UTC)
    since = ts - datetime.timedelta(hours=max(1, int(lookback_hours)))

    recent_price_urls = list(
        PropertyPriceHistory.objects.filter(recorded_at__gte=since)
        .values_list("property_url", flat=True)
        .distinct()
    )
    delta_q = (
        Q(analyzed_at__gte=since)
        | Q(last_recrawled_at__gte=since)
        | Q(slack_notified_at__gte=since)
    )
    if recent_price_urls:
        delta_q |= Q(property_url__in=recent_price_urls)

    qs = (
        PropertyEvaluation.objects.filter(
            is_published=True,
            duplicate_of__isnull=True,
        )
        .filter(delta_q)
        .order_by("id")
    )
    if company:
        qs = qs.filter(company=company.strip().lower())
    return _sync_queryset_in_chunks(qs, batch_size=batch_size, progress_state=progress_state)


def increment_stale_days_on_market(*, now_utc=None, batch_size: int = 100) -> int:
    """当日 JST 未同期の公開中 ViewerPropertyIndex に対し days_on_market をチャンク単位で冪等に +1 加算する (Issue #2615, #2635)。"""
    import datetime

    from django.db.models import F
    from package.models.viewer import ViewerPropertyIndex

    ts = now_utc or datetime.datetime.now(datetime.UTC)
    jst = datetime.timezone(datetime.timedelta(hours=9))
    start_of_today_utc = ts.astimezone(jst).replace(
        hour=0, minute=0, second=0, microsecond=0
    ).astimezone(datetime.UTC)

    chunk_limit = max(1, int(batch_size))
    total_updated = 0
    last_pk = 0
    base_qs = ViewerPropertyIndex.objects.filter(
        is_published=True,
        days_on_market__isnull=False,
        synced_at__lt=start_of_today_utc,
    ).order_by("pk")
    while True:
        chunk_pks = list(base_qs.filter(pk__gt=last_pk).values_list("pk", flat=True)[:chunk_limit])
        if not chunk_pks:
            break
        last_pk = chunk_pks[-1]
        updated = ViewerPropertyIndex.objects.filter(
            pk__in=chunk_pks,
            synced_at__lt=start_of_today_utc,
        ).update(days_on_market=F("days_on_market") + 1, synced_at=ts)
        total_updated += int(updated)
        close_old_connections()
    logger.info("Incremented days_on_market for %d stale rows", total_updated)
    return total_updated


def run_daily_delta_sync(
    *,
    lookback_hours: int = 36,
    batch_size: int = 100,
    company: str | None = None,
    now_utc=None,
    progress_state: dict[str, int] | None = None,
) -> dict[str, int]:
    """漏れゼロ3段構成の日次差分同期（掲載終了反映 → 未登録/復活回収 → 4条件差分Upsert → 掲載日数加算）を実行する。"""
    delisted = reconcile_delisted_viewer_index(now_utc=now_utc)
    missing_or_revived = sync_missing_or_revived_viewer_index(
        batch_size=batch_size,
        company=company,
        progress_state=progress_state,
    )
    delta_synced = sync_delta_viewer_index(
        lookback_hours=lookback_hours,
        batch_size=batch_size,
        company=company,
        now_utc=now_utc,
        progress_state=progress_state,
    )
    days_incremented = increment_stale_days_on_market(now_utc=now_utc)
    return {
        "delisted": delisted,
        "missing_or_revived": missing_or_revived,
        "delta_synced": delta_synced,
        "days_incremented": days_incremented,
    }


def main() -> int:
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO"),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    parser = argparse.ArgumentParser(description="Backfill or delta-sync ViewerPropertyIndex from PropertyEvaluation")
    parser.add_argument(
        "--mode",
        type=str,
        choices=["full", "delta"],
        default="full",
        help="Sync mode: 'full' (full backfill/reconcile) or 'delta' (3-tier daily incremental sync)",
    )
    parser.add_argument("--lookback-hours", type=int, default=36, help="Delta sync lookback window in hours")
    parser.add_argument("--batch-size", type=int, default=100, help="Chunk size per DB roundtrip (default: 100)")
    parser.add_argument("--limit", type=int, default=None, help="Maximum evaluations to process (full mode)")
    parser.add_argument("--company", type=str, default=None, help="Filter by specific company code")
    parser.add_argument("--start-id", type=int, default=0, help="Resume strictly after this PropertyEvaluation ID")
    parser.add_argument(
        "--recommended-only",
        action="store_true",
        help="Sync only Slack-notified (daily bargain pick) evaluations (full mode)",
    )
    args = parser.parse_args()

    from package.utils.periodic_progress_reporter import PeriodicProgressReporter

    progress_state: dict[str, int] = {"synced": 0, "last_id": max(0, int(args.start_id))}
    with PeriodicProgressReporter(
        job_name=f"backfill_viewer_property_index_{args.mode}",
        status_provider=lambda: dict(progress_state),
    ):
        if args.mode == "delta":
            stats = run_daily_delta_sync(
                lookback_hours=max(1, args.lookback_hours),
                batch_size=max(1, args.batch_size),
                company=args.company,
                progress_state=progress_state,
            )
            logger.info("Daily delta sync completed: %s", stats)
            return 0

        if not args.recommended_only and args.start_id == 0 and args.limit is None and not args.company:
            reconcile_delisted_viewer_index()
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
