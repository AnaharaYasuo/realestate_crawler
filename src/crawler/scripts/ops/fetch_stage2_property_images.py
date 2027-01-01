"""
Stage 2 対象物件の画像取得・512px JPEG 圧縮・専用 GCS バケット保存・PropertyImage 登録 CLI (Issue #2812)。

- PropertyImageSource キャッシュを最優先参照し、未登録時のみ物件詳細 HTML からフォールバック抽出する。
- --site-scope local / cloud / all により crawl_jobs.py の LOCAL_IMAGE_FETCH_COMPANIES SSOT に従って
  ローカル必須サイト（健美家・athome・homes・smtrc・keikyu・reguide 等）とクラウド可能サイトを分離実行できる。
- Stage 1 通過物件を優先取得しつつ、ML 学習バイアス防止のため通常物件も --normal-sample-limit 件サンプリングする。
"""

from __future__ import annotations

import argparse
import hashlib
import io
import logging
import os
import random
import sys
import urllib.request
from typing import Any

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

from bs4 import BeautifulSoup
from django.db.models import Exists, OuterRef
from PIL import Image

from package.models.evaluation import PropertyEvaluation, PropertyImage, PropertyImageSource
from package.utils.batch_image_pipeline import DELIVERABLE_ANALYSIS_STATUS
from package.utils.crawl_jobs import LOCAL_IMAGE_FETCH_COMPANIES, is_local_image_fetch_company
from package.utils.image_handler import verify_image_bytes
from package.utils.image_source_cache import extract_clean_image_candidates, save_property_image_source
from package.utils.storage import get_image_storage_manager

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
logger = logging.getLogger(__name__)

DEFAULT_MAX_SIDE = 512
DEFAULT_JPEG_QUALITY = 80
DEFAULT_MAX_IMAGES_PER_PROPERTY = 10
DEFAULT_STAGE1_LIMIT = 500
DEFAULT_NORMAL_SAMPLE_LIMIT = 50
_HTTP_TIMEOUT_SEC = 15
_USER_AGENT = "Mozilla/5.0 (compatible; EstateScopeImageFetcher/1.0)"


def matches_site_scope(company: str | None, site_scope: str) -> bool:
    """指定スコープ (all / local / cloud) に合致する会社かを判定する。"""
    scope = str(site_scope or "all").strip().lower()
    if scope == "all":
        return True
    is_local = is_local_image_fetch_company(company)
    return is_local if scope == "local" else not is_local


def compress_image_to_jpeg(
    raw_bytes: bytes,
    *,
    max_side: int = DEFAULT_MAX_SIDE,
    quality: int = DEFAULT_JPEG_QUALITY,
) -> bytes | None:
    """画像バイト列を検証し、長辺 max_side の RGB JPEG バイト列へ圧縮する。"""
    if not raw_bytes or not verify_image_bytes(raw_bytes):
        return None
    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            rgb = img.convert("RGB")
            rgb.thumbnail((max_side, max_side))
            buf = io.BytesIO()
            rgb.save(buf, format="JPEG", quality=quality, optimize=True)
            return buf.getvalue()
    except Exception as exc:  # noqa: BLE001
        logger.debug("Failed to compress image to JPEG: %s", exc)
        return None


def _http_get_bytes(url: str, *, timeout: int = _HTTP_TIMEOUT_SEC) -> bytes | None:
    if not url or not url.startswith(("http://", "https://")):
        return None
    req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
            return resp.read()
    except Exception as exc:  # noqa: BLE001
        logger.debug("HTTP fetch failed (%s): %s", url, exc)
        return None


def resolve_image_candidates_for_evaluation(
    eval_obj: PropertyEvaluation,
    *,
    max_images: int = DEFAULT_MAX_IMAGES_PER_PROPERTY,
    html_fetcher: Any = _http_get_bytes,
) -> list[dict[str, str]]:
    """PropertyImageSource から画像 URL 候補を取得し、未登録時のみ元ページ HTML からフォールバック抽出する。"""
    prop_url = (eval_obj.property_url or "").strip()
    if not prop_url:
        return []
    cached = PropertyImageSource.objects.filter(property_url=prop_url).first()
    if cached and isinstance(cached.image_urls, list) and cached.image_urls:
        return [c for c in cached.image_urls[:max_images] if isinstance(c, dict) and c.get("url")]

    html_bytes = html_fetcher(prop_url)
    if not html_bytes:
        return []
    soup = BeautifulSoup(html_bytes, "html.parser")
    parser = None
    try:
        from package.utils.url_router import UrlRouter

        parser = UrlRouter.create_parser(prop_url)
    except Exception:  # noqa: BLE001
        parser = None
    candidates = extract_clean_image_candidates(soup, prop_url, max_images=max_images, parser=parser)
    if candidates:
        save_property_image_source(prop_url, eval_obj.company, eval_obj.property_type, candidates)
    return candidates[:max_images]


def build_image_storage_path(eval_obj: PropertyEvaluation, index: int, image_url: str) -> str:
    """専用 GCS バケット内の決定的なオブジェクトパスを生成する。"""
    company = (eval_obj.company or "unknown").strip().lower()
    url_hash = hashlib.sha256(image_url.encode("utf-8")).hexdigest()[:12]
    return f"properties/{company}/eval_{eval_obj.id}/{index:02d}_{url_hash}.jpg"


def fetch_and_store_images_for_evaluation(
    eval_obj: PropertyEvaluation,
    *,
    image_storage: Any,
    max_images: int = DEFAULT_MAX_IMAGES_PER_PROPERTY,
    max_side: int = DEFAULT_MAX_SIDE,
    quality: int = DEFAULT_JPEG_QUALITY,
    http_fetcher: Any = _http_get_bytes,
    dry_run: bool = False,
) -> int:
    """1 物件分の画像を 512px JPEG 圧縮して GCS 保存＆PropertyImage 登録し、保存件数を返す。"""
    candidates = resolve_image_candidates_for_evaluation(
        eval_obj, max_images=max_images, html_fetcher=http_fetcher
    )
    if not candidates:
        mark_evaluation_no_images_completed(eval_obj)
        return 0
    if dry_run:
        return len(candidates)

    saved = 0
    for idx, entry in enumerate(candidates):
        img_url = str(entry.get("url") or "").strip()
        raw_bytes = http_fetcher(img_url)
        compressed = compress_image_to_jpeg(raw_bytes or b"", max_side=max_side, quality=quality)
        if not compressed:
            continue
        storage_path = build_image_storage_path(eval_obj, idx, img_url)
        if not image_storage.upload_bytes(compressed, storage_path, content_type="image/jpeg"):
            continue
        raw_cat = str(entry.get("category") or "exterior").strip().lower()
        category = raw_cat if raw_cat in ("layout", "plot_plan", "exterior", "interior") else "exterior"
        PropertyImage.objects.update_or_create(
            evaluation=eval_obj,
            image_url=img_url[:1000],
            defaults={
                "category": category,
                "local_path": storage_path[:500],
                "is_cleaned": True,
            },
        )
        saved += 1
    if saved == 0:
        mark_evaluation_no_images_completed(eval_obj)
    return saved


def mark_evaluation_no_images_completed(eval_obj: PropertyEvaluation) -> None:
    """元サイトに取得可能な写真が 0 枚と確定した物件を、無画像完了状態へ遷移させる。"""
    ext = getattr(eval_obj, "visual_extended_attributes", None)
    updated_ext = dict(ext) if isinstance(ext, dict) else {}
    updated_ext["image_fetch_status"] = "no_images"
    eval_obj.visual_extended_attributes = updated_ext
    eval_obj.analysis_status = DELIVERABLE_ANALYSIS_STATUS
    if hasattr(eval_obj, "save"):
        eval_obj.save(update_fields=["visual_extended_attributes", "analysis_status"])


def _apply_site_scope_filter(queryset: Any, site_scope: str) -> Any:
    """site_scope (all / local / cloud) に応じた company 条件を SQL 側へ適用する。"""
    scope = str(site_scope or "all").strip().lower()
    if scope == "all":
        return queryset
    local_companies = sorted(LOCAL_IMAGE_FETCH_COMPANIES)
    if scope == "local":
        return queryset.filter(company__in=local_companies)
    return queryset.exclude(company__in=local_companies)


def _fetch_evaluations_by_ids(ordered_ids: list[int]) -> list[PropertyEvaluation]:
    """ID リストの順序を維持して PropertyEvaluation レコードを取得する。"""
    if not ordered_ids:
        return []
    rows_by_id = {row.id: row for row in PropertyEvaluation.objects.filter(id__in=ordered_ids)}
    return [rows_by_id[row_id] for row_id in ordered_ids if row_id in rows_by_id]


def select_target_evaluations(
    *,
    site_scope: str = "all",
    stage1_limit: int = DEFAULT_STAGE1_LIMIT,
    normal_sample_limit: int = DEFAULT_NORMAL_SAMPLE_LIMIT,
    seed: int | None = None,
) -> list[PropertyEvaluation]:
    """画像未保存の公開中・非重複・解析待ち Stage 1 通過物件（優先）＋通常物件サンプルを返す。

    全カラムを含む filesort を回避するため、まず ``values_list("id", flat=True)`` で
    対象 ID のみを確定させてからレコード本体を取得する二段階取得を行う。
    """
    saved_image_exists = PropertyImage.objects.filter(evaluation_id=OuterRef("pk")).exclude(local_path="")
    base_qs = (
        PropertyEvaluation.objects.filter(
            is_published=True,
            duplicate_of__isnull=True,
            analysis_status="pending",
        )
        .annotate(_has_saved_image=Exists(saved_image_exists))
        .filter(_has_saved_image=False)
        .exclude(property_url__isnull=True)
        .exclude(property_url="")
    )
    base_qs = _apply_site_scope_filter(base_qs, site_scope)

    stage1_ids = list(
        base_qs.filter(is_first_stage_passed=True)
        .order_by("-p10_discount_pct", "-id")
        .values_list("id", flat=True)[:stage1_limit]
    )
    stage1_rows = _fetch_evaluations_by_ids(stage1_ids)

    if normal_sample_limit <= 0:
        return stage1_rows

    normal_pool_ids = list(
        base_qs.filter(is_first_stage_passed=False)
        .order_by("-id")
        .values_list("id", flat=True)[: max(normal_sample_limit * 6, 200)]
    )
    rng = random.Random(seed)
    sample_count = min(normal_sample_limit, len(normal_pool_ids))
    sampled_ids = rng.sample(normal_pool_ids, sample_count) if sample_count > 0 else []
    return stage1_rows + _fetch_evaluations_by_ids(sampled_ids)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Stage 2 対象物件の画像を 512px 圧縮して専用 GCS へ保存する")
    parser.add_argument(
        "--site-scope",
        choices=("all", "local", "cloud"),
        default="all",
        help="対象サイト区分 (local=健美家/WAF系, cloud=クラウド実行可能サイト, all=全サイト)",
    )
    parser.add_argument("--limit", type=int, default=DEFAULT_STAGE1_LIMIT, help="Stage 1 通過物件の最大処理件数")
    parser.add_argument(
        "--normal-sample-limit",
        type=int,
        default=DEFAULT_NORMAL_SAMPLE_LIMIT,
        help="ML 選択バイアス防止用の通常物件ランダムサンプル件数",
    )
    parser.add_argument(
        "--max-images-per-property",
        type=int,
        default=DEFAULT_MAX_IMAGES_PER_PROPERTY,
        help="1 物件あたりの最大保存画像枚数",
    )
    parser.add_argument("--max-side", type=int, default=DEFAULT_MAX_SIDE, help="JPEG 圧縮後の長辺ピクセル上限")
    parser.add_argument("--dry-run", action="store_true", help="GCS 保存・DB 登録を行わず対象件数のみ表示")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    targets = select_target_evaluations(
        site_scope=args.site_scope,
        stage1_limit=args.limit,
        normal_sample_limit=args.normal_sample_limit,
    )
    logger.info(
        "Selected %d target evaluations for image fetch (site_scope=%s, dry_run=%s)",
        len(targets),
        args.site_scope,
        args.dry_run,
    )
    image_storage = None if args.dry_run else get_image_storage_manager()
    total_saved = 0
    for eval_obj in targets:
        count = fetch_and_store_images_for_evaluation(
            eval_obj,
            image_storage=image_storage,
            max_images=args.max_images_per_property,
            max_side=args.max_side,
            dry_run=args.dry_run,
        )
        total_saved += count
    logger.info("Finished image fetch: properties=%d, images=%d", len(targets), total_saved)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
