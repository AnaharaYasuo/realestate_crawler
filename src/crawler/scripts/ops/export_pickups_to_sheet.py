"""
ピックアップ物件（Slack通知済み + サイトピックアップ上位）を
Google Sheets (`review_queue`) またはローカル CSV/TSV へエクスポートする CLI (Issue #2765).

使用例:
  # Google Sheets へ直接追記（GCP サービスアカウント認証）
  python src/crawler/scripts/ops/export_pickups_to_sheet.py --sheet-id <SPREADSHEET_ID>

  # ローカル TSV/CSV へ出力（gsheets CLI や手動インポート用）
  python src/crawler/scripts/ops/export_pickups_to_sheet.py --output /tmp/review_queue.tsv
"""

from __future__ import annotations

import argparse
import datetime
import logging
import os
import sys

_cur = os.path.abspath(__file__)
while True:
    _parent = os.path.dirname(_cur)
    if _parent == _cur:
        break
    if os.path.exists(os.path.join(_parent, "setup_env.py")):
        if _parent not in sys.path:
            sys.path.insert(0, _parent)
        import setup_env  # noqa: F401
        break
    _cur = _parent

import random

from django.db.models import Q

from package.ml.pickup_quality_guard import detect_pickup_quality_exclusion
from package.ml.teacher_feedback import (
    JST,
    REVIEW_QUEUE_HEADERS,
    REVIEW_QUEUE_SHEET_NAME,
    GoogleSheetsClient,
    build_review_queue_row,
    select_pickup_rows_for_export,
    write_rows_to_delimited_file,
)
from package.models.evaluation import PropertyEvaluation
from package.models.viewer import ViewerActiveProperty
from package.utils.batch_image_pipeline import is_deliverable_stage2_evaluation
from package.utils.cloud_proxysql_ready import ensure_cloud_proxysql_ready

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
logger = logging.getLogger(__name__)

DEFAULT_STAGE1_TEACHER_LIMIT = 200
NEAR_MISS_MIN_P10_PCT = -15.0
NEAR_MISS_MAX_P10_PCT = 10.0


def _load_existing_eval_ids_from_sheet(client: GoogleSheetsClient) -> set[int]:
    rows = client.read_values(f"{REVIEW_QUEUE_SHEET_NAME}!B2:B")
    ids: set[int] = set()
    for row in rows:
        if not row:
            continue
        try:
            ids.add(int(str(row[0]).strip()))
        except ValueError:
            continue
    return ids


def _fetch_completed_eval_ids_for(eval_ids: list[int]) -> set[int]:
    if not eval_ids:
        return set()
    evals = PropertyEvaluation.objects.filter(id__in=eval_ids).only("id", "analysis_status")
    return {ev.id for ev in evals if is_deliverable_stage2_evaluation(ev)}


def _fetch_pickup_candidates(
    limit_scan: int = 2000,
    existing_eval_ids: set[int] | None = None,
) -> list[ViewerActiveProperty]:
    """
    ViewerActiveProperty 起点の有界クエリで本番ピックアップ監査候補 (Lane A) を取得し、
    Stage 2 精緻推論完了済み (analysis_status='completed') を最優先・品質ガード適用済みにする (Issue #2812, #2864, #2934)。
    """
    primary_qs = ViewerActiveProperty.objects.filter(is_anomaly=False).filter(
        Q(is_slack_notified=True) | Q(is_site_pickup=True)
    )
    if existing_eval_ids:
        primary_qs = primary_qs.exclude(evaluation_id__in=existing_eval_ids)
    primary_rows = list(primary_qs.order_by("-is_slack_notified", "-p10_discount_pct")[:limit_scan])
    rows = [r for r in primary_rows if detect_pickup_quality_exclusion(r) is None]

    bounded_ids = [
        int(r.evaluation_id)
        for r in rows
        if getattr(r, "evaluation_id", None) is not None
    ]
    completed_ids = _fetch_completed_eval_ids_for(bounded_ids)
    for r in rows:
        eid = getattr(r, "evaluation_id", None)
        r._stage2_completed = bool(eid is not None and int(eid) in completed_ids)

    rows.sort(
        key=lambda r: (
            1 if getattr(r, "_stage2_completed", False) else 0,
            1 if getattr(r, "is_slack_notified", False) else 0,
            float(getattr(r, "p10_discount_pct", None) or 0.0),
        ),
        reverse=True,
    )
    return rows


def _fetch_near_miss_candidates(
    limit: int,
    exclude_ids: set[int],
) -> list[ViewerActiveProperty]:
    """Lane B: 非ピックアップの境界付近 (p10_discount_pct in [-15, 10)) 物件を取得する (Issue #2934)。"""
    if limit <= 0:
        return []
    qs = (
        ViewerActiveProperty.objects.filter(
            is_anomaly=False,
            is_slack_notified=False,
            is_site_pickup=False,
            p10_discount_pct__gte=NEAR_MISS_MIN_P10_PCT,
            p10_discount_pct__lt=NEAR_MISS_MAX_P10_PCT,
        )
        .exclude(evaluation_id__in=exclude_ids)
        .order_by("-p10_discount_pct")[: max(limit * 3, 100)]
    )
    picked: list[ViewerActiveProperty] = []
    for row in qs:
        if len(picked) >= limit:
            break
        if detect_pickup_quality_exclusion(row) is not None:
            continue
        row._teacher_lane = "stage1_near_miss"
        picked.append(row)
    return picked


def _fetch_random_sample_candidates(
    limit: int,
    exclude_ids: set[int],
) -> list[ViewerActiveProperty]:
    """Lane C: 選択バイアス防止用の少量ランダムサンプルを取得する (Issue #2934)。"""
    if limit <= 0:
        return []
    pool = list(
        ViewerActiveProperty.objects.filter(is_anomaly=False)
        .exclude(evaluation_id__in=exclude_ids)
        .order_by("-id")[: max(limit * 20, 400)]
    )
    random.shuffle(pool)
    picked: list[ViewerActiveProperty] = []
    for row in pool:
        if len(picked) >= limit:
            break
        row._teacher_lane = "random_sample"
        picked.append(row)
    return picked


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="3 レーン分離 (本番監査 / ニアミス / ランダム) で教師評価シートへエクスポートする")
    parser.add_argument(
        "--sheet-id",
        default=os.getenv("TEACHER_FEEDBACK_SHEET_ID", ""),
        help="対象 Google スプレッドシート ID（未指定時は環境変数 TEACHER_FEEDBACK_SHEET_ID）",
    )
    parser.add_argument(
        "--output",
        default="",
        help="ローカル出力ファイルパス（.tsv または .csv）",
    )
    parser.add_argument("--slack-limit", type=int, default=40, help="Lane A: Slack通知済み物件の最大出力件数")
    parser.add_argument(
        "--site-limit",
        type=int,
        default=60,
        help="Lane A: サイトピックアップ上位の最大出力件数",
    )
    parser.add_argument(
        "--near-miss-limit",
        type=int,
        default=70,
        help="Lane B: Stage 1 ニアミス落ちの最大出力件数",
    )
    parser.add_argument(
        "--random-limit",
        type=int,
        default=30,
        help="Lane C: 少量ランダムサンプルの最大出力件数",
    )
    parser.add_argument("--dry-run", action="store_true", help="書き込みを行わず件数のみ表示")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if not args.sheet_id and not args.output and not args.dry_run:
        logger.error("--sheet-id または --output（あるいは --dry-run）を指定してください。")
        return 2

    ensure_cloud_proxysql_ready(dry_run=args.dry_run)

    client = GoogleSheetsClient(args.sheet_id) if args.sheet_id else None
    existing_ids = _load_existing_eval_ids_from_sheet(client) if client else set()
    logger.info("Existing evaluation_ids in sheet: %d", len(existing_ids))

    # Lane A: 本番ピックアップ監査
    audit_candidates = _fetch_pickup_candidates(existing_eval_ids=existing_ids)
    selected_audit = select_pickup_rows_for_export(
        audit_candidates,
        existing_eval_ids=existing_ids,
        slack_limit=args.slack_limit,
        site_limit=args.site_limit,
    )
    used_ids = set(existing_ids) | {
        int(r.evaluation_id) for r in selected_audit if getattr(r, "evaluation_id", None) is not None
    }

    # Lane B: Stage 1 ニアミス落ち
    selected_near_miss = _fetch_near_miss_candidates(args.near_miss_limit, used_ids)
    used_ids |= {
        int(r.evaluation_id) for r in selected_near_miss if getattr(r, "evaluation_id", None) is not None
    }

    # Lane C: 少量ランダム
    selected_random = _fetch_random_sample_candidates(args.random_limit, used_ids)

    selected = [*selected_audit, *selected_near_miss, *selected_random]
    today_jst = datetime.datetime.now(JST).date().isoformat()
    export_rows = [build_review_queue_row(row, exported_date=today_jst) for row in selected]
    logger.info(
        "Selected %d rows for teacher review (Lane A audit=%d, Lane B near_miss=%d, Lane C random=%d)",
        len(export_rows),
        len(selected_audit),
        len(selected_near_miss),
        len(selected_random),
    )

    if args.dry_run:
        for r in export_rows[:5]:
            logger.info("  [dry-run] eval=%s src=%s track=%s %s (%s万)", r[1], r[2], r[3], r[5], r[8])
        return 0

    if args.output:
        write_rows_to_delimited_file(args.output, [REVIEW_QUEUE_HEADERS, *export_rows])
        logger.info("Wrote %d rows to %s", len(export_rows), args.output)

    if client and export_rows:
        res = client.append_values(f"{REVIEW_QUEUE_SHEET_NAME}!A1", export_rows)
        logger.info("Appended %d rows to Google Sheet %s: %s", len(export_rows), args.sheet_id, res.get("updates", res))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
