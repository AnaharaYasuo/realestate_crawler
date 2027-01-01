"""
全サイト共通・クロール時の画像 URL 配列軽量キャッシュユーティリティ (Issue #2809)。

詳細ページ HTML (soup) のパース直後に画像バイナリをダウンロードせず、
クレンジング・重複除去済みの画像 URL 配列のみを PropertyImageSource へ保存する。
"""

from __future__ import annotations

import logging
from typing import Any

from package.utils.image_handler import clean_images, extract_images_from_soup

logger = logging.getLogger(__name__)

MAX_CACHED_IMAGE_URLS = 20
_MAX_URL_LENGTH = 500


def extract_clean_image_candidates(
    soup: Any,
    page_url: str,
    *,
    max_images: int = MAX_CACHED_IMAGE_URLS,
    parser: Any = None,
) -> list[dict[str, str]]:
    """BeautifulSoup からクレンジング・重複除去済みの画像 URL 配列を抽出する（HTTP アクセスなし）。

    parser が渡された場合は共通契約 ``parser.parse_image_urls(soup, page_url)`` を優先利用する。
    """
    if soup is None or not page_url:
        return []
    if parser is not None and hasattr(parser, "parse_image_urls"):
        cleaned = parser.parse_image_urls(soup, page_url) or []
    else:
        raw_images = extract_images_from_soup(soup, page_url)
        cleaned = clean_images(raw_images)
    seen: set[str] = set()
    unique: list[dict[str, str]] = []
    for entry in cleaned:
        url = str(entry.get("url") or "").strip()
        if not url or not url.startswith(("http://", "https://")) or url in seen:
            continue
        seen.add(url)
        unique.append(
            {
                "url": url,
                "label": str(entry.get("label") or "")[:200],
                "category": str(entry.get("category") or "interior")[:50],
            }
        )
        if len(unique) >= max_images:
            break
    return unique


def save_property_image_source(
    page_url: str,
    company: str,
    property_type: str,
    images: list[dict[str, str]],
) -> bool:
    """PropertyImageSource へ物件画像 URL 配列を upsert する。"""
    clean_url = (page_url or "").strip()
    if not clean_url or len(clean_url) > _MAX_URL_LENGTH or not images:
        return False
    from package.models.evaluation import PropertyImageSource

    PropertyImageSource.objects.update_or_create(
        property_url=clean_url,
        defaults={
            "company": (company or "")[:50],
            "property_type": (property_type or "")[:50],
            "image_urls": images,
            "image_count": len(images),
        },
    )
    return True
