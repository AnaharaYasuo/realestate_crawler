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

    access_err = _check_access_and_station_risk(
        row,
        max_walk_minutes=max_walk_minutes,
        min_station_volume=min_station_volume,
    )
    if access_err:
        return access_err

    return _check_age_and_yield_risk(row)
