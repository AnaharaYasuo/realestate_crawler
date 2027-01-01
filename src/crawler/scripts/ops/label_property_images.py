"""
保存済み PropertyImage を gemini-2.5-flash-lite で 10 カテゴリ詳細ラベリングし、
種別別・旧カテゴリ比較の内訳レポートを出力する運用スクリプト (Issue #2799)。

使用例:
  python src/crawler/scripts/ops/label_property_images.py --summary-only
  python src/crawler/scripts/ops/label_property_images.py --limit 100 --dry-run
  python src/crawler/scripts/ops/label_property_images.py --limit 200
"""

from __future__ import annotations

import argparse
import collections
import json
import logging
import os
import sys
from pathlib import Path

import requests

CRAWLER_ROOT = Path(__file__).resolve().parents[2]
if str(CRAWLER_ROOT) not in sys.path:
    sys.path.insert(0, str(CRAWLER_ROOT))

import setup_env  # noqa: E402, F401
from django.utils import timezone  # noqa: E402

from package.models.evaluation import PropertyImage  # noqa: E402
from package.utils.image_labeler import (  # noqa: E402
    DEFAULT_IMAGE_LABEL_MODEL,
    label_property_images_with_flash_lite,
    summarize_image_label_breakdown,
)
from package.utils.storage import get_image_storage_manager  # noqa: E402

logger = logging.getLogger(__name__)


def _load_image_bytes(img_obj: PropertyImage, storage_mgr: object) -> bytes | None:
    """GCS/MinIO (local_path) 優先で画像バイト列を取得し、未保存時のみ image_url から取得する。"""
    local_path = (img_obj.local_path or "").strip()
    if local_path:
        data = storage_mgr.download_bytes(local_path, ignore_not_found=True)
        if data:
            return data
    url = (img_obj.image_url or "").strip()
    if url.startswith(("http://", "https://")):
        try:
            resp = requests.get(url, timeout=10)
            if resp.status_code == 200 and resp.content:
                return resp.content
        except Exception as exc:  # noqa: BLE001
            logger.debug("HTTP image fetch failed for %s: %s", url, exc)
    return None


def _collect_summary_rows() -> list[dict]:
    qs = PropertyImage.objects.select_related("evaluation").values(
        "ai_label", "category", "evaluation__property_type"
    )
    return [
        {
            "ai_label": r["ai_label"],
            "category": r["category"],
            "property_type": r["evaluation__property_type"] or "unknown",
        }
        for r in qs
    ]


def _label_single_evaluation_group(
    eval_id: int,
    images: list[PropertyImage],
    *,
    storage_mgr: object,
    model: str,
    batch_max_images: int,
    dry_run: bool,
) -> tuple[int, int]:
    """1 物件分の未ラベリング画像群をバッチ分類して DB へ書き戻す。"""
    labeled = 0
    failed = 0
    for start in range(0, len(images), batch_max_images):
        chunk = images[start : start + batch_max_images]
        raw_bytes_list = [_load_image_bytes(img, storage_mgr) or b"" for img in chunk]
        if not any(raw_bytes_list):
            failed += len(chunk)
            continue
        results, used_model = label_property_images_with_flash_lite(
            raw_bytes_list,
            model=model,
        )
        now = timezone.now()
        to_update: list[PropertyImage] = []
        for img_obj, res in zip(chunk, results):
            if not res["label"]:
                failed += 1
                continue
            img_obj.ai_label = res["label"]
            img_obj.ai_label_confidence = res["confidence"]
            img_obj.ai_labeled_at = now
            img_obj.ai_label_model = used_model
            to_update.append(img_obj)
            labeled += 1
        if to_update and not dry_run:
            PropertyImage.objects.bulk_update(
                to_update,
                ["ai_label", "ai_label_confidence", "ai_labeled_at", "ai_label_model"],
            )
    logger.info("Evaluation %s: labeled=%d, failed=%d", eval_id, labeled, failed)
    return labeled, failed


def run_labeling(args: argparse.Namespace) -> dict:
    if not args.summary_only:
        qs = PropertyImage.objects.select_related("evaluation").order_by("evaluation_id", "id")
        if not args.relabel:
            qs = qs.filter(ai_labeled_at__isnull=True)

        grouped: dict[int, list[PropertyImage]] = collections.defaultdict(list)
        for img in qs.iterator(chunk_size=500):
            if len(grouped) >= args.limit and img.evaluation_id not in grouped:
                break
            grouped[img.evaluation_id].append(img)

        storage_mgr = get_image_storage_manager()
        total_labeled = 0
        total_failed = 0
        for eval_id, imgs in grouped.items():
            ok_cnt, ng_cnt = _label_single_evaluation_group(
                eval_id,
                imgs,
                storage_mgr=storage_mgr,
                model=args.model,
                batch_max_images=args.batch_max_images,
                dry_run=args.dry_run,
            )
            total_labeled += ok_cnt
            total_failed += ng_cnt
        logger.info(
            "Finished labeling %d evaluations: labeled=%d, failed=%d (dry_run=%s)",
            len(grouped),
            total_labeled,
            total_failed,
            args.dry_run,
        )

    summary = summarize_image_label_breakdown(_collect_summary_rows())
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return summary


def main() -> None:
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO"),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    parser = argparse.ArgumentParser(
        description="PropertyImage を gemini-2.5-flash-lite で10カテゴリ詳細ラベリング＆内訳集計する"
    )
    parser.add_argument("--limit", type=int, default=200, help="処理する物件(evaluation)数の上限")
    parser.add_argument("--batch-max-images", type=int, default=12, help="1コールあたりの最大画像枚数")
    parser.add_argument("--model", type=str, default=DEFAULT_IMAGE_LABEL_MODEL, help="使用するGeminiモデル名")
    parser.add_argument("--dry-run", action="store_true", help="DBへ保存せずに分類結果と集計のみ確認")
    parser.add_argument("--summary-only", action="store_true", help="ラベリングを実行せず現在の内訳のみ集計")
    parser.add_argument("--relabel", action="store_true", help="既にラベリング済みの画像も再分類する")
    args = parser.parse_args()
    run_labeling(args)


if __name__ == "__main__":
    main()
