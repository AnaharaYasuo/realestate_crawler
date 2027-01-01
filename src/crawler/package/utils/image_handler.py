import io
import json
import logging
import os
import re
from urllib.parse import urljoin

import requests
from django.utils import timezone
from google import genai
from google.genai import types
from package.models.evaluation import PropertyEvaluation
from package.utils.gemini_rate_limiter import get_gemini_flash_limiter
from package.utils.http_client import fetch_image_bytes
from package.utils.opencv_image_analyzer import analyze_pil_images_with_opencv
from package.utils.plot_shape_analyzer import calculate_nta_irregular_discount
from PIL import Image

logger = logging.getLogger(__name__)

# 1日のGemini API上限数
MAX_DAILY_IMAGE_ANALYSIS = 200

# 除外対象の不要キーワード（周辺環境、ダミー、広告、ロゴなど）
# Note (Issue #2799): '道路' は前面道路・接道幅員・擁壁判定に不可欠なため除外対象から外す
REJECT_KEYWORDS = [
    '周辺', '環境', '駅', '学校', '店舗', 'スーパー', '地図', '街なみ',
    '街並み', 'コンビニ', 'ドラッグストア', '小学校', '中学校', '病院',
    '公園', '役所', '郵便局', '銀行', 'バス停', '現地案内図',
    '案内図', 'logo', 'map', 'banner', 'dummy', 'noimage', 'noimg',
    'loading_', 'loading.gif', 'enlarge.gif', 'facebook.com/tr',
    'doubleclick.net', 'bat.bing.com', 'beacon', 'tr.line.me',
    'adsct', 'analytics.twitter', 'googleadservices', '担当者',
    'ロゴ', '案内', '案内板', '看板', 'ライフインフォメーション'
]

# 各カテゴリのホワイトリストキーワード
PLOT_PLAN_KEYWORDS = ['区画', '敷地配置', '土地図', '公図', '測量図', '実測図', '区画図']
LAYOUT_KEYWORDS = ['間取', '平面']
EXTERIOR_KEYWORDS = [
    '外観', '建物', 'エントランス', '共有', 'ロビー', 'アプローチ', '庭',
    '前面道路', '接道', '擁壁', '駐車場', '現地',
]

_PLACEHOLDER_SRC_MARKERS = ("loading", "noimage", "noimg")


def _pick_img_src(img) -> str | None:
    """Prefer lazy-load attributes before placeholder src values."""
    fallback = None
    for attr in ("data-src", "data-original", "data-lazy", "data-echo", "src"):
        raw = img.get(attr)
        if not raw:
            continue
        val = str(raw).strip()
        if not val or val.startswith("data:"):
            continue
        val_lower = val.lower()
        if attr != "src" or not any(m in val_lower for m in _PLACEHOLDER_SRC_MARKERS):
            return val
        if fallback is None:
            fallback = val
    return fallback


def extract_images_from_soup(soup, base_url):
    """BeautifulSoupオブジェクトから画像URLとラベル（alt属性や周囲のテキスト）のリストを抽出する。"""
    images = []
    if not soup:
        return images

    for img in soup.find_all("img"):
        src = _pick_img_src(img)
        if not src:
            continue

        full_url = urljoin(base_url, src)
        alt = (img.get("alt") or "").strip()
        parent_text = img.parent.get_text(strip=True) if img.parent else ""
        label = f"{alt} {parent_text}".strip()

        images.append({
            "url": full_url,
            "label": label
        })

    return images


def _is_rejected_image(label_lower: str, url_lower: str) -> bool:
    """除外キーワードに合致するか判定する。"""
    return any(kw.lower() in label_lower or kw.lower() in url_lower for kw in REJECT_KEYWORDS)


def _detect_image_category(label_lower: str, url_lower: str) -> str | None:
    """ラベルとURLから画像カテゴリ（plot_plan, layout, exterior, interior）を判定する。"""
    if any(kw.lower() in label_lower or kw.lower() in url_lower for kw in PLOT_PLAN_KEYWORDS):
        return 'plot_plan'
    if any(kw.lower() in label_lower or kw.lower() in url_lower for kw in LAYOUT_KEYWORDS):
        return 'layout'
    if any(kw.lower() in label_lower or kw.lower() in url_lower for kw in EXTERIOR_KEYWORDS):
        return 'exterior'
    return 'interior'


def clean_images(images_list):
    """画像のリストを入力とし、不要な画像を除外してホワイトリストカテゴリに分類して返す。"""
    cleaned = []
    for img in images_list:
        url = img.get("url", "") or ""
        label = img.get("label", "") or ""
        url_lower = url.lower()
        label_lower = label.lower()

        if _is_rejected_image(label_lower, url_lower):
            continue

        category = _detect_image_category(label_lower, url_lower)
        cleaned.append({
            "url": url,
            "label": label,
            "category": category
        })
    return cleaned


def verify_image_bytes(image_bytes):
    """バイト列が有効な画像であるか検証し、単色画像や極端に小さい画像でないかチェックする。"""
    if not image_bytes or len(image_bytes) < 1000:
        return False
        
    try:
        with Image.open(io.BytesIO(image_bytes)) as img:
            img.verify()
            
        with Image.open(io.BytesIO(image_bytes)) as img:
            width, height = img.size
            if width < 50 or height < 50:
                return False
                
            img_small = img.resize((10, 10)).convert("RGB")
            pixels = list(img_small.getdata())
            first_pixel = pixels[0]
            is_monochrome = all(p == first_pixel for p in pixels)
            if is_monochrome:
                return False
                
        return True
    except Exception as e:  # noqa: BLE001
        logger.debug(f"Image verification failed: {e}")
        return False


def check_daily_analysis_limit():
    """本日の画像解析実行数が上限（200件）に達しているか確認する。"""
    today_start = timezone.now().replace(hour=0, minute=0, second=0, microsecond=0)
    count = PropertyEvaluation.objects.filter(
        analysis_status__in=['processing', 'completed'],
        analyzed_at__gte=today_start
    ).count()
    return count < MAX_DAILY_IMAGE_ANALYSIS


# Alias for test backwards-compatibility
check_api_budget_cap = check_daily_analysis_limit


EXTENDED_VISUAL_ATTRIBUTE_KEYS: tuple[str, ...] = (
    "flagpole_alley_length_m",
    "parking_car_count_realistic",
    "has_setback_or_private_road_note",
    "usable_flat_land_ratio",
    "is_terraced_or_shared_wall_visual",
    "elevation_access_type",
    "adjacent_nuisance_visible",
    "common_area_management_grade",
    "has_3point_unit_bath",
    "has_windowless_bedroom",
    "has_legacy_plumbing_fixture",
    "view_blockage_severity",
    "has_clutter_or_mold_or_tilt",
    "visual_text_contradiction_flags",
)

_BALANCED_AI_LABEL_ORDER: tuple[str, ...] = (
    "plot_plan",
    "floor_plan",
    "front_road_and_access",
    "retaining_wall_or_slope",
    "exterior_building",
    "interior_water",
    "common_area",
    "interior_living",
    "view_or_balcony",
)


def _opt_float(val: object) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _opt_int(val: object) -> int | None:
    f = _opt_float(val)
    return int(round(f)) if f is not None else None


def _opt_bool(val: object) -> bool | None:
    return bool(val) if isinstance(val, bool) else None


def _opt_str_list(val: object) -> list[str]:
    if not isinstance(val, list):
        return []
    return [str(x).strip() for x in val if str(x).strip()]


def _extract_extended_visual_attributes(data: dict) -> dict:
    """拡張14視覚属性を型検証して抽出し、未取得は None / 'unknown' / [] のまま保持する (Issue #2813)。"""
    elev = str(data.get("elevation_access_type") or "unknown").strip().lower()
    if elev not in ("flat", "slope", "stairs_only", "below_road", "unknown"):
        elev = "unknown"
    view = str(data.get("view_blockage_severity") or "unknown").strip().lower()
    if view not in ("none", "partial", "wall_adjacent", "unknown"):
        view = "unknown"
    return {
        "flagpole_alley_length_m": _opt_float(data.get("flagpole_alley_length_m")),
        "parking_car_count_realistic": _opt_int(data.get("parking_car_count_realistic")),
        "has_setback_or_private_road_note": _opt_bool(data.get("has_setback_or_private_road_note")),
        "usable_flat_land_ratio": _opt_float(data.get("usable_flat_land_ratio")),
        "is_terraced_or_shared_wall_visual": _opt_bool(data.get("is_terraced_or_shared_wall_visual")),
        "elevation_access_type": elev,
        "adjacent_nuisance_visible": _opt_str_list(data.get("adjacent_nuisance_visible")),
        "common_area_management_grade": _opt_float(data.get("common_area_management_grade")),
        "has_3point_unit_bath": _opt_bool(data.get("has_3point_unit_bath")),
        "has_windowless_bedroom": _opt_bool(data.get("has_windowless_bedroom")),
        "has_legacy_plumbing_fixture": _opt_bool(data.get("has_legacy_plumbing_fixture")),
        "view_blockage_severity": view,
        "has_clutter_or_mold_or_tilt": _opt_bool(data.get("has_clutter_or_mold_or_tilt")),
        "visual_text_contradiction_flags": _opt_str_list(data.get("visual_text_contradiction_flags")),
    }


def _dedupe_non_noise_images(cleaned_images: list[dict]) -> list[dict]:
    seen_urls: set[str] = set()
    unique_items: list[dict] = []
    for item in cleaned_images:
        url = item.get("url")
        ai_lbl = str(item.get("ai_label") or "").strip().lower()
        if not url or url in seen_urls or ai_lbl == "noise_or_surroundings":
            continue
        seen_urls.add(url)
        unique_items.append(item)
    return unique_items


def select_balanced_images_for_analysis(cleaned_images: list[dict], max_images: int = 6) -> list[dict]:
    """ai_label (10カテゴリ) があればノイズを除外し、各重要カテゴリからバランス良く代表画像を選抜する (Issue #2813)。"""
    unique_items = _dedupe_non_noise_images(cleaned_images)
    if not any(item.get("ai_label") for item in unique_items):
        category_priority = {"plot_plan": 0, "layout": 1, "exterior": 2, "interior": 3}
        return sorted(unique_items, key=lambda x: category_priority.get(x.get("category", ""), 99))[:max_images]

    buckets: dict[str, list[dict]] = {}
    for item in unique_items:
        key = str(item.get("ai_label") or item.get("category") or "other").strip().lower()
        buckets.setdefault(key, []).append(item)

    selected: list[dict] = []
    used_urls: set[str] = set()
    for lbl in _BALANCED_AI_LABEL_ORDER:
        if len(selected) < max_images and buckets.get(lbl):
            picked = buckets[lbl].pop(0)
            selected.append(picked)
            used_urls.add(picked["url"])

    remaining = [item for item in unique_items if item["url"] not in used_urls]
    selected.extend(remaining[: max(0, max_images - len(selected))])
    return selected


def _parse_gemini_analysis_response(text: str, default_result: dict) -> dict:
    """Gemini APIのテキストレスポンスからJSONをパースし、評価結果辞書を構築する（ダミー3.5/medium補完なし）。"""
    start = text.find('{')
    end = text.rfind('}')
    if start == -1 or end == -1 or end < start:
        logger.warning(f"Failed to parse Gemini response: {text}")
        return default_result

    data = json.loads(text[start : end + 1])
    result = default_result.copy()

    shadow_ratio = _opt_float(data.get('shadow_area_ratio'))
    nta_discount = None
    shape_score_100 = None
    if shadow_ratio is not None:
        nta_discount = calculate_nta_irregular_discount(shadow_ratio)
        shape_score_100 = round(max(0.0, min(100.0, 100.0 - (shadow_ratio * 100.0))), 1)

    ext_attrs = _extract_extended_visual_attributes(data)
    result.update({
        'interior_score': _opt_float(data.get('interior_score')),
        'layout_score': _opt_float(data.get('layout_score')),
        'plot_shape_type': str(data.get('plot_shape_type') or 'unknown'),
        'plot_shape_description': str(data.get('plot_shape_description') or ''),
        'maintenance_score': _opt_float(data.get('maintenance_score')),
        'maintenance_comment': str(data.get('maintenance_comment') or ''),
        'shadow_area_ratio': shadow_ratio,
        'frontage_length_est': _opt_float(data.get('frontage_length_est')),
        'road_width_est': _opt_float(data.get('road_width_est')),
        'passage_width': _opt_float(data.get('passage_width')),
        'shape_score_100': shape_score_100,
        'nta_irregular_discount': nta_discount,
        'retaining_wall_risk': str(data.get('retaining_wall_risk') or 'none'),
        'ground_elevation_diff_m': _opt_float(data.get('ground_elevation_diff_m')),
        'demolition_difficulty': str(data.get('demolition_difficulty') or 'unknown'),
        'utility_pole_risk': str(data.get('utility_pole_risk') or 'none'),
        'foundation_crack_risk': _opt_bool(data.get('foundation_crack_risk')),
        'water_leak_risk': _opt_bool(data.get('water_leak_risk')),
        'stair_steepness': str(data.get('stair_steepness') or 'unknown'),
        'indoor_washing_machine_space': str(data.get('indoor_washing_machine_space') or 'unknown'),
        'exposed_pipes_risk': _opt_bool(data.get('exposed_pipes_risk')),
        'renovation_budget_tier': str(data.get('renovation_budget_tier') or 'unknown'),
        'visual_extended_attributes': ext_attrs,
    })
    return result


def analyze_property_images_with_gemini(cleaned_images):
    """選別された画像群をGeminiに渡し、画像特化の画地幾何およびプロ目線リスク予測を実行する。"""
    default_result = {
        'interior_score': 3.5,
        'layout_score': 3.5,
        'plot_shape_type': 'unknown',
        'plot_shape_description': '',
        'maintenance_score': 3.5,
        'maintenance_comment': '',
        'shadow_area_ratio': None,
        'frontage_length_est': None,
        'road_width_est': None,
        'passage_width': None,
        'shape_score_100': None,
        'nta_irregular_discount': None,
        'retaining_wall_risk': 'none',
        'ground_elevation_diff_m': None,
        'demolition_difficulty': 'medium',
        'utility_pole_risk': 'none',
        'foundation_crack_risk': None,
        'water_leak_risk': None,
        'stair_steepness': 'unknown',
        'indoor_washing_machine_space': 'unknown',
        'exposed_pipes_risk': None,
        'renovation_budget_tier': 'tier_medium',
    }

    if not cleaned_images:
        return default_result

    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        logger.warning("GEMINI_API_KEY not configured. Skipping Gemini image analysis.")
        return default_result

    # Deduplicate by URL and prioritize 'plot_plan' first
    seen_urls = set()
    unique_images = []
    for img in cleaned_images:
        url = img.get("url")
        if url and url not in seen_urls:
            seen_urls.add(url)
            unique_images.append(img)

    category_priority = {"plot_plan": 0, "layout": 1, "exterior": 2, "interior": 3}
    sorted_images = sorted(
        unique_images,
        key=lambda x: category_priority.get(x.get("category", ""), 99)
    )

    images_to_send = []
    for item in sorted_images[:5]:
        url = item.get("url")
        try:
            raw_bytes = fetch_image_bytes(url, timeout=10)
            if raw_bytes and verify_image_bytes(raw_bytes):
                img = Image.open(io.BytesIO(raw_bytes))
                images_to_send.append(img)
        except Exception as e:  # noqa: BLE001
            logger.debug(f"Failed to load image for Gemini: {e}")

    if not images_to_send:
        logger.warning("No valid images downloaded. Using default analysis result.")
        return default_result

    try:
        with genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(timeout=30000)
        ) as client:
            prompt = """
あなたはお不動産買い付けのプロ査定士です。提供された画像群（区画図・配置図、間取り図、外観、内装など）から、
画像からしか視認できない画地幾何指標およびコストリスクを厳密に査定し、以下のJSON形式で回答してください。

```json
{
  "interior_score": 1.0〜5.0,
  "layout_score": 1.0〜5.0,
  "plot_shape_type": "regular" | "irregular" | "flagpole" | "unknown",
  "plot_shape_description": "土地形状の具体的特徴",
  "maintenance_score": 1.0〜5.0,
  "maintenance_comment": "外観状態の評価",
  "shadow_area_ratio": 0.0〜1.0 (区画図がある場合のかげ地割合。ない場合はnull),
  "frontage_length_est": 推定間口幅(m) または null,
  "road_width_est": 推定前面道路幅(m) または null,
  "passage_width": 旗竿地の場合の通路幅(m) または null,
  "retaining_wall_risk": "none" | "rc_legal" | "stone_masonry" | "two_tier_illegal",
  "ground_elevation_diff_m": 道路との高低差(m) または null,
  "demolition_difficulty": "low" | "medium" | "high",
  "utility_pole_risk": "none" | "pole" | "guy_wire",
  "foundation_crack_risk": true | false,
  "water_leak_risk": true | false,
  "stair_steepness": "normal" | "steep" | "unknown",
  "indoor_washing_machine_space": "indoor" | "outdoor" | "unknown",
  "exposed_pipes_risk": true | false,
  "renovation_budget_tier": "tier_none" | "tier_light" | "tier_medium" | "tier_heavy" | "tier_full"
}
```
"""

            from package.utils.gemini_rate_limiter import (
                DEFAULT_GEMINI_PRIMARY_MODEL,
                generate_content_with_fallback,
            )
            response, _used_model = generate_content_with_fallback(
                client,
                [prompt] + images_to_send,
                primary_model=os.getenv('GEMINI_VISION_MODEL', DEFAULT_GEMINI_PRIMARY_MODEL),
                limiter=get_gemini_flash_limiter(),
            )
            return _parse_gemini_analysis_response(response.text, default_result)
    except Exception:
        logger.exception("Error during Gemini image analysis")
        return default_result


def _default_image_analysis_result() -> dict:
    """未判定・欠損時のデフォルト辞書（楽観ダミー 3.5 / medium / tier_medium を廃止, Issue #2813）。"""
    return {
        'interior_score': None,
        'layout_score': None,
        'plot_shape_type': 'unknown',
        'plot_shape_description': '',
        'maintenance_score': None,
        'maintenance_comment': '',
        'shadow_area_ratio': None,
        'frontage_length_est': None,
        'road_width_est': None,
        'passage_width': None,
        'shape_score_100': None,
        'nta_irregular_discount': None,
        'retaining_wall_risk': 'none',
        'ground_elevation_diff_m': None,
        'demolition_difficulty': 'unknown',
        'utility_pole_risk': 'none',
        'foundation_crack_risk': None,
        'water_leak_risk': None,
        'stair_steepness': 'unknown',
        'indoor_washing_machine_space': 'unknown',
        'exposed_pipes_risk': None,
        'renovation_budget_tier': 'unknown',
        'visual_extended_attributes': {},
    }


def _open_valid_pil_image(image_bytes: bytes, category: str) -> Image.Image | None:
    if not image_bytes:
        return None
    if verify_image_bytes(image_bytes):
        return Image.open(io.BytesIO(image_bytes))
    if category in ('plot_plan', 'layout'):
        try:
            with Image.open(io.BytesIO(image_bytes)) as probe:
                w, h = probe.size
                if w < 150 or h < 150:
                    return None
                small = list(probe.resize((12, 12)).convert('RGB').getdata())
                if all(px == small[0] for px in small):
                    return None
            return Image.open(io.BytesIO(image_bytes))
        except Exception:  # noqa: BLE001
            return None
    return None


def _fetch_single_pil_image(url: str, cat: str) -> Image.Image | None:
    try:
        raw_bytes = fetch_image_bytes(url, timeout=10)
        if raw_bytes:
            return _open_valid_pil_image(raw_bytes, cat)
    except Exception as exc:  # noqa: BLE001
        logger.debug("Failed to download image for hybrid analysis: %s", exc)
    return None


def _download_categorized_images(cleaned_images: list[dict], max_images: int = 6) -> list[tuple[str, Image.Image]]:
    selected_items = select_balanced_images_for_analysis(cleaned_images, max_images=max_images)
    loaded: list[tuple[str, Image.Image]] = []
    for item in selected_items:
        url = str(item.get('url') or '')
        cat = str(item.get('category') or 'interior')
        pil_img = _fetch_single_pil_image(url, cat) if url else None
        if pil_img is not None:
            loaded.append((cat, pil_img))
    return loaded


_GEMINI_SEMANTIC_KEYS: tuple[str, ...] = (
    'retaining_wall_risk',
    'ground_elevation_diff_m',
    'demolition_difficulty',
    'utility_pole_risk',
    'foundation_crack_risk',
    'water_leak_risk',
    'stair_steepness',
    'indoor_washing_machine_space',
    'exposed_pipes_risk',
    'renovation_budget_tier',
    'frontage_length_est',
    'road_width_est',
    'maintenance_comment',
    'layout_score',
    'visual_extended_attributes',
)


def _apply_gemini_semantic_and_blended_scores(fused: dict, cv_res: dict, gemini_res: dict) -> None:
    for k in _GEMINI_SEMANTIC_KEYS:
        val = gemini_res.get(k)
        if val is not None and val != '':
            fused[k] = val

    for score_key in ('interior_score', 'maintenance_score'):
        g_val = gemini_res.get(score_key)
        c_val = cv_res.get(score_key)
        if isinstance(g_val, (int, float)) and isinstance(c_val, (int, float)):
            fused[score_key] = round(0.4 * float(c_val) + 0.6 * float(g_val), 2)


def _apply_geometry_fallback_fields(fused: dict, cv_res: dict, gemini_res: dict) -> None:
    g_shape = gemini_res.get('plot_shape_type')
    if cv_res.get('shadow_area_ratio') is not None:
        if fused.get('plot_shape_type') == 'unknown' and g_shape:
            fused['plot_shape_type'] = g_shape
        return
    for geom_key in ('shadow_area_ratio', 'shape_score_100', 'nta_irregular_discount', 'passage_width'):
        if gemini_res.get(geom_key) is not None:
            fused[geom_key] = gemini_res[geom_key]
    if g_shape and g_shape != 'unknown':
        fused['plot_shape_type'] = g_shape


def _fuse_opencv_and_gemini_results(base_res: dict, cv_res: dict, gemini_res: dict | None) -> dict:
    fused = base_res.copy()
    for k, v in cv_res.items():
        if v is not None and v != '':
            fused[k] = v
    if not gemini_res:
        return fused
    _apply_gemini_semantic_and_blended_scores(fused, cv_res, gemini_res)
    _apply_geometry_fallback_fields(fused, cv_res, gemini_res)
    return fused


STRICT_VISION_ANALYSIS_PROMPT = """あなたは日本の不動産買い付けのプロ査定士です。
提供された物件画像群のみを根拠に、以下の厳格ルールに従って JSON のみ出力してください。

【厳格ルール】
1. 該当箇所が画像に写っていない・判断できない項目は、絶対に推測で埋めず必ず null（または "unknown" / []）にする。
2. 間口・道路幅・路地幅・路地長さは、区画図・測量図に寸法数値（例: 2.0m, 12.50m）が記載されていればそれを最優先で読み取る。
3. ground_elevation_diff_m は道路面を基準に高台なら正（+）、窪地なら負（-）の符号付きで返す。
4. interior_score / layout_score / maintenance_score / common_area_management_grade は 1.0(致命的劣化/難あり)〜3.0(築年相応)〜5.0(新築・フルリノベ/良好) の基準で採点し、該当画像がなければ null。

{
  "interior_score": float or null,
  "layout_score": float or null,
  "maintenance_score": float or null,
  "maintenance_comment": "",
  "plot_shape_type": "regular" | "irregular" | "flagpole" | "unknown",
  "plot_shape_description": "",
  "shadow_area_ratio": float or null,
  "frontage_length_est": float or null,
  "road_width_est": float or null,
  "passage_width": float or null,
  "retaining_wall_risk": "none" | "rc_legal" | "stone_masonry" | "two_tier_illegal",
  "ground_elevation_diff_m": float or null,
  "demolition_difficulty": "low" | "medium" | "high" | "unknown",
  "utility_pole_risk": "none" | "pole" | "guy_wire",
  "foundation_crack_risk": bool or null,
  "water_leak_risk": bool or null,
  "stair_steepness": "normal" | "steep" | "unknown",
  "indoor_washing_machine_space": "indoor" | "outdoor" | "unknown",
  "exposed_pipes_risk": bool or null,
  "renovation_budget_tier": "tier_none" | "tier_light" | "tier_medium" | "tier_heavy" | "tier_full" | "unknown",
  "flagpole_alley_length_m": float or null,
  "parking_car_count_realistic": int or null,
  "has_setback_or_private_road_note": bool or null,
  "usable_flat_land_ratio": float or null,
  "is_terraced_or_shared_wall_visual": bool or null,
  "elevation_access_type": "flat" | "slope" | "stairs_only" | "below_road" | "unknown",
  "adjacent_nuisance_visible": [],
  "common_area_management_grade": float or null,
  "has_3point_unit_bath": bool or null,
  "has_windowless_bedroom": bool or null,
  "has_legacy_plumbing_fixture": bool or null,
  "view_blockage_severity": "none" | "partial" | "wall_adjacent" | "unknown",
  "has_clutter_or_mold_or_tilt": bool or null,
  "visual_text_contradiction_flags": []
}"""


def analyze_property_images_hybrid(
    cleaned_images: list[dict],
    *,
    land_area_m2: float | None = None,
) -> dict:
    """OpenCV の精密幾何・測光解析（実土地面積スケール補正）と Gemini Vision の意味査定を融合する (Issue #2813)。"""
    base_res = _default_image_analysis_result()
    if not cleaned_images:
        return base_res

    categorized_pil = _download_categorized_images(cleaned_images, max_images=6)
    if not categorized_pil:
        return base_res

    cv_res = analyze_pil_images_with_opencv(categorized_pil, land_area_m2=land_area_m2)
    api_key = os.getenv('GEMINI_API_KEY')
    if not api_key:
        return _fuse_opencv_and_gemini_results(base_res, cv_res, None)

    gemini_res = None
    prompt = STRICT_VISION_ANALYSIS_PROMPT
    try:
        from package.utils.gemini_rate_limiter import (
            DEFAULT_GEMINI_PRIMARY_MODEL,
            generate_content_with_fallback,
        )
        pil_only = [img for _, img in categorized_pil]
        model_name = os.getenv('GEMINI_VISION_MODEL', DEFAULT_GEMINI_PRIMARY_MODEL)
        with genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=30000)) as client:
            resp, _used_model = generate_content_with_fallback(
                client,
                [prompt, *pil_only],
                primary_model=model_name,
                limiter=get_gemini_flash_limiter(),
            )
            gemini_res = _parse_gemini_analysis_response(resp.text or "", base_res)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Gemini Flash skipped/failed in hybrid vision; using OpenCV result: %s", exc)

    return _fuse_opencv_and_gemini_results(base_res, cv_res, gemini_res)
