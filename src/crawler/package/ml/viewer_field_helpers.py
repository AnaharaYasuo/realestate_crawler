"""
EstateScope ビューワー共通フィールド抽出・正規化ヘルパー (Issue #2504, #2775)

PropertyEvaluation (SSOT) および ViewerActiveProperty (7日ホットテーブル) の両方で
同一の正規化・外れ値・値下げ・ピックアップトラック抽出ルールを DRY 共有する純粋ヘルパー群。
"""

from __future__ import annotations

import datetime
import re
from typing import Any

from package.ml.anomaly_detector import evaluate_property_anomaly, normalize_price_man
from package.ml.features.parsers import _fallback_address
from package.ml.investment_evaluator import detect_structure_type, parse_chikunen
from package.models.evaluation import (
    PropertyEvaluation,
    PropertyPriceHistory,
)

TYPE_INVEST_APARTMENT = "invest_apartment"
TYPE_INVEST_KODATE = "invest_kodate"
TYPE_MANSION = "mansion"
TYPE_KODATE = "kodate"
TYPE_TOCHI = "tochi"

_RAW_TYPE_TO_CANONICAL: dict[str, str] = {
    "apartment": TYPE_INVEST_APARTMENT,
    "investmentapartment": TYPE_INVEST_APARTMENT,
    "invest_apartment": TYPE_INVEST_APARTMENT,
    "investment": TYPE_INVEST_APARTMENT,
    "investmentbuilding": TYPE_INVEST_APARTMENT,
    "invest_building": TYPE_INVEST_APARTMENT,
    "invest_kodate": TYPE_INVEST_KODATE,
    "investment_kodate": TYPE_INVEST_KODATE,
    "investmentkodate": TYPE_INVEST_KODATE,
    "mansion": TYPE_MANSION,
    "kodate": TYPE_KODATE,
    "tochi": TYPE_TOCHI,
}

_STRUCTURE_MAP: dict[str, str] = {
    "SRC": "SRC",
    "RC": "RC",
    "S": "S",
    "STEEL": "S",
    "W": "W",
    "WOOD": "W",
}

_MAJOR_RETAINING_WALL_RISKS = frozenset({"high", "warning", "severe", "critical"})
_UNIT_RE = re.compile(r"(\d{1,5})[ \t\u3000]{0,3}[戸室]")


def _to_float(value: Any) -> float | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _to_int(value: Any) -> int | None:
    val = _to_float(value)
    return round(val) if val is not None else None


def _to_str(value: Any, max_len: int = 255) -> str:
    if value is None:
        return ""
    return str(value).strip()[:max_len]


def normalize_viewer_property_type(raw_ptype: str | None, prop: Any = None) -> str:
    """各種別表記を EstateScope 標準5種別へ正規化する。"""
    key = (raw_ptype or "").strip().lower()
    if key in _RAW_TYPE_TO_CANONICAL:
        return _RAW_TYPE_TO_CANONICAL[key]
    prop_type_attr = str(getattr(prop, "propertyType", "") or "").strip().lower()
    if "kodate" in prop_type_attr or "戸建" in prop_type_attr:
        return TYPE_INVEST_KODATE if "invest" in key else TYPE_KODATE
    if "apartment" in prop_type_attr or "アパート" in prop_type_attr or "マンション一棟" in prop_type_attr:
        return TYPE_INVEST_APARTMENT
    return key or TYPE_INVEST_APARTMENT


def _normalize_structure(kouzou_str: Any) -> str:
    raw = str(kouzou_str or "").strip()
    if not raw:
        return ""
    detected = str(detect_structure_type(raw) or "").strip().upper()
    if detected in _STRUCTURE_MAP:
        return _STRUCTURE_MAP[detected]
    if "SRC" in detected:
        return "SRC"
    if "RC" in detected:
        return "RC"
    if "鉄骨" in raw or detected.startswith("S"):
        return "S"
    if "木" in raw or detected.startswith("W"):
        return "W"
    return "other"


def _extract_units(prop: Any) -> int | None:
    for attr in ("soukosu", "total_units", "units", "koSu"):
        val = _to_int(getattr(prop, attr, None))
        if val is not None and val > 0:
            return val
    for attr in ("soukosuStr", "madori"):
        text = str(getattr(prop, attr, "") or "")
        match = _UNIT_RE.search(text)
        if match:
            parsed = int(match.group(1))
            if parsed > 0:
                return parsed
    return None


def _extract_age_years(prop: Any, *, property_type: str = "") -> int | None:
    """築年数を抽出する。土地(tochi)や築年数欠損時は築20年へ誤補完せず None を返す (Issue #2788)。"""
    if str(property_type or "").lower() == "tochi":
        return None
    raw_date = getattr(prop, "chikunengetsu", None)
    raw_str = getattr(prop, "chikunengetsuStr", None)
    if not raw_date and not raw_str:
        return None
    parsed = parse_chikunen(raw_date or raw_str, default=None)
    if parsed is None:
        return None
    try:
        age = round(float(parsed))
        return age if 0 <= age <= 120 else None
    except (TypeError, ValueError):
        return None


def _compute_days_on_market(prop: Any) -> int | None:
    input_date = getattr(prop, "inputDate", None)
    if isinstance(input_date, datetime.datetime):
        input_date = input_date.date()
    if isinstance(input_date, datetime.date):
        delta = (datetime.date.today() - input_date).days
        return max(0, delta)
    return None


def _compute_price_drop_stats(
    eval_rec: PropertyEvaluation,
    price_history_rows: list[PropertyPriceHistory] | None,
) -> tuple[int, int | None]:
    if price_history_rows is None:
        rows = list(
            PropertyPriceHistory.objects.filter(property_url=eval_rec.property_url).order_by(
                "-recorded_at", "-id"
            )
        )
    else:
        rows = price_history_rows

    drops = [row for row in rows if row.price_diff is not None and row.price_diff < 0]
    if not drops:
        return 0, None
    latest_diff = int(drops[0].price_diff)
    latest_drop_man = round(latest_diff / 10_000.0) if abs(latest_diff) >= 10_000 else latest_diff
    return len(drops), latest_drop_man


def _compute_p10_discount_pct(price_man: int, p10_man: float | None) -> float | None:
    if price_man <= 0 or p10_man is None or p10_man <= 0.0:
        return None
    return round(((p10_man - price_man) / p10_man) * 100.0, 2)


def _apply_uncertainty_to_p10(pred: float, unc: float) -> float:
    clamped_unc = min(0.95, max(0.0, unc))
    raw = pred * (1.0 - clamped_unc)
    return float(round(raw)) if raw >= 1.0 else round(raw, 1)


def compute_effective_p10_price_man(
    first_stage_p10: Any,
    second_stage_pred: Any,
    uncertainty_ratio: Any,
    first_stage_pred: Any = None,
) -> float | None:
    """Stage 2 完了時は second_stage_predicted_price 基準の有効 P10 下限価格 (万円) を算出する。"""
    p10_s1 = _to_float(first_stage_p10)
    pred2 = _to_float(second_stage_pred)
    if pred2 is None or pred2 <= 0.0:
        return p10_s1

    unc = _to_float(uncertainty_ratio)
    if unc is not None and 0.0 <= unc <= 0.9999:
        return _apply_uncertainty_to_p10(pred2, unc)

    pred1 = _to_float(first_stage_pred)
    if pred1 is not None and pred1 > 0.0 and p10_s1 is not None and 0.0 < p10_s1 <= pred1:
        return _apply_uncertainty_to_p10(pred2, (pred1 - p10_s1) / pred1)

    if p10_s1 is not None and p10_s1 > 0.0:
        return min(p10_s1, pred2)
    return None


def resolve_effective_p10_price_man(eval_rec: Any) -> float | None:
    """PropertyEvaluation 相当オブジェクトから有効 P10 下限価格 (万円) を解決する。"""
    if eval_rec is None:
        return None
    return compute_effective_p10_price_man(
        getattr(eval_rec, "first_stage_p10_price", None),
        getattr(eval_rec, "second_stage_predicted_price", None),
        getattr(eval_rec, "prediction_uncertainty_ratio", None),
        getattr(eval_rec, "first_stage_predicted_price", None),
    )


def _compute_annual_rent_man(prop: Any, eval_rec: PropertyEvaluation) -> float | None:
    raw = _to_float(getattr(prop, "annualRent", None))
    if raw is None or raw <= 0.0:
        raw = _to_float(eval_rec.estimated_annual_rent)
    if raw is None or raw <= 0.0:
        return None
    return round(raw / 10_000.0, 2) if raw >= 100_000.0 else round(raw, 2)


def _compute_annual_cf_man(eval_rec: PropertyEvaluation) -> float | None:
    raw = _to_float(eval_rec.cash_flow)
    if raw is None:
        return None
    return round(raw / 10_000.0, 2) if abs(raw) >= 100_000.0 else round(raw, 2)


def _extract_pickup_tracks(
    eval_rec: PropertyEvaluation,
    is_notified: bool,
) -> tuple[list[str], str]:
    raw_tracks = getattr(eval_rec, "pickup_tracks", None)
    cleaned = (
        [str(t).strip() for t in raw_tracks if str(t or "").strip()]
        if isinstance(raw_tracks, (list, tuple))
        else []
    )
    primary_track = _to_str(getattr(eval_rec, "primary_pickup_track", ""), 32)
    ordered = [primary_track, *cleaned] if primary_track else cleaned
    normalized_tracks = list(dict.fromkeys(ordered))
    if not normalized_tracks and is_notified:
        normalized_tracks = ["asset_bargain"]
    resolved_primary = primary_track or (normalized_tracks[0] if normalized_tracks else "")
    return normalized_tracks, resolved_primary


def _resolve_slack_notified_at(eval_rec: PropertyEvaluation, is_notified: bool) -> Any:
    notified_at = getattr(eval_rec, "slack_notified_at", None)
    if notified_at is not None:
        return notified_at
    return getattr(eval_rec, "analyzed_at", None) if is_notified else None


def _build_index_defaults(
    eval_rec: PropertyEvaluation,
    prop: Any,
    *,
    price_history_rows: list[PropertyPriceHistory] | None = None,
    station_passenger_volume: int | None = None,
) -> dict[str, Any]:
    raw_pref = _to_str(getattr(prop, "address1", ""), 32)
    raw_city = _to_str(getattr(prop, "address2", ""), 64)
    full_addr = _to_str(getattr(prop, "address", ""), 255)
    pref, city = _fallback_address(full_addr, raw_pref, raw_city)

    price_man_f = normalize_price_man(getattr(prop, "price", None))
    price_man = round(price_man_f) if price_man_f is not None else 0

    pred_man = _to_float(
        eval_rec.second_stage_predicted_price or eval_rec.first_stage_predicted_price
    )
    p10_man = resolve_effective_p10_price_man(eval_rec)
    dcf_man = _to_float(eval_rec.dcf_theoretical_price)
    sekisan_man = _to_float(eval_rec.estimated_sekisan_price)

    is_anomaly, anomaly_reason = evaluate_property_anomaly(prop, eval_rec)
    price_drop_count, latest_price_drop_man = _compute_price_drop_stats(eval_rec, price_history_rows)

    retaining_wall = _to_str(getattr(eval_rec, "retaining_wall_risk", "none") or "none", 30)
    is_unbuildable = bool(getattr(eval_rec, "is_unbuildable", False))
    is_uca = bool(getattr(eval_rec, "is_urbanization_control_area", False))
    is_leasehold = bool(getattr(eval_rec, "is_leasehold", False))
    is_psych = bool(getattr(eval_rec, "is_psychological_defect", False))
    has_major_risk = any(
        (
            is_unbuildable,
            is_uca,
            is_leasehold,
            is_psych,
            retaining_wall.lower() in _MAJOR_RETAINING_WALL_RISKS,
        )
    )

    building_area = _to_float(getattr(prop, "tatemonoMenseki", None))
    if building_area is None:
        building_area = _to_float(getattr(prop, "senyuMenseki", None))

    current_status = _to_str(
        getattr(prop, "currentStatus", None) or getattr(prop, "genkyo", None),
        64,
    )

    is_notified = bool(getattr(eval_rec, "is_slack_notified", False))
    normalized_tracks, primary_track = _extract_pickup_tracks(eval_rec, is_notified)
    normalized_ptype = normalize_viewer_property_type(eval_rec.property_type, prop)

    return {
        "company": _to_str(eval_rec.company, 50).lower(),
        "property_type": normalized_ptype,
        "property_id": eval_rec.property_id,
        "property_name": _to_str(getattr(prop, "propertyName", ""), 255),
        "page_url": _to_str(getattr(prop, "pageUrl", None) or eval_rec.property_url, 500),
        "price_man": price_man,
        "prefecture": pref[:32],
        "city": city[:64],
        "address": full_addr,
        "station_name": _to_str(getattr(prop, "station1", ""), 64),
        "railway_line": _to_str(getattr(prop, "railway1", ""), 100),
        "walk_min": _to_int(getattr(prop, "railwayWalkMinute1", None)),
        "station_passenger_volume": station_passenger_volume,
        "structure": _normalize_structure(getattr(prop, "kouzou", "")),
        "age_years": _extract_age_years(prop, property_type=normalized_ptype),
        "units": _extract_units(prop),
        "land_area_m2": _to_float(getattr(prop, "tochiMenseki", None)),
        "building_area_m2": building_area,
        "gross_yield_pct": _to_float(getattr(prop, "grossYield", None))
        or _to_float(eval_rec.expected_gross_yield),
        "annual_rent_man": _compute_annual_rent_man(prop, eval_rec),
        "current_status": current_status,
        "predicted_price_man": pred_man,
        "p10_price_man": p10_man,
        "p10_discount_pct": _compute_p10_discount_pct(price_man, p10_man),
        "dcf_price_man": dcf_man,
        "expected_net_yield_pct": _to_float(eval_rec.expected_net_yield),
        "sekisan_price_man": sekisan_man,
        "sekisan_ratio_pct": _to_float(eval_rec.sekisan_ratio),
        "land_sekisan_ratio_pct": None,
        "annual_cf_man": _compute_annual_cf_man(eval_rec),
        "dscr": _to_float(eval_rec.dscr),
        "total_investment_score": _to_float(eval_rec.total_investment_score),
        "investment_rating": _to_str(eval_rec.investment_rating, 10),
        "days_on_market": _compute_days_on_market(prop),
        "price_drop_count": price_drop_count,
        "latest_price_drop_man": latest_price_drop_man,
        "is_published": bool(eval_rec.is_published) and eval_rec.duplicate_of_id is None,
        "delisted_at": None if eval_rec.is_published else datetime.datetime.now(datetime.UTC),
        "is_slack_notified": is_notified,
        "slack_notified_at": _resolve_slack_notified_at(eval_rec, is_notified),
        "recommendation_reason": _to_str(getattr(eval_rec, "recommendation_reason", ""), 255),
        "pickup_tracks": normalized_tracks,
        "primary_pickup_track": primary_track,
        "is_anomaly": is_anomaly,
        "anomaly_reason": anomaly_reason or "",
        "has_major_risk": has_major_risk,
        "is_unbuildable": is_unbuildable,
        "is_urbanization_control_area": is_uca,
        "is_leasehold": is_leasehold,
        "retaining_wall_risk": retaining_wall,
        "road_width_est_m": _to_float(getattr(eval_rec, "road_width_est_m", None)),
        "is_psychological_defect": is_psych,
        "is_as_is_condition": bool(getattr(eval_rec, "is_as_is_condition", False)),
        "is_sublease": bool(getattr(eval_rec, "is_sublease", False)),
        "renovation_budget_tier": _to_str(
            getattr(eval_rec, "renovation_budget_tier", "tier_medium") or "tier_medium", 30
        ),
    }
