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

from django.db.models import Q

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


def _fetch_stage1_completed_eval_ids() -> set[int]:
    evals = PropertyEvaluation.objects.filter(is_first_stage_passed=True).only("id", "analysis_status")
    return {ev.id for ev in evals if is_deliverable_stage2_evaluation(ev)}


def _fetch_pickup_candidates(limit_scan: int = 2000) -> list[ViewerActiveProperty]:
    """
    Stage 1 通過物件およびピックアップ候補を取得し、
    Stage 2 精緻推論完了済み (analysis_status='completed') を最優先に並べる (Issue #2812)。
    """
    stage1_eval_ids = set(
        PropertyEvaluation.objects.filter(is_first_stage_passed=True).values_list("id", flat=True)
    )
    completed_ids = _fetch_stage1_completed_eval_ids()
    qs = (
        ViewerActiveProperty.objects.filter(is_anomaly=False)
        .filter(Q(is_slack_notified=True) | Q(is_site_pickup=True) | Q(evaluation_id__in=stage1_eval_ids))
        .order_by("-is_slack_notified", "-p10_discount_pct")
    )
    rows = list(qs[:limit_scan])
    rows.sort(
        key=lambda r: (
            1 if getattr(r, "evaluation_id", None) in completed_ids else 0,
            1 if getattr(r, "is_slack_notified", False) else 0,
            float(getattr(r, "p10_discount_pct", None) or 0.0),
        ),
        reverse=True,
    )
    return rows


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="ピックアップ物件（Stage 1 通過上位200件）を教師評価シートへエクスポートする")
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
    parser.add_argument("--slack-limit", type=int, default=40, help="Slack通知済み物件の最大出力件数")
    parser.add_argument(
        "--site-limit",
        type=int,
        default=160,
        help="サイトピックアップ・Stage 1 通過上位の最大出力件数（合計デフォルト 200 件）",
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

    candidates = _fetch_pickup_candidates()
    selected = select_pickup_rows_for_export(
        candidates,
        existing_eval_ids=existing_ids,
        slack_limit=args.slack_limit,
        site_limit=args.site_limit,
    )
    today_jst = datetime.datetime.now(JST).date().isoformat()
    export_rows = [build_review_queue_row(row, exported_date=today_jst) for row in selected]
    logger.info("Selected %d pickup rows for teacher review (candidates=%d)", len(export_rows), len(candidates))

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
