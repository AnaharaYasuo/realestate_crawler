"""
Google Sheets (`review_queue`) またはローカル CSV/TSV からブラウザ Gemini の教師評価を読み取り、
集計・原因レイヤー別改善アクション提案レポートを出力する CLI (Issue #2765).

使用例:
  # Google Sheets から直接読み込み＋レポート出力＋sync_status=IMPORTED 書き戻し
  python src/crawler/scripts/ops/import_teacher_feedback.py --sheet-id <SPREADSHEET_ID> --mark-imported

  # ローカル TSV/CSV から集計（オフライン / gsheets export 連携）
  python src/crawler/scripts/ops/import_teacher_feedback.py --input review_queue.csv --report-md report.md
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path

_cur = os.path.abspath(__file__)
while True:
    _parent = os.path.dirname(_cur)
    if _parent == _cur:
        break
    if os.path.exists(os.path.join(_parent, "setup_env.py")):
        if _parent not in sys.path:
            sys.path.insert(0, _parent)
        break
    _cur = _parent

from package.ml.teacher_feedback import (
    REVIEW_QUEUE_SHEET_NAME,
    GoogleSheetsClient,
    parse_teacher_feedback_rows,
    read_rows_from_delimited_file,
    render_feedback_markdown_report,
    summarize_teacher_feedback,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
logger = logging.getLogger(__name__)


_TEACHER_FEEDBACK_UPSERT_FIELDS: tuple[str, ...] = (
    "exported_date",
    "pickup_source",
    "primary_track",
    "property_type",
    "property_name",
    "address",
    "asking_price_man",
    "ml_predicted_price_man",
    "p10_discount_pct",
    "property_url",
    "teacher_verdict",
    "teacher_score",
    "teacher_fair_price_man",
    "failure_layer",
    "reason_tags",
    "teacher_summary",
    "suggested_rule",
    "sync_status",
    "sheet_row_number",
)


def _build_teacher_feedback_model(model_cls, rec):
    """教師フィードバック 1 レコードを Django モデルインスタンスへ変換する。"""
    return model_cls(
        evaluation_id=int(rec.evaluation_id),
        exported_date=str(rec.exported_date or "")[:16],
        pickup_source=str(rec.pickup_source or "")[:16],
        primary_track=str(rec.primary_track or "")[:32],
        property_type=str(rec.property_type or "")[:50],
        property_name=str(rec.property_name or "")[:255],
        address=str(rec.address or "")[:255],
        asking_price_man=rec.asking_price_man,
        ml_predicted_price_man=rec.ml_predicted_price_man,
        p10_discount_pct=rec.p10_discount_pct,
        property_url=str(rec.property_url or "")[:500],
        teacher_verdict=str(rec.teacher_verdict or "")[:16],
        teacher_score=rec.teacher_score,
        teacher_fair_price_man=rec.teacher_fair_price_man,
        failure_layer=str(rec.failure_layer or "")[:32],
        reason_tags=list(rec.reason_tags or []),
        teacher_summary=str(rec.teacher_summary or ""),
        suggested_rule=str(rec.suggested_rule or ""),
        sync_status=str(rec.sync_status or "IMPORTED")[:16],
        sheet_row_number=rec.sheet_row_number,
    )


def save_teacher_feedback_records_to_db(records, batch_size: int = 200) -> int:
    """正規化済み教師フィードバックを evaluation_id 重複排除の上でバッチ upsert 保存する (Issue #2864, #2875)。"""
    if not records:
        return 0
    import setup_env  # noqa: F401
    from django.db import connection
    from package.models.evaluation import PickupTeacherFeedback

    deduped = {int(rec.evaluation_id): rec for rec in records}
    objs = [_build_teacher_feedback_model(PickupTeacherFeedback, rec) for rec in deduped.values()]
    unique_fields = (
        ["evaluation_id"]
        if connection.features.supports_update_conflicts_with_target
        else None
    )
    PickupTeacherFeedback.objects.bulk_create(
        objs,
        batch_size=batch_size,
        update_conflicts=True,
        update_fields=list(_TEACHER_FEEDBACK_UPSERT_FIELDS),
        unique_fields=unique_fields,
    )
    return len(objs)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="ブラウザ Gemini 教師評価を取り込み集計・改善提案を生成する")
    parser.add_argument(
        "--sheet-id",
        default=os.getenv("TEACHER_FEEDBACK_SHEET_ID", ""),
        help="対象 Google スプレッドシート ID（未指定時は環境変数 TEACHER_FEEDBACK_SHEET_ID）",
    )
    parser.add_argument("--input", default="", help="ローカル CSV/TSV ファイルパス")
    parser.add_argument(
        "--include-imported",
        action="store_true",
        help="既に sync_status=IMPORTED/PATCHED の行も含めて全件集計する",
    )
    parser.add_argument(
        "--mark-imported",
        action="store_true",
        help="Google Sheets 上の今回取り込み行の sync_status を IMPORTED へ更新する",
    )
    parser.add_argument(
        "--save-db",
        action="store_true",
        help="取り込んだ教師フィードバックを DB (pickup_teacher_feedback) へ upsert 保存する",
    )
    parser.add_argument("--report-md", default="", help="Markdown レポートの出力先パス")
    parser.add_argument("--report-json", default="", help="JSON 集計結果の出力先パス")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if not args.input and not args.sheet_id:
        logger.error("--input または --sheet-id を指定してください。")
        return 2

    client = GoogleSheetsClient(args.sheet_id) if (args.sheet_id and not args.input) else None
    if args.input:
        raw_rows = read_rows_from_delimited_file(args.input)
    else:
        assert client is not None
        raw_rows = client.read_values(f"{REVIEW_QUEUE_SHEET_NAME}!A1:Y")

    records, warnings = parse_teacher_feedback_rows(
        raw_rows,
        skip_imported=not args.include_imported,
    )
    for warn in warnings:
        logger.warning("[TeacherFeedback] %s", warn)

    summary = summarize_teacher_feedback(records)
    md_report = render_feedback_markdown_report(summary)
    print(md_report)

    if args.save_db:
        saved_count = save_teacher_feedback_records_to_db(records)
        logger.info("Saved %d teacher feedback records to DB (pickup_teacher_feedback).", saved_count)

    if args.report_md:
        out_md = Path(args.report_md)
        out_md.parent.mkdir(parents=True, exist_ok=True)
        out_md.write_text(md_report, encoding="utf-8")
        logger.info("Saved markdown report to %s", out_md)

    if args.report_json:
        out_json = Path(args.report_json)
        out_json.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "summary": summary,
            "warnings": warnings,
            "records": [r.to_dict() for r in records],
        }
        out_json.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        logger.info("Saved JSON summary to %s", out_json)

    if args.mark_imported and client is not None:
        row_nums = [r.sheet_row_number for r in records if r.sheet_row_number is not None]
        if row_nums:
            res = client.batch_update_sync_status(row_nums, status="IMPORTED")
            logger.info("Marked %d rows as IMPORTED in sheet %s: %s", len(row_nums), args.sheet_id, res)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
