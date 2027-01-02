"""
ピックアップ共通品質ガード（Round 1+2 教師フィードバック 810 件に基づく根本対策、Issue #2788）。

810 件のブラウザ Gemini 教師評価から特定された主要 False Positive パターンを
site_pickup_selector / send_recommendations 共通で遮断する純粋関数群：
1. 非詳細ページ URL（一覧・特集・カテゴリページ: nomu.com/pro/special/ 等）の遮断
2. 全スペック欠損行（所在地・最寄駅・土地/建物面積がすべて欠損）の遮断
3. 異常値レコード（DSCR > 5.0、一棟の土地面積 == 建物面積完全一致）の遮断
4. 立地・アクセス・旧耐震・最低実質利回りガード（過疎駅・徒歩超過・築45年超旧耐震・低利回り実需区分）
"""

from __future__ import annotations

import math
import urllib.parse
from typing import Any

MAX_REALISTIC_DSCR = 5.0
OLD_EARTHQUAKE_AGE_YEARS = 45
MIN_MANSION_PICKUP_NET_YIELD_PCT = 5.0
MIN_INVEST_PICKUP_NET_YIELD_PCT = 6.5
MIN_HIGH_CF_STATION_VOLUME = 5000
MIN_PRICE_TO_SEKISAN_RATIO = 0.25
MAX_BUILDING_ML_TO_PRICE_RATIO = 2.0
WALK_METERS_PER_MIN = 80.0
WALK_DISTANCE_MISMATCH_FACTOR = 1.4
_WOOD_STRUCTURES: frozenset[str] = frozenset({"W", "木造"})

_HIDDEN_LEASEHOLD_KEYWORDS: tuple[str, ...] = (
    "定期借地",
    "一般定期借地",
    "旧法借地",
    "新法借地",
    "借地権",
    "賃借権",
    "地上権",
    "シティタワー品川",
)
_HIDDEN_NON_REBUILDABLE_KEYWORDS: tuple[str, ...] = (
    "再建築不可",
    "建築不可",
    "建替不可",
    "無道路地",
    "未接道",
    "43条2項",
    "43条但し書き",
)

_NOMU_NON_DETAIL_PATHS: frozenset[str] = frozenset(
    {"/pro/special", "/pro/mansion", "/pro/store", "/pro/kubun", "/pro/building", "/pro/kodate"}
)

_INVEST_APARTMENT_TYPES: frozenset[str] = frozenset(
    {"invest_apartment", "investmentapartment", "investment", "investmentbuilding", "apartment"}
)
_INVEST_TYPES: frozenset[str] = _INVEST_APARTMENT_TYPES | frozenset({"invest_kodate", "investmentkodate"})
_OLD_EQ_TARGET_TYPES: frozenset[str] = frozenset({"mansion", "kodate", "invest_kodate", "investmentkodate"}) | _INVEST_APARTMENT_TYPES


def _to_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        parsed = float(val)
        return parsed if math.isfinite(parsed) else None
    except (TypeError, ValueError):
        return None


def _get(obj: Any, attr: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(attr, default)
    return getattr(obj, attr, default)


def is_non_detail_listing_url(url: str | None) -> bool:
    """一覧・特集・カテゴリページ等の非物件詳細 URL かを判定する。"""
    if not url or not isinstance(url, str):
        return False
    parsed = urllib.parse.urlparse(url.strip())
    host = parsed.netloc.lower()
    if host not in ("nomu.com", "www.nomu.com"):
        return False
    path = parsed.path.rstrip("/").lower()
    return path in _NOMU_NON_DETAIL_PATHS or path.startswith("/pro/special/")


def is_completely_missing_specs(row: Any) -> bool:
    """物件名・都道府県/市区町村・所在地・最寄駅・土地/建物面積の主要スペックがすべて欠損している行を検知する。"""
    name = str(_get(row, "property_name", "") or "").strip()
    pref = str(_get(row, "prefecture", "") or "").strip()
    city = str(_get(row, "city", "") or "").strip()
    address = str(_get(row, "address", "") or "").strip()
    station = str(_get(row, "station_name", "") or "").strip()
    land_m2 = _to_float(_get(row, "land_area_m2", None))
    bldg_m2 = _to_float(_get(row, "building_area_m2", None))
    has_area = (land_m2 is not None and land_m2 > 0) or (bldg_m2 is not None and bldg_m2 > 0)
    return not name and not pref and not city and not address and not station and not has_area


def has_anomalous_dscr_or_area(row: Any) -> str | None:
    """DSCR 異常値 (>5.0) または一棟物件の土地面積 == 建物面積完全一致を検知する。"""
    dscr = _to_float(_get(row, "dscr", None))
    if dscr is not None and dscr > MAX_REALISTIC_DSCR:
        return f"anomalous_dscr({dscr:.2f})"

    ptype = str(_get(row, "property_type", "") or "").lower()
    if ptype == "mansion":
        structure = str(_get(row, "structure", "") or "").strip().upper()
        if structure in _WOOD_STRUCTURES:
            return "anomalous_mansion_wood_structure"

    if ptype in _INVEST_APARTMENT_TYPES:
        land_m2 = _to_float(_get(row, "land_area_m2", None))
        bldg_m2 = _to_float(_get(row, "building_area_m2", None))
        if (
            land_m2 is not None
            and bldg_m2 is not None
            and land_m2 > 0
            and bldg_m2 > 0
            and abs(land_m2 - bldg_m2) < 0.01
        ):
            return f"identical_land_and_building_area({land_m2:.2f}m2)"
    return None


def _check_access_and_station_risk(row: Any, *, max_walk_minutes: int, min_station_volume: int) -> str | None:
    walk = _to_float(_get(row, "walk_min", None))
    if walk is not None and max_walk_minutes > 0 and walk > max_walk_minutes:
        return f"excessive_walk_minutes({round(walk)}min)"

    vol = _to_float(_get(row, "station_passenger_volume", None))
    if vol is not None and 0 < vol < min_station_volume:
        # 高CF・高DSCRの優良小規模アパート等は乗降5,000人以上なら許容
        net_y = _to_float(_get(row, "expected_net_yield_pct", None))
        dscr = _to_float(_get(row, "dscr", None))
        is_strong_cf = (
            vol >= MIN_HIGH_CF_STATION_VOLUME
            and net_y is not None
            and net_y >= 7.5
            and dscr is not None
            and dscr >= 1.3
        )
        if not is_strong_cf:
            return f"depopulated_station({round(vol)})"
    return None


def _check_age_and_yield_risk(row: Any) -> str | None:
    ptype = str(_get(row, "property_type", "") or "").lower()
    age = _to_float(_get(row, "age_years", None))
    if ptype in _OLD_EQ_TARGET_TYPES and age is not None and age >= OLD_EARTHQUAKE_AGE_YEARS:
        return f"old_earthquake_age({round(age)}y)"

    net_y = _to_float(_get(row, "expected_net_yield_pct", None))
    if net_y is not None:
        if ptype == "mansion" and net_y < MIN_MANSION_PICKUP_NET_YIELD_PCT:
            return f"low_mansion_net_yield({net_y:.2f}%)"
        if ptype in _INVEST_TYPES and net_y < MIN_INVEST_PICKUP_NET_YIELD_PCT:
            return f"low_invest_net_yield({net_y:.2f}%)"
    return None


def detect_walk_distance_mismatch(
    walk_min: float | None,
    straight_distance_m: float | None,
) -> str | None:
    """直線距離と記載徒歩分数の物理的不整合（バス停徒歩の誤パース等）を検知する (Issue #2791)。"""
    if walk_min is None or straight_distance_m is None:
        return None
    if walk_min <= 0 or straight_distance_m < 1600.0:
        return None
    implied_max_m = walk_min * WALK_METERS_PER_MIN * WALK_DISTANCE_MISMATCH_FACTOR
    if straight_distance_m > implied_max_m:
        return f"walk_distance_mismatch(walk={round(walk_min)}m,dist={round(straight_distance_m)}m)"
    return None


def detect_hidden_legal_risk_in_text(row: Any) -> str | None:
    """物件名・所在地・抽出理由・AI懸念文中の見落とし借地権・再建築不可キーワードを検知する (Issue #2791)。"""
    blob = " ".join(
        str(_get(row, attr, "") or "")
        for attr in ("property_name", "address", "recommendation_reason", "ai_negative_points")
    )
    if not blob.strip():
        return None
    for kw in _HIDDEN_LEASEHOLD_KEYWORDS:
        if kw in blob and f"{kw}なし" not in blob and f"{kw}ではない" not in blob:
            return f"hidden_leasehold_keyword({kw})"
    for kw in _HIDDEN_NON_REBUILDABLE_KEYWORDS:
        if kw in blob:
            return f"hidden_non_rebuildable_keyword({kw})"
    return None


def detect_extreme_below_sekisan_risk(row: Any) -> str | None:
    """売出価格が積算価格の 25% 未満という非現実的な激安ワケあり疑い物件を検知する (Issue #2791)。"""
    price = _to_float(_get(row, "price_man", None))
    sekisan = _to_float(_get(row, "sekisan_price_man", None))
    if price is not None and sekisan is not None and price > 0 and sekisan > 0:
        ratio = price / sekisan
        if ratio < MIN_PRICE_TO_SEKISAN_RATIO:
            return f"extreme_below_sekisan({ratio:.2f}x)"
    return None


MIN_PICKUP_P10_DISCOUNT_PCT = -50.0
MAX_PRICE_TO_ML_RATIO = 1.3
_EARTH_RADIUS_M = 6_371_000.0


def _haversine_distance_m(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return 2.0 * _EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(a)))


def resolve_station_straight_distance_m(row: Any) -> float | None:
    """明示距離が無ければ物件座標と最寄駅座標から Haversine 直線距離 (m) を算出する (Issue #2934)。"""
    direct = _to_float(_get(row, "station_straight_distance_m", None))
    if direct is not None and direct > 0:
        return direct
    lat = _to_float(_get(row, "latitude", None))
    lng = _to_float(_get(row, "longitude", None))
    st_lat = _to_float(_get(row, "station_lat", None))
    st_lng = _to_float(_get(row, "station_lng", None))
    if None in (lat, lng, st_lat, st_lng):
        return None
    if not (-90.0 <= lat <= 90.0 and -90.0 <= st_lat <= 90.0):
        return None
    if not (-180.0 <= lng <= 180.0 and -180.0 <= st_lng <= 180.0):
        return None
    return _haversine_distance_m(lat, lng, st_lat, st_lng)


def detect_extreme_overpriced_pickup(row: Any) -> str | None:
    """high_cf 以外のトラックで極端に割高 (P10 < -50% または 売出 > ML*1.3) な物件を遮断する (Issue #2934)。"""
    track = str(_get(row, "primary_pickup_track", "") or "").strip().lower()
    if track == "high_cf":
        return None
    p10_disc = _to_float(_get(row, "p10_discount_pct", None))
    if p10_disc is not None and p10_disc < MIN_PICKUP_P10_DISCOUNT_PCT:
        return f"extreme_overpriced_pickup(p10={p10_disc:.1f}%)"
    price = _to_float(_get(row, "price_man", None))
    pred = _to_float(_get(row, "predicted_price_man", None))
    if pred is None:
        pred = _to_float(_get(row, "ml_predicted_price_man", None))
    if price is not None and pred is not None and price > 0 and pred > 0:
        ratio = price / pred
        if ratio > MAX_PRICE_TO_ML_RATIO:
            return f"extreme_overpriced_pickup(ask/ml={ratio:.2f}x)"
    return None


def detect_extreme_ml_overestimate_risk(
    row: Any,
    *,
    max_ml_to_price_ratio: float = MAX_BUILDING_ML_TO_PRICE_RATIO,
) -> str | None:
    """建物種別 (tochi 以外) で ML 予測価格が売出価格の 2.0 倍を超える暴走予測を検知する (Issue #2927)。"""
    ptype = str(_get(row, "property_type", "") or "").strip().lower()
    if ptype == "tochi":
        return None
    price = _to_float(_get(row, "price_man", None))
    pred = _to_float(_get(row, "predicted_price_man", None))
    if pred is None:
        pred = _to_float(_get(row, "ml_predicted_price_man", None))
    if price is not None and pred is not None and price > 0 and pred > 0:
        ratio = pred / price
        if ratio > max_ml_to_price_ratio:
            return f"extreme_ml_overestimate({ratio:.2f}x)"
    return None


def detect_pickup_quality_exclusion(
    row: Any,
    *,
    max_walk_minutes: int = 14,
    min_station_volume: int = 10000,
) -> str | None:
    """
    ピックアップ品質ガードに違反する理由コードを返す。問題なければ None。
    """
    url = _get(row, "page_url", None) or _get(row, "property_url", None)
    if is_non_detail_listing_url(url):
        return "non_detail_listing_url"

    if is_completely_missing_specs(row):
        return "completely_missing_specs"

    anomaly = has_anomalous_dscr_or_area(row)
    if anomaly:
        return anomaly

    hidden_legal = detect_hidden_legal_risk_in_text(row)
    if hidden_legal:
        return hidden_legal

    below_sekisan = detect_extreme_below_sekisan_risk(row)
    if below_sekisan:
        return below_sekisan

    ml_overestimate = detect_extreme_ml_overestimate_risk(row)
    if ml_overestimate:
        return ml_overestimate

    overpriced = detect_extreme_overpriced_pickup(row)
    if overpriced:
        return overpriced

    walk_mismatch = detect_walk_distance_mismatch(
        _to_float(_get(row, "walk_min", None)),
        resolve_station_straight_distance_m(row),
    )
    if walk_mismatch:
        return walk_mismatch

    access_err = _check_access_and_station_risk(
        row,
        max_walk_minutes=max_walk_minutes,
        min_station_volume=min_station_volume,
    )
    if access_err:
        return access_err

    return _check_age_and_yield_risk(row)
