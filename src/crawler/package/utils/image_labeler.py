"""
PropertyImage 10カテゴリ AI 詳細ラベリングモジュール (Issue #2799 / Round 4-B Phase 1)。

- 1物件1AIリクエスト原則に従い、1物件に紐づく複数画像を 1 回の gemini-2.5-flash-lite コールで一括分類する。
- 未判定・不正出力時はダミー値を補完せず、空文字 / None を返す。
"""

from __future__ import annotations

import collections
import io
import json
import logging
import os
from collections.abc import Iterable, Sequence
from typing import Any

from package.utils.gemini_rate_limiter import (
    DEFAULT_GEMINI_FALLBACK_MODELS,
    DEFAULT_GEMINI_PRIMARY_MODEL,
    generate_content_with_fallback,
)
from PIL import Image

logger = logging.getLogger(__name__)

DEFAULT_IMAGE_LABEL_MODEL = DEFAULT_GEMINI_PRIMARY_MODEL
DEFAULT_THUMBNAIL_MAX_SIDE = 512

VALID_IMAGE_AI_LABELS: tuple[str, ...] = (
    "plot_plan",
    "floor_plan",
    "exterior_building",
    "front_road_and_access",
    "retaining_wall_or_slope",
    "common_area",
    "interior_living",
    "interior_water",
    "view_or_balcony",
    "noise_or_surroundings",
)
_VALID_LABEL_SET: frozenset[str] = frozenset(VALID_IMAGE_AI_LABELS)

IMAGE_LABEL_PROMPT_TEMPLATE = """あなたは日本の不動産査定パイプラインの画像分類器です。
添付された {count} 枚の物件画像を順番通り（index: 0 〜 {last_index}）に判定し、
各画像に最も当てはまるラベルを以下の 10 種類から 1 つだけ選んでください。

【許可ラベル（これ以外の文字列は禁止）】
- plot_plan: 区画図・敷地配置図・測量図・公図・土地形状図
- floor_plan: 間取り図・平面図
- exterior_building: 建物外観（戸建・アパート・マンション全体や外壁）
- front_road_and_access: 前面道路・接道状況・アプローチ・駐車場・道路との高低差
- retaining_wall_or_slope: 擁壁・石垣・法面・崖・傾斜地などの現地地形
- common_area: 共用部・エントランス・ロビー・共用廊下・階段・ゴミ置場・ポスト
- interior_living: 居室・リビング・ダイニング・和室・洋室・収納・玄関内部
- interior_water: キッチン・浴室・トイレ・洗面台・洗濯機置場などの水回り
- view_or_balcony: バルコニー・ベランダ・庭・眺望・日当たり
- noise_or_surroundings: 周辺地図・現地案内図・駅・スーパー・学校・ロゴ・NoImage・広告バナー

【出力形式（JSON配列のみ・余計な説明禁止）】
[
  {{"index": 0, "label": "plot_plan", "confidence": 0.95}},
  ...
]
"""


def prepare_thumbnail_image(
    image_bytes: bytes, max_side: int = DEFAULT_THUMBNAIL_MAX_SIDE
) -> Image.Image | None:
    """画像バイト列を低コスト推論向けの RGB サムネイル (PIL.Image) へ変換する。"""
    if not image_bytes:
        return None
    try:
        with Image.open(io.BytesIO(image_bytes)) as img:
            rgb = img.convert("RGB")
            rgb.thumbnail((max_side, max_side))
            return rgb.copy()
    except Exception as exc:  # noqa: BLE001
        logger.debug("Failed to decode image bytes for labeling: %s", exc)
        return None


def _strip_markdown_fences(text: str) -> str:
    cleaned = (text or "").strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    return cleaned


def _extract_json_array_text(text: str) -> str:
    cleaned = _strip_markdown_fences(text)
    start = cleaned.find("[")
    end = cleaned.rfind("]")
    if start == -1 or end == -1 or end < start:
        return ""
    return cleaned[start : end + 1]


def _clamp_confidence(raw: Any) -> float | None:
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    return round(min(1.0, max(0.0, val)), 4)


def parse_image_label_response(
    text: str, expected_count: int
) -> list[dict[str, Any]]:
    """Gemini の JSON 配列出力を検証・正規化する（不正・欠落要素はダミー値なし）。"""
    results: list[dict[str, Any]] = [
        {"index": i, "label": "", "confidence": None} for i in range(max(0, expected_count))
    ]
    json_str = _extract_json_array_text(text)
    if not json_str or expected_count <= 0:
        return results
    try:
        parsed = json.loads(json_str)
    except json.JSONDecodeError:
        logger.warning("Failed to parse JSON array from image labeler response")
        return results
    if not isinstance(parsed, list):
        return results

    for entry in parsed:
        if not isinstance(entry, dict):
            continue
        idx = entry.get("index")
        if not isinstance(idx, int) or idx < 0 or idx >= expected_count:
            continue
        raw_label = str(entry.get("label") or "").strip()
        if raw_label not in _VALID_LABEL_SET:
            continue
        results[idx] = {
            "index": idx,
            "label": raw_label,
            "confidence": _clamp_confidence(entry.get("confidence")),
        }
    return results


def _build_default_genai_client() -> Any:
    from google import genai

    api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is not configured")
    return genai.Client(api_key=api_key)


def label_property_images_with_flash_lite(
    image_bytes_list: Sequence[bytes],
    *,
    client: Any = None,
    model: str = DEFAULT_IMAGE_LABEL_MODEL,
    max_side: int = DEFAULT_THUMBNAIL_MAX_SIDE,
) -> tuple[list[dict[str, Any]], str]:
    """
    1物件分の画像バイト列を 1 回の Gemini Flash-Lite リクエストでまとめて 10 カテゴリ分類する。
    デコード不能な画像はスキップし、元のインデックスに対応付けて返す。
    """
    total = len(image_bytes_list)
    empty_results = [{"index": i, "label": "", "confidence": None} for i in range(total)]
    if total == 0:
        return empty_results, model

    valid_pairs: list[tuple[int, Image.Image]] = []
    for idx, raw_bytes in enumerate(image_bytes_list):
        thumb = prepare_thumbnail_image(raw_bytes, max_side=max_side)
        if thumb is not None:
            valid_pairs.append((idx, thumb))

    if not valid_pairs:
        return empty_results, model

    genai_client = client if client is not None else _build_default_genai_client()
    prompt = IMAGE_LABEL_PROMPT_TEMPLATE.format(
        count=len(valid_pairs),
        last_index=len(valid_pairs) - 1,
    )
    contents: list[Any] = [prompt, *(img for _, img in valid_pairs)]
    response, used_model = generate_content_with_fallback(
        genai_client,
        contents,
        primary_model=model,
        fallback_models=DEFAULT_GEMINI_FALLBACK_MODELS,
    )
    resp_text = getattr(response, "text", "") or ""
    compact_results = parse_image_label_response(resp_text, len(valid_pairs))

    mapped = list(empty_results)
    for compact_idx, (orig_idx, _) in enumerate(valid_pairs):
        item = compact_results[compact_idx]
        mapped[orig_idx] = {
            "index": orig_idx,
            "label": item["label"],
            "confidence": item["confidence"],
        }
    return mapped, used_model


def summarize_image_label_breakdown(
    rows: Iterable[dict[str, Any]],
) -> dict[str, Any]:
    """
    PropertyImage のラベリング結果から、全体・物件種別別・旧カテゴリ比較の内訳サマリーを集計する。
    各要素は {"ai_label": str, "category": str, "property_type": str} を想定する。
    """
    overall: collections.Counter[str] = collections.Counter()
    by_property_type: dict[str, collections.Counter[str]] = collections.defaultdict(
        collections.Counter
    )
    legacy_vs_ai: dict[str, collections.Counter[str]] = collections.defaultdict(
        collections.Counter
    )
    total = 0
    labeled_count = 0

    for row in rows:
        total += 1
        ai_lbl = str(row.get("ai_label") or "").strip() or "unlabeled"
        if ai_lbl != "unlabeled":
            labeled_count += 1
        ptype = str(row.get("property_type") or "unknown").strip() or "unknown"
        legacy_cat = str(row.get("category") or "unknown").strip() or "unknown"
        overall[ai_lbl] += 1
        by_property_type[ptype][ai_lbl] += 1
        legacy_vs_ai[legacy_cat][ai_lbl] += 1

    overall_pct = {
        k: round((v / total) * 100.0, 2) if total > 0 else 0.0
        for k, v in overall.most_common()
    }
    return {
        "total_images": total,
        "labeled_images": labeled_count,
        "unlabeled_images": total - labeled_count,
        "overall_counts": dict(overall.most_common()),
        "overall_pct": overall_pct,
        "by_property_type": {
            pt: dict(cnt.most_common()) for pt, cnt in sorted(by_property_type.items())
        },
        "legacy_category_vs_ai_label": {
            cat: dict(cnt.most_common()) for cat, cnt in sorted(legacy_vs_ai.items())
        },
    }
