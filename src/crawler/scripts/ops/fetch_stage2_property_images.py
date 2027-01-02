"""
Stage 2 対象物件の画像取得・512px JPEG 圧縮・専用 GCS バケット保存・PropertyImage 登録 CLI (Issue #2812)。

- PropertyImageSource キャッシュを最優先参照し、未登録時のみ物件詳細 HTML からフォールバック抽出する。
- --site-scope local / cloud / all により crawl_jobs.py の LOCAL_IMAGE_FETCH_COMPANIES SSOT に従って
  ローカル必須サイト（健美家・athome・homes・smtrc・keikyu・reguide 等）とクラウド可能サイトを分離実行できる。
- Stage 1 通過物件を優先取得しつつ、ML 学習バイアス防止のため通常物件も --normal-sample-limit 件サンプリングする。
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import io
import logging
import os
import random
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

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
from django.utils import timezone
from PIL import Image

from package.models.evaluation import PropertyEvaluation, PropertyImage, PropertyImageSource
from package.utils.batch_image_pipeline import DELIVERABLE_ANALYSIS_STATUS
from package.utils.crawl_jobs import (
    LOCAL_IMAGE_FETCH_COMPANIES,
    is_cache_only_image_fetch_company,
    is_local_image_fetch_company,
)
from package.utils.image_handler import verify_image_bytes
from package.utils.image_source_cache import extract_clean_image_candidates, save_property_image_source
from package.utils.stage2_candidate_queue import (
    DEFAULT_STAGE2_CANDIDATE_QUEUE_KEY,
    build_candidate_queue_payload,
    extract_scope_ids,
    load_candidate_queue,
    save_candidate_queue,
)
from package.utils.storage import get_image_storage_manager, get_storage_manager

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
logger = logging.getLogger(__name__)

DEFAULT_MAX_SIDE = 512
DEFAULT_JPEG_QUALITY = 80
DEFAULT_MAX_IMAGES_PER_PROPERTY = 10
DEFAULT_STAGE1_LIMIT = 500
DEFAULT_NORMAL_SAMPLE_LIMIT = 50
_HTTP_TIMEOUT_SEC = 15
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_DELISTED_HTTP_STATUSES: frozenset[int] = frozenset({404, 410})
_BOT_CHALLENGE_MARKERS: tuple[str, ...] = (
    "【アットホーム】認証中",
    "認証にご協力ください",
    "click to verify",
    "クリックして検証",
)


@dataclass(frozen=True)
class FetchResult:
    """HTTP 取得結果（バイト列・ステータスコード・エラー理由）。"""

    data: bytes | None
    status_code: int | None = None
    error: str = ""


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


def _http_get_result(
    url: str,
    *,
    timeout: int = _HTTP_TIMEOUT_SEC,
    referer: str | None = None,
) -> FetchResult:
    if not url or not url.startswith(("http://", "https://")):
        return FetchResult(data=None, error="invalid_url")
    headers = {"User-Agent": _USER_AGENT}
    if referer:
        headers["Referer"] = referer
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
            return FetchResult(data=resp.read(), status_code=getattr(resp, "status", 200))
    except urllib.error.HTTPError as exc:
        logger.warning("HTTP fetch failed (status=%s, url=%s): %s", exc.code, url, exc.reason)
        return FetchResult(data=None, status_code=exc.code, error=f"http_{exc.code}")
    except Exception as exc:  # noqa: BLE001
        logger.warning("HTTP fetch error (%s): %s", url, exc)
        return FetchResult(data=None, error=f"{type(exc).__name__}: {exc}")


def _http_get_bytes(
    url: str,
    *,
    timeout: int = _HTTP_TIMEOUT_SEC,
    referer: str | None = None,
) -> bytes | None:
    return _http_get_result(url, timeout=timeout, referer=referer).data


def _coerce_fetch_result(raw: Any) -> FetchResult:
    """カスタム http_fetcher の戻り値 (FetchResult / bytes / None) を FetchResult に正規化する。"""
    if isinstance(raw, FetchResult):
        return raw
    if isinstance(raw, (bytes, bytearray)):
        return FetchResult(data=bytes(raw), status_code=200)
    return FetchResult(data=None, error="empty_response")


def _is_kenbiya_url(url: str) -> bool:
    host = (urlparse(url or "").hostname or "").lower()
    return host == "kenbiya.com" or host.endswith(".kenbiya.com")


def is_bot_challenge_html(raw_html: bytes) -> bool:
    """HTTP 200 で返却されたボット認証画面（CAPTCHA 等）を検知する。"""
    if not raw_html:
        return False
    text = raw_html[:16384].decode("utf-8", errors="ignore").lower()
    return any(marker.lower() in text for marker in _BOT_CHALLENGE_MARKERS)


_KENBIYA_FETCH_TIMEOUT_SEC = 120.0


async def _async_fetch_kenbiya_via_parser(url: str) -> bytes:
    """KenbiyaParserBase._getContent を直接共用して HTML を取得し、共有セッションを確実に解放する。"""
    import aiohttp

    from package.parser.kenbiyaParser import KenbiyaParserBase
    from package.utils.url_router import UrlRouter

    parser = UrlRouter.create_parser(url)
    if parser is None:
        raise RuntimeError(f"No parser registered for Kenbiya URL: {url}")
    try:
        async with aiohttp.ClientSession() as session:
            return await asyncio.wait_for(
                parser._getContent(session, url),  # noqa: SLF001
                timeout=_KENBIYA_FETCH_TIMEOUT_SEC,
            )
    finally:
        await KenbiyaParserBase.close_shared_cffi_sessions()


def _fetch_kenbiya_html_via_parser(url: str) -> FetchResult:
    """クローリング側と同じ IP ローテーション・レート制御・Playwright Cookie・curl_cffi 経路で健美家 HTML を取得する。"""
    from package.parser.baseParser import (
        ListingEndedException,
        RateLimitedException,
        ServerBusyException,
    )

    try:
        data = asyncio.run(_async_fetch_kenbiya_via_parser(url))
        return FetchResult(data=data, status_code=200)
    except ListingEndedException as exc:
        logger.warning("Kenbiya listing ended (%s): %s", url, exc)
        return FetchResult(data=None, status_code=404, error="http_404")
    except RateLimitedException as exc:
        logger.warning("Kenbiya rate limited (%s): %s", url, exc)
        return FetchResult(data=None, status_code=429, error="http_429")
    except ServerBusyException as exc:
        logger.warning("Kenbiya server busy (%s): %s", url, exc)
        return FetchResult(data=None, status_code=503, error="http_503")
    except Exception as exc:  # noqa: BLE001
        logger.warning("Kenbiya crawler-shared fetch error (%s): %s", url, exc)
        return FetchResult(data=None, error=f"{type(exc).__name__}: {exc}")


def _call_fetcher(fetcher: Any, url: str, *, referer: str | None = None) -> FetchResult:
    if fetcher is _http_get_bytes:
        return _http_get_result(url, referer=referer)
    return _coerce_fetch_result(fetcher(url))


def _call_html_fetcher(fetcher: Any, url: str) -> FetchResult:
    if fetcher is _http_get_bytes and _is_kenbiya_url(url):
        return _fetch_kenbiya_html_via_parser(url)
    return _call_fetcher(fetcher, url)


def _fetch_html_with_playwright(url: str) -> FetchResult:
    """キャッシュ未登録時のオンデマンド Playwright HTML 取得（--playwright-fallback 指定時のみ実行）。"""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        logger.warning("Playwright not installed; cannot fallback fetch (%s): %s", url, exc)
        return FetchResult(data=None, error="playwright_not_installed")
    try:
        from package.utils.playwright_utils import build_chromium_launch_kwargs

        with sync_playwright() as p:
            browser = p.chromium.launch(**build_chromium_launch_kwargs(p.chromium, headless=True))
            try:
                page = browser.new_page(user_agent=_USER_AGENT)
                resp = page.goto(url, wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(1500)
                status = resp.status if resp is not None else 200
                html = page.content().encode("utf-8")
                return FetchResult(data=html, status_code=status)
            finally:
                browser.close()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Playwright fallback fetch error (%s): %s", url, exc)
        return FetchResult(data=None, error=f"playwright_{type(exc).__name__}")


def _resolve_image_candidates_with_status(
    eval_obj: PropertyEvaluation,
    *,
    max_images: int = DEFAULT_MAX_IMAGES_PER_PROPERTY,
    html_fetcher: Any = _http_get_bytes,
    allow_playwright_fallback: bool = False,
) -> tuple[list[dict[str, str]], str, str]:
    """(画像候補リスト, ステータス, エラー理由) を返す。

    ステータス: 'ok' | 'no_images' | 'delisted' | 'fetch_failed' | 'awaiting_cache'
    """
    prop_url = (eval_obj.property_url or "").strip()
    if not prop_url:
        return [], "no_images", ""
    cached = PropertyImageSource.objects.filter(property_url=prop_url).first()
    if cached and isinstance(cached.image_urls, list) and cached.image_urls:
        cands = [c for c in cached.image_urls[:max_images] if isinstance(c, dict) and c.get("url")]
        return cands, ("ok" if cands else "no_images"), ""

    if is_cache_only_image_fetch_company(getattr(eval_obj, "company", None)):
        if not allow_playwright_fallback:
            return [], "awaiting_cache", "awaiting_crawl_cache"
        result = _fetch_html_with_playwright(prop_url)
    else:
        result = _call_html_fetcher(html_fetcher, prop_url)
    if result.status_code in _DELISTED_HTTP_STATUSES:
        return [], "delisted", result.error or f"http_{result.status_code}"
    if not result.data:
        return [], "fetch_failed", result.error or "empty_html"
    if is_bot_challenge_html(result.data):
        logger.warning("Bot challenge page detected (%s); keeping pending", prop_url)
        return [], "fetch_failed", "bot_challenge_detected"

    soup = BeautifulSoup(result.data, "html.parser")
    parser = None
    try:
        from package.utils.url_router import UrlRouter

        parser = UrlRouter.create_parser(prop_url)
    except Exception:  # noqa: BLE001
        parser = None
    candidates = extract_clean_image_candidates(soup, prop_url, max_images=max_images, parser=parser)
    if candidates:
        save_property_image_source(prop_url, eval_obj.company, eval_obj.property_type, candidates)
        return candidates[:max_images], "ok", ""
    return [], "no_images", ""


def resolve_image_candidates_for_evaluation(
    eval_obj: PropertyEvaluation,
    *,
    max_images: int = DEFAULT_MAX_IMAGES_PER_PROPERTY,
    html_fetcher: Any = _http_get_bytes,
) -> list[dict[str, str]]:
    """PropertyImageSource から画像 URL 候補を取得し、未登録時のみ元ページ HTML からフォールバック抽出する。"""
    candidates, _status, _err = _resolve_image_candidates_with_status(
        eval_obj, max_images=max_images, html_fetcher=html_fetcher
    )
    return candidates


def build_image_storage_path(eval_obj: PropertyEvaluation, index: int, image_url: str) -> str:
    """専用 GCS バケット内の決定的なオブジェクトパスを生成する。"""
    company = (eval_obj.company or "unknown").strip().lower()
    url_hash = hashlib.sha256(image_url.encode("utf-8")).hexdigest()[:12]
    return f"properties/{company}/eval_{eval_obj.id}/{index:02d}_{url_hash}.jpg"


def _save_candidate_images_with_status(
    eval_obj: PropertyEvaluation,
    candidates: list[dict[str, str]],
    *,
    image_storage: Any,
    max_side: int,
    quality: int,
    http_fetcher: Any,
) -> tuple[int, str, bool]:
    saved = 0
    last_fetch_error = ""
    not_found_count = 0
    referer = (eval_obj.property_url or "").strip() or None
    for idx, entry in enumerate(candidates):
        img_url = str(entry.get("url") or "").strip()
        fetch_res = _call_fetcher(http_fetcher, img_url, referer=referer)
        if not fetch_res.data:
            last_fetch_error = fetch_res.error or "empty_image"
            if fetch_res.status_code in _DELISTED_HTTP_STATUSES:
                not_found_count += 1
            continue
        compressed = compress_image_to_jpeg(fetch_res.data, max_side=max_side, quality=quality)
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
    all_not_found = bool(candidates) and not_found_count == len(candidates)
    return saved, last_fetch_error, all_not_found


def _save_candidate_images(
    eval_obj: PropertyEvaluation,
    candidates: list[dict[str, str]],
    *,
    image_storage: Any,
    max_side: int,
    quality: int,
    http_fetcher: Any,
) -> tuple[int, str]:
    saved, last_fetch_error, _all_not_found = _save_candidate_images_with_status(
        eval_obj,
        candidates,
        image_storage=image_storage,
        max_side=max_side,
        quality=quality,
        http_fetcher=http_fetcher,
    )
    return saved, last_fetch_error


def _handle_zero_saved_images(
    eval_obj: PropertyEvaluation,
    *,
    http_fetcher: Any,
    last_fetch_error: str,
    all_not_found: bool,
) -> None:
    prop_url = (eval_obj.property_url or "").strip()
    if all_not_found and prop_url:
        probe = _call_html_fetcher(http_fetcher, prop_url)
        if probe.status_code in _DELISTED_HTTP_STATUSES:
            mark_evaluation_delisted(eval_obj, reason=probe.error or f"http_{probe.status_code}")
            return
    if last_fetch_error:
        mark_evaluation_fetch_failed(eval_obj, reason=last_fetch_error)
    else:
        mark_evaluation_no_images_completed(eval_obj)


def fetch_and_store_images_for_evaluation(
    eval_obj: PropertyEvaluation,
    *,
    image_storage: Any,
    max_images: int = DEFAULT_MAX_IMAGES_PER_PROPERTY,
    max_side: int = DEFAULT_MAX_SIDE,
    quality: int = DEFAULT_JPEG_QUALITY,
    http_fetcher: Any = _http_get_bytes,
    dry_run: bool = False,
    allow_playwright_fallback: bool = False,
) -> int:
    """1 物件分の画像を 512px JPEG 圧縮して GCS 保存＆PropertyImage 登録し、保存件数を返す。"""
    candidates, status, err = _resolve_image_candidates_with_status(
        eval_obj,
        max_images=max_images,
        html_fetcher=http_fetcher,
        allow_playwright_fallback=allow_playwright_fallback,
    )
    if status == "delisted":
        mark_evaluation_delisted(eval_obj, reason=err)
        return 0
    if status == "awaiting_cache":
        mark_evaluation_awaiting_cache(eval_obj, reason=err)
        return 0
    if status == "fetch_failed":
        mark_evaluation_fetch_failed(eval_obj, reason=err)
        return 0
    if not candidates:
        mark_evaluation_no_images_completed(eval_obj)
        return 0
    if dry_run:
        return len(candidates)

    saved, last_fetch_error, all_not_found = _save_candidate_images_with_status(
        eval_obj,
        candidates,
        image_storage=image_storage,
        max_side=max_side,
        quality=quality,
        http_fetcher=http_fetcher,
    )
    if saved == 0:
        _handle_zero_saved_images(
            eval_obj,
            http_fetcher=http_fetcher,
            last_fetch_error=last_fetch_error,
            all_not_found=all_not_found,
        )
    return saved


def _update_visual_ext(eval_obj: PropertyEvaluation, updates: dict[str, Any]) -> None:
    ext = getattr(eval_obj, "visual_extended_attributes", None)
    updated_ext = dict(ext) if isinstance(ext, dict) else {}
    updated_ext.update(updates)
    eval_obj.visual_extended_attributes = updated_ext


def mark_evaluation_delisted(eval_obj: PropertyEvaluation, *, reason: str = "") -> None:
    """HTTP 404 / 410 により掲載終了が確定した物件を非公開状態へ遷移させる。"""
    _update_visual_ext(
        eval_obj,
        {"image_fetch_status": "delisted", "image_fetch_error": reason[:200]},
    )
    eval_obj.is_published = False
    eval_obj.delisted_at = timezone.now()
    if hasattr(eval_obj, "save"):
        eval_obj.save(update_fields=["visual_extended_attributes", "is_published", "delisted_at"])


def mark_evaluation_awaiting_cache(eval_obj: PropertyEvaluation, *, reason: str = "awaiting_crawl_cache") -> None:
    """Playwright/通常クロールでの PropertyImageSource キャッシュ登録待ちとして pending を維持する。"""
    _update_visual_ext(
        eval_obj,
        {"image_fetch_status": "awaiting_cache", "image_fetch_error": reason[:200]},
    )
    if hasattr(eval_obj, "save"):
        eval_obj.save(update_fields=["visual_extended_attributes"])


def mark_evaluation_fetch_failed(eval_obj: PropertyEvaluation, *, reason: str = "") -> None:
    """HTTP 503/403/429 やタイムアウト等の取得失敗は completed にせず pending を維持する。"""
    _update_visual_ext(
        eval_obj,
        {"image_fetch_status": "fetch_failed", "image_fetch_error": reason[:200]},
    )
    if hasattr(eval_obj, "save"):
        eval_obj.save(update_fields=["visual_extended_attributes"])


def mark_evaluation_no_images_completed(eval_obj: PropertyEvaluation) -> None:
    """正常応答（200）で元サイトに取得可能な写真が 0 枚と確定した物件を無画像完了状態へ遷移させる。"""
    _update_visual_ext(eval_obj, {"image_fetch_status": "no_images"})
    eval_obj.analysis_status = DELIVERABLE_ANALYSIS_STATUS
    update_fields = ["visual_extended_attributes", "analysis_status"]
    if hasattr(eval_obj, "analyzed_at"):
        eval_obj.analyzed_at = timezone.now()
        update_fields.append("analyzed_at")
    if hasattr(eval_obj, "save"):
        eval_obj.save(update_fields=update_fields)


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


def _base_candidate_queryset() -> Any:
    """公開中・非重複・解析待ち・画像未保存の基本 QuerySet を返す。"""
    saved_image_exists = PropertyImage.objects.filter(evaluation_id=OuterRef("pk")).exclude(local_path="")
    return (
        PropertyEvaluation.objects.filter(
            is_published=True,
            is_anomaly=False,
            duplicate_of__isnull=True,
            analysis_status="pending",
        )
        .annotate(_has_saved_image=Exists(saved_image_exists))
        .filter(_has_saved_image=False)
        .exclude(property_url__isnull=True)
        .exclude(property_url="")
    )


def select_target_ids_by_company(
    companies: list[str],
    *,
    stage1_limit: int = DEFAULT_STAGE1_LIMIT,
    normal_sample_limit: int = DEFAULT_NORMAL_SAMPLE_LIMIT,
    per_company_stage1_limit: int = 300,
    per_company_normal_limit: int = 50,
    seed: int | None = None,
) -> tuple[list[int], list[int]]:
    """会社単位の分割クエリで Stage 1 通過・通常サンプルの evaluation_id を収集する。

    MySQL の index_merge (company, duplicate_of_id, is_published) を活用して
    57 万行テーブルでのタイムアウトを回避する（実測: ローカル 10 社合計約 18 秒）。
    """
    base_qs = _base_candidate_queryset()
    scored_stage1: list[tuple[float, int]] = []
    normal_pool_ids: list[int] = []

    for company in companies:
        co_qs = base_qs.filter(company=company)
        rows = list(
            co_qs.filter(is_first_stage_passed=True)
            .order_by("-p10_discount_pct", "-id")
            .values_list("id", "p10_discount_pct")[: max(1, int(per_company_stage1_limit))]
        )
        for eid, pct in rows:
            score = float(pct) if pct is not None else float("-inf")
            scored_stage1.append((score, int(eid)))
        if normal_sample_limit > 0 and per_company_normal_limit > 0:
            n_ids = list(
                co_qs.filter(is_first_stage_passed=False)
                .order_by("-id")
                .values_list("id", flat=True)[: max(1, int(per_company_normal_limit))]
            )
            normal_pool_ids.extend(int(eid) for eid in n_ids)

    scored_stage1.sort(key=lambda pair: (pair[0], pair[1]), reverse=True)
    stage1_ids = [eid for _, eid in scored_stage1[: max(0, int(stage1_limit))]]

    if normal_sample_limit <= 0 or not normal_pool_ids:
        return stage1_ids, []
    rng = random.Random(seed)
    sample_count = min(int(normal_sample_limit), len(normal_pool_ids))
    normal_ids = rng.sample(normal_pool_ids, sample_count)
    return stage1_ids, normal_ids


def build_and_save_candidate_queue(
    storage: Any,
    *,
    per_company_stage1_limit: int = 300,
    per_company_normal_limit: int = 50,
    gcs_key: str = DEFAULT_STAGE2_CANDIDATE_QUEUE_KEY,
    seed: int | None = None,
) -> dict[str, Any]:
    """会社別分割クエリで local / cloud の候補 ID を抽出し、GCS JSON キューへ保存する。"""
    all_companies = sorted(
        {
            str(co).strip().lower()
            for co in PropertyEvaluation.objects.values_list("company", flat=True).distinct()
            if co
        }
    )
    local_companies = [co for co in all_companies if is_local_image_fetch_company(co)]
    cloud_companies = [co for co in all_companies if not is_local_image_fetch_company(co)]

    local_s1, local_norm = select_target_ids_by_company(
        local_companies,
        stage1_limit=max(len(local_companies) * per_company_stage1_limit, 1),
        normal_sample_limit=max(len(local_companies) * per_company_normal_limit, 0),
        per_company_stage1_limit=per_company_stage1_limit,
        per_company_normal_limit=per_company_normal_limit,
        seed=seed,
    )
    cloud_s1, cloud_norm = select_target_ids_by_company(
        cloud_companies,
        stage1_limit=max(len(cloud_companies) * per_company_stage1_limit, 1),
        normal_sample_limit=max(len(cloud_companies) * per_company_normal_limit, 0),
        per_company_stage1_limit=per_company_stage1_limit,
        per_company_normal_limit=per_company_normal_limit,
        seed=seed,
    )
    payload = build_candidate_queue_payload(
        {"local": local_s1, "cloud": cloud_s1},
        {"local": local_norm, "cloud": cloud_norm},
        source="per_company_backfill",
    )
    save_candidate_queue(storage, payload, gcs_key=gcs_key)
    return payload


def load_target_evaluations_from_queue(
    storage: Any,
    *,
    site_scope: str = "all",
    stage1_limit: int = DEFAULT_STAGE1_LIMIT,
    normal_sample_limit: int = DEFAULT_NORMAL_SAMPLE_LIMIT,
    gcs_key: str = DEFAULT_STAGE2_CANDIDATE_QUEUE_KEY,
) -> list[PropertyEvaluation] | None:
    """GCS JSON 候補キューから対象評価レコードを読み込む。キュー未存在時は None。"""
    payload = load_candidate_queue(storage, gcs_key=gcs_key)
    if not payload:
        return None
    s1_ids, norm_ids = extract_scope_ids(
        payload,
        site_scope,
        stage1_limit=stage1_limit,
        normal_sample_limit=normal_sample_limit,
    )
    ordered_ids = s1_ids + norm_ids
    if not ordered_ids:
        return []
    eligible_ids = set(
        _base_candidate_queryset().filter(id__in=ordered_ids).values_list("id", flat=True)
    )
    filtered_ids = [eid for eid in ordered_ids if eid in eligible_ids]
    return _fetch_evaluations_by_ids(filtered_ids)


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
    base_qs = _apply_site_scope_filter(_base_candidate_queryset(), site_scope)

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
    parser.add_argument(
        "--build-queue",
        action="store_true",
        help="会社別分割クエリで候補 ID を抽出し GCS JSON 候補キューを作成・保存して終了",
    )
    parser.add_argument(
        "--use-queue",
        action="store_true",
        help="GCS JSON 候補キューから対象 ID を読み込む（未存在時は会社別分割クエリへフォールバック）",
    )
    parser.add_argument(
        "--queue-gcs-key",
        default=DEFAULT_STAGE2_CANDIDATE_QUEUE_KEY,
        help="候補キュー JSON の GCS キー",
    )
    parser.add_argument(
        "--playwright-fallback",
        action="store_true",
        help="athome/homes/smtrc 等で PropertyImageSource キャッシュ未登録時に Playwright でオンデマンド取得する",
    )
    return parser.parse_args(argv)


def resolve_target_evaluations_with_queue(
    *,
    site_scope: str = "all",
    stage1_limit: int = DEFAULT_STAGE1_LIMIT,
    normal_sample_limit: int = DEFAULT_NORMAL_SAMPLE_LIMIT,
    use_queue: bool = True,
    storage: Any = None,
    queue_gcs_key: str = DEFAULT_STAGE2_CANDIDATE_QUEUE_KEY,
) -> list[PropertyEvaluation]:
    """GCS 候補キューから対象評価レコードを取得し、未存在時は会社別分割クエリへフォールバックする。"""
    if use_queue:
        queue_storage = storage or get_storage_manager()
        queued = load_target_evaluations_from_queue(
            queue_storage,
            site_scope=site_scope,
            stage1_limit=stage1_limit,
            normal_sample_limit=normal_sample_limit,
            gcs_key=queue_gcs_key,
        )
        if queued is not None:
            logger.info("Loaded %d target evaluations from GCS queue (%s)", len(queued), queue_gcs_key)
            return queued
        logger.warning("GCS queue not found (%s); falling back to per-company split query", queue_gcs_key)
        companies = (
            sorted(LOCAL_IMAGE_FETCH_COMPANIES)
            if site_scope == "local"
            else sorted(
                {
                    str(co).strip().lower()
                    for co in PropertyEvaluation.objects.values_list("company", flat=True).distinct()
                    if co and matches_site_scope(co, site_scope)
                }
            )
        )
        s1_ids, norm_ids = select_target_ids_by_company(
            companies,
            stage1_limit=stage1_limit,
            normal_sample_limit=normal_sample_limit,
        )
        return _fetch_evaluations_by_ids(s1_ids + norm_ids)
    return select_target_evaluations(
        site_scope=site_scope,
        stage1_limit=stage1_limit,
        normal_sample_limit=normal_sample_limit,
    )


def _resolve_targets_for_main(args: argparse.Namespace) -> list[PropertyEvaluation]:
    return resolve_target_evaluations_with_queue(
        site_scope=args.site_scope,
        stage1_limit=args.limit,
        normal_sample_limit=args.normal_sample_limit,
        use_queue=bool(args.use_queue),
        queue_gcs_key=args.queue_gcs_key,
    )


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.build_queue:
        storage = get_storage_manager()
        payload = build_and_save_candidate_queue(
            storage,
            per_company_stage1_limit=args.limit,
            per_company_normal_limit=args.normal_sample_limit,
            gcs_key=args.queue_gcs_key,
        )
        logger.info(
            "Built candidate queue (%s): local(s1=%d, norm=%d) cloud(s1=%d, norm=%d)",
            args.queue_gcs_key,
            len(payload["local"]["stage1_ids"]),
            len(payload["local"]["normal_sample_ids"]),
            len(payload["cloud"]["stage1_ids"]),
            len(payload["cloud"]["normal_sample_ids"]),
        )
        return 0
    targets = _resolve_targets_for_main(args)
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
            allow_playwright_fallback=args.playwright_fallback,
        )
        total_saved += count
    logger.info("Finished image fetch: properties=%d, images=%d", len(targets), total_saved)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
