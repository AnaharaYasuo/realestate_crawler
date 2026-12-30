"""
Issue #2671 (Phase 1): PropertyEvaluation 永続 SSOT 列の安全バックフィルスクリプト

1. 旧 viewer_property_index を【読み取り専用】でチャンク参照し、26 個の表示・派生属性を
   property_evaluation へ一括コピーする（viewer_property_index には一切書き込まない）。
2. property_price_history から latest_price_changed_at / price_drop_count / latest_price_drop_man を補完する。
3. first_seen_at が未設定 (NULL) の property_evaluation に対し、days_on_market 逆算 /
   最古 property_price_history.recorded_at / analyzed_at / 現在時刻の優先順で安全補完する。
4. 30 分間隔 PeriodicProgressReporter 準拠 (Issue #2530)。
"""

from __future__ import annotations

import argparse
import datetime
import logging
import os
import sys
from pathlib import Path

_SCRIPT_DIR = Path(__file__).resolve().parent
_CRAWLER_DIR = _SCRIPT_DIR.parents[1]
if str(_CRAWLER_DIR) not in sys.path:
    sys.path.insert(0, str(_CRAWLER_DIR))

from realestateSettings import configure

configure()

from django.db.models import Max, Min
from django.utils import timezone
from package.ml.constants import EVAL_DB_WRITE_BATCH_SIZE
from package.ml.evaluation_ssot import SSOT_DISPLAY_COPY_FIELDS, normalize_utc_datetime
from package.models.evaluation import PropertyEvaluation, PropertyPriceHistory
from package.models.viewer import ViewerPropertyIndex

logger = logging.getLogger(__name__)


def _to_drop_man(price_diff: float | None) -> int | None:
    if price_diff is None:
        return None
    diff_f = float(price_diff)
    return round(diff_f / 10_000.0) if abs(diff_f) >= 10_000 else round(diff_f)


def copy_viewer_index_to_property_evaluation(
    *,
    batch_size: int = EVAL_DB_WRITE_BATCH_SIZE,
    start_id: int = 0,
    limit: int | None = None,
    progress_state: dict[str, int] | None = None,
) -> int:
    """
    旧 viewer_property_index を読み取り専用でチャンク走査し、
    property_evaluation の新 SSOT 表示属性 26 列へ安全にコピーする。
    """
    last_id = max(0, int(start_id))
    total_copied = 0

    while True:
        remaining = None if limit is None else max(0, int(limit) - total_copied)
        if remaining == 0:
            break
        chunk_limit = batch_size if remaining is None else min(batch_size, remaining)

        vpi_rows = list(
            ViewerPropertyIndex.objects.filter(evaluation_id__gt=last_id)
            .order_by("evaluation_id")[:chunk_limit]
        )
        if not vpi_rows:
            break

        eval_ids = [row.evaluation_id for row in vpi_rows]
        eval_map = {
            ev.id: ev
            for ev in PropertyEvaluation.objects.filter(id__in=eval_ids).only(
                "id", *SSOT_DISPLAY_COPY_FIELDS
            )
        }

        to_update: list[PropertyEvaluation] = []
        for vpi in vpi_rows:
            ev = eval_map.get(vpi.evaluation_id)
            if ev is None:
                continue
            for field_name in SSOT_DISPLAY_COPY_FIELDS:
                setattr(ev, field_name, getattr(vpi, field_name))
            to_update.append(ev)

        if to_update:
            PropertyEvaluation.objects.bulk_update(
                to_update,
                fields=list(SSOT_DISPLAY_COPY_FIELDS),
                batch_size=min(EVAL_DB_WRITE_BATCH_SIZE, batch_size),
            )
            total_copied += len(to_update)

        last_id = vpi_rows[-1].evaluation_id
        if progress_state is not None:
            progress_state["copied"] = total_copied
            progress_state["last_copy_id"] = last_id

    logger.info("Copied %d rows from viewer_property_index (read-only) to property_evaluation", total_copied)
    return total_copied


def _fetch_price_history_bounds(urls: list[str]) -> dict[str, tuple[datetime.datetime | None, datetime.datetime | None]]:
    if not urls:
        return {}
    agg_rows = (
        PropertyPriceHistory.objects.filter(property_url__in=urls)
        .values("property_url")
        .annotate(min_dt=Min("recorded_at"), max_dt=Max("recorded_at"))
    )
    return {
        row["property_url"]: (
            normalize_utc_datetime(row["min_dt"]),
            normalize_utc_datetime(row["max_dt"]),
        )
        for row in agg_rows
    }


def _fetch_price_drop_stats_by_url(urls: list[str]) -> dict[str, tuple[int, int | None]]:
    if not urls:
        return {}
    drop_counts: dict[str, int] = {}
    latest_drop: dict[str, int | None] = {}
    rows = (
        PropertyPriceHistory.objects.filter(property_url__in=urls, price_diff__lt=0)
        .order_by("-recorded_at", "-id")
        .values_list("property_url", "price_diff")
    )
    for url, diff in rows:
        drop_counts[url] = drop_counts.get(url, 0) + 1
        if url not in latest_drop:
            latest_drop[url] = _to_drop_man(diff)
    return {url: (cnt, latest_drop.get(url)) for url, cnt in drop_counts.items()}


def _resolve_backfill_first_seen_at(
    ev: PropertyEvaluation,
    earliest_hist_dt: datetime.datetime | None,
    now_dt: datetime.datetime,
) -> datetime.datetime:
    dom = ev.days_on_market
    dom_dt = (
        now_dt - datetime.timedelta(days=int(dom))
        if (dom is not None and int(dom) >= 0)
        else None
    )
    analyzed_dt = normalize_utc_datetime(ev.analyzed_at)
    candidates = [dt for dt in (dom_dt, earliest_hist_dt, analyzed_dt) if dt is not None]
    return min(candidates) if candidates else now_dt


def backfill_evaluation_timestamps(
    *,
    batch_size: int = EVAL_DB_WRITE_BATCH_SIZE,
    start_id: int = 0,
    limit: int | None = None,
    now_utc: datetime.datetime | None = None,
    progress_state: dict[str, int] | None = None,
) -> dict[str, int]:
    """
    property_evaluation の latest_price_changed_at と未設定の first_seen_at をチャンク単位で補完する。
    既存の first_seen_at は上書きしない。
    """
    now_dt = normalize_utc_datetime(now_utc) or timezone.now().astimezone(datetime.UTC)
    last_id = max(0, int(start_id))
    processed = 0
    price_changed_updated = 0
    first_seen_updated = 0

    while True:
        remaining = None if limit is None else max(0, int(limit) - processed)
        if remaining == 0:
            break
        chunk_limit = batch_size if remaining is None else min(batch_size, remaining)

        eval_rows = list(
            PropertyEvaluation.objects.filter(id__gt=last_id)
            .only(
                "id",
                "property_url",
                "analyzed_at",
                "days_on_market",
                "first_seen_at",
                "latest_price_changed_at",
                "price_drop_count",
                "latest_price_drop_man",
            )
            .order_by("id")[:chunk_limit]
        )
        if not eval_rows:
            break

        urls = [ev.property_url for ev in eval_rows if ev.property_url]
        bounds_map = _fetch_price_history_bounds(urls)
        drops_map = _fetch_price_drop_stats_by_url(urls)

        to_update: list[PropertyEvaluation] = []
        for ev in eval_rows:
            changed = False
            min_dt, max_dt = bounds_map.get(ev.property_url, (None, None))
            existing_changed = normalize_utc_datetime(ev.latest_price_changed_at)
            if max_dt is not None and (existing_changed is None or max_dt > existing_changed):
                ev.latest_price_changed_at = max_dt
                price_changed_updated += 1
                changed = True

            if ev.property_url in drops_map:
                drop_cnt, latest_man = drops_map[ev.property_url]
                if int(ev.price_drop_count or 0) != drop_cnt or ev.latest_price_drop_man != latest_man:
                    ev.price_drop_count = drop_cnt
                    ev.latest_price_drop_man = latest_man
                    changed = True

            if ev.first_seen_at is None:
                ev.first_seen_at = _resolve_backfill_first_seen_at(ev, min_dt, now_dt)
                first_seen_updated += 1
                changed = True

            if changed:
                to_update.append(ev)

        if to_update:
            PropertyEvaluation.objects.bulk_update(
                to_update,
                fields=[
                    "first_seen_at",
                    "latest_price_changed_at",
                    "price_drop_count",
                    "latest_price_drop_man",
                ],
                batch_size=min(EVAL_DB_WRITE_BATCH_SIZE, batch_size),
            )

        processed += len(eval_rows)
        last_id = eval_rows[-1].id
        if progress_state is not None:
            progress_state["ts_processed"] = processed
            progress_state["first_seen_updated"] = first_seen_updated
            progress_state["price_changed_updated"] = price_changed_updated
            progress_state["last_ts_id"] = last_id

    stats = {
        "processed": processed,
        "first_seen_updated": first_seen_updated,
        "price_changed_updated": price_changed_updated,
    }
    logger.info("Timestamp backfill completed: %s", stats)
    return stats


def main() -> int:
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO"),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    parser = argparse.ArgumentParser(
        description="Safely backfill PropertyEvaluation SSOT columns from read-only viewer_property_index and price history."
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=EVAL_DB_WRITE_BATCH_SIZE,
        help=f"Chunk size per DB roundtrip (default: {EVAL_DB_WRITE_BATCH_SIZE})",
    )
    parser.add_argument("--start-id", type=int, default=0, help="Resume strictly after this ID")
    parser.add_argument("--limit", type=int, default=None, help="Maximum rows per phase (optional)")
    parser.add_argument("--skip-copy", action="store_true", help="Skip copying from viewer_property_index")
    parser.add_argument("--skip-timestamps", action="store_true", help="Skip timestamp backfill")
    args = parser.parse_args()

    from package.utils.periodic_progress_reporter import PeriodicProgressReporter

    progress_state: dict[str, int] = {"copied": 0, "ts_processed": 0}
    with PeriodicProgressReporter(
        job_name="backfill_property_evaluation_ssot",
        status_provider=lambda: dict(progress_state),
    ):
        if not args.skip_copy:
            copy_viewer_index_to_property_evaluation(
                batch_size=max(1, args.batch_size),
                start_id=max(0, args.start_id),
                limit=args.limit,
                progress_state=progress_state,
            )
        if not args.skip_timestamps:
            backfill_evaluation_timestamps(
                batch_size=max(1, args.batch_size),
                start_id=max(0, args.start_id),
                limit=args.limit,
                progress_state=progress_state,
            )
    logger.info("Phase 1 SSOT backfill finished: %s", progress_state)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
