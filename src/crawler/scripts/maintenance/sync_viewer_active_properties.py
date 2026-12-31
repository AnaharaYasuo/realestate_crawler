"""
Issue #2685 (Phase 2), #2708: 1 週間（7 日）限定フロント専用テーブル viewer_active_property 同期 CLI

- PropertyEvaluation (SSOT) から公開中かつ「初取得 7 日以内 OR 最新価格変更 7 日以内」の
  アクティブ物件を抽出し、AI レポート・ペア DCF 内訳付きで viewer_active_property へ差分高速同期する。
- 期限切れ・非公開・重複行をパージし、テーブルサイズを恒久的に有界化する。
- 30 分間隔 PeriodicProgressReporter 準拠 (Issue #2530)。
"""

from __future__ import annotations

import argparse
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

from package.ml.constants import EVAL_DB_WRITE_BATCH_SIZE
from package.ml.viewer_active_sync import (
    ACTIVE_WINDOW_DAYS,
    sync_viewer_active_properties,
)

logger = logging.getLogger(__name__)


def main() -> int:
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO"),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    parser = argparse.ArgumentParser(
        description="Sync 7-day active properties from PropertyEvaluation (SSOT) to viewer_active_property."
    )
    parser.add_argument(
        "--window-days",
        type=int,
        default=ACTIVE_WINDOW_DAYS,
        help=f"Active freshness window in days (default: {ACTIVE_WINDOW_DAYS})",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=EVAL_DB_WRITE_BATCH_SIZE,
        help=f"Chunk size per DB roundtrip (default: {EVAL_DB_WRITE_BATCH_SIZE})",
    )
    parser.add_argument(
        "--with-dcf-breakdown",
        action="store_true",
        help="Opt-in: precompute and store paired DCF breakdown JSON (default: False; computed on demand by detail API)",
    )
    parser.add_argument(
        "--skip-dcf-breakdown",
        action="store_true",
        help="Backward-compatible no-op flag (DCF breakdown precomputation is disabled by default since Issue #2756)",
    )
    args = parser.parse_args()

    from package.utils.periodic_progress_reporter import PeriodicProgressReporter

    progress_state: dict[str, int] = {
        "upserted": 0,
        "skipped_unchanged": 0,
        "dcf_computed": 0,
        "purged": 0,
    }
    with_dcf = bool(args.with_dcf_breakdown) and not bool(args.skip_dcf_breakdown)
    with PeriodicProgressReporter(
        job_name="sync_viewer_active_properties",
        status_provider=lambda: dict(progress_state),
    ):
        stats = sync_viewer_active_properties(
            window_days=max(1, args.window_days),
            batch_size=max(1, args.batch_size),
            with_dcf_breakdown=with_dcf,
            progress_state=progress_state,
        )
    logger.info("sync_viewer_active_properties finished: %s", stats)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
