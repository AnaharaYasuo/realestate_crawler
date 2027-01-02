"""
Stage 2 専用・画像解析由来リスク＆維持管理特徴量エンコーダ (Issue #2801 / Round 4-B Phase 2)。

- image_handler.py の Gemini 画像解析結果 (PropertyEvaluation に保存される 14 項目) を
  Stage 2 ML モデル用の数値特徴量へ変換する。
- Stage 1 (first) への選択バイアス混入を防ぐため、FEATURE_SETS[ptype]["second"] 専用とする。
- 未取得項目には架空のダミー値を補完せず float("nan") を返す（明示的に none/False の場合のみ 0.0）。
"""

from __future__ import annotations

import math
from typing import Any

from package.ml.features.parsers import safe_float

STAGE2_IMAGE_EVAL_DB_COLUMNS: tuple[str, ...] = (
    "maintenance_score",
    "frontage_length_est",
    "road_width_est",
    "passage_width",
    "retaining_wall_risk",
    "ground_elevation_diff_m",
    "demolition_difficulty",
    "utility_pole_risk",
    "foundation_crack_risk",
    "water_leak_risk",
    "stair_steepness",
    "indoor_washing_machine_space",
    "exposed_pipes_risk",
    "renovation_budget_tier",
    "visual_extended_attributes",
)

STAGE2_IMAGE_MANSION_FEATURES: tuple[str, ...] = (
    "maintenance_score",
    "img_water_leak_risk",
    "img_outdoor_washing_machine",
    "img_exposed_pipes_risk",
    "img_renovation_budget_level",
    "img_common_area_grade",
    "img_has_3point_unit_bath",
    "img_has_windowless_bedroom",
    "img_has_legacy_plumbing",
    "img_view_blockage_level",
    "img_has_clutter_or_mold",
    "img_contradiction_count",
)

STAGE2_IMAGE_LAND_FEATURES: tuple[str, ...] = (
    "img_frontage_length_est",
    "img_road_width_est",
    "img_passage_width",
    "img_retaining_wall_risk_level",
    "img_ground_elevation_diff_m",
    "img_demolition_difficulty_level",
    "img_utility_pole_risk_level",
    "img_flagpole_alley_length_m",
    "img_parking_car_count",
    "img_usable_flat_land_ratio",
    "img_is_stairs_only_access",
    "img_is_below_road",
    "img_adjacent_nuisance_count",
    "img_contradiction_count",
)

STAGE2_IMAGE_FULL_FEATURES: tuple[str, ...] = (
    "maintenance_score",
    "img_frontage_length_est",
    "img_road_width_est",
    "img_passage_width",
    "img_retaining_wall_risk_level",
    "img_ground_elevation_diff_m",
    "img_demolition_difficulty_level",
    "img_utility_pole_risk_level",
    "img_foundation_crack_risk",
    "img_water_leak_risk",
    "img_stair_steepness_level",
    "img_outdoor_washing_machine",
    "img_exposed_pipes_risk",
    "img_renovation_budget_level",
    "img_flagpole_alley_length_m",
    "img_parking_car_count",
    "img_usable_flat_land_ratio",
    "img_is_terraced_visual",
    "img_is_stairs_only_access",
    "img_is_below_road",
    "img_adjacent_nuisance_count",
    "img_common_area_grade",
    "img_has_3point_unit_bath",
    "img_has_windowless_bedroom",
    "img_has_legacy_plumbing",
    "img_view_blockage_level",
    "img_has_clutter_or_mold",
    "img_contradiction_count",
)

_RETAINING_WALL_MAP: dict[str, float] = {
    "none": 0.0,
    "rc_legal": 1.0,
    "stone_masonry": 2.0,
    "two_tier_illegal": 3.0,
}

_DEMOLITION_DIFFICULTY_MAP: dict[str, float] = {
    "low": 1.0,
    "medium": 2.0,
    "high": 3.0,
}

_UTILITY_POLE_MAP: dict[str, float] = {
    "none": 0.0,
    "pole": 1.0,
    "guy_wire": 2.0,
}

_STAIR_STEEPNESS_MAP: dict[str, float] = {
    "normal": 1.0,
    "steep": 2.0,
}

_RENOVATION_TIER_MAP: dict[str, float] = {
    "tier_none": 0.0,
    "tier_light": 1.0,
    "tier_medium": 2.0,
    "tier_heavy": 3.0,
    "tier_full": 4.0,
}

_VIEW_BLOCKAGE_MAP: dict[str, float] = {
    "none": 0.0,
    "partial": 1.0,
    "wall_adjacent": 2.0,
}


def _read_value(source: Any, key: str) -> Any:
    if source is None:
        return None
    if isinstance(source, dict):
        return source.get(key)
    return getattr(source, key, None)


def _resolve_raw(property_obj: Any, image_analysis: dict[str, Any] | None, key: str) -> Any:
    if image_analysis is not None and key in image_analysis and image_analysis[key] is not None:
        return image_analysis[key]
    attached = getattr(property_obj, "_image_analysis", None) if not isinstance(property_obj, dict) else None
    if isinstance(attached, dict) and key in attached and attached[key] is not None:
        return attached[key]
    return _read_value(property_obj, key)


_NAN = float("nan")


def _to_pos_float(val: Any) -> float:
    parsed = safe_float(val, None)
    if parsed is None or parsed <= 0.0:
        return _NAN
    return float(parsed)


def _to_nonneg_float(val: Any) -> float:
    if val is None or isinstance(val, bool):
        return _NAN
    parsed = safe_float(val, None)
    if parsed is None or not math.isfinite(parsed) or parsed < 0.0:
        return _NAN
    return float(parsed)


def _to_signed_float(val: Any) -> float:
    if val is None or isinstance(val, bool):
        return _NAN
    try:
        f = float(val)
    except (TypeError, ValueError):
        return _NAN
    return f if math.isfinite(f) else _NAN


def _to_bool_flag(val: Any) -> float:
    if val is None:
        return _NAN
    if isinstance(val, bool):
        return 1.0 if val else 0.0
    if isinstance(val, (int, float)):
        return 1.0 if float(val) >= 0.5 else 0.0
    if isinstance(val, str):
        norm = val.strip().lower()
        if not norm:
            return _NAN
        if norm in ("true", "1", "yes"):
            return 1.0
        if norm in ("false", "0", "no"):
            return 0.0
    return _NAN


def _to_enum_score(val: Any, mapping: dict[str, float]) -> float:
    if val is None:
        return _NAN
    norm = str(val).strip().lower()
    if not norm or norm == "unknown":
        return _NAN
    return mapping.get(norm, _NAN)


def _to_washing_machine_outdoor(val: Any) -> float:
    if val is None:
        return _NAN
    norm = str(val).strip().lower()
    if not norm or norm == "unknown":
        return _NAN
    if norm == "outdoor":
        return 1.0
    if norm == "indoor":
        return 0.0
    return _NAN


def _extract_extended_stage2_features(ext: dict[str, Any]) -> dict[str, float]:
    elev_raw = ext.get("elevation_access_type")
    elev_type = str(elev_raw).strip().lower() if elev_raw is not None else ""
    elev_known = bool(elev_type and elev_type != "unknown")
    is_stairs_only = _NAN
    is_below_road = _NAN
    if elev_known:
        is_stairs_only = 1.0 if elev_type == "stairs_only" else 0.0
        is_below_road = 1.0 if elev_type == "below_road" else 0.0
    nuisances = ext.get("adjacent_nuisance_visible")
    contradictions = ext.get("visual_text_contradiction_flags")
    return {
        "img_flagpole_alley_length_m": _to_nonneg_float(ext.get("flagpole_alley_length_m")),
        "img_parking_car_count": _to_nonneg_float(ext.get("parking_car_count_realistic")),
        "img_usable_flat_land_ratio": _to_nonneg_float(ext.get("usable_flat_land_ratio")),
        "img_is_terraced_visual": _to_bool_flag(ext.get("is_terraced_or_shared_wall_visual")),
        "img_is_stairs_only_access": is_stairs_only,
        "img_is_below_road": is_below_road,
        "img_adjacent_nuisance_count": float(len(nuisances)) if isinstance(nuisances, list) else _NAN,
        "img_common_area_grade": _to_pos_float(ext.get("common_area_management_grade")),
        "img_has_3point_unit_bath": _to_bool_flag(ext.get("has_3point_unit_bath")),
        "img_has_windowless_bedroom": _to_bool_flag(ext.get("has_windowless_bedroom")),
        "img_has_legacy_plumbing": _to_bool_flag(ext.get("has_legacy_plumbing_fixture")),
        "img_view_blockage_level": _to_enum_score(ext.get("view_blockage_severity"), _VIEW_BLOCKAGE_MAP),
        "img_has_clutter_or_mold": _to_bool_flag(ext.get("has_clutter_or_mold_or_tilt")),
        "img_contradiction_count": float(len(contradictions)) if isinstance(contradictions, list) else _NAN,
    }


def has_observed_stage2_image_analysis(
    analysis_status: Any,
    visual_ext: Any = None,
) -> bool:
    """Stage 2 画像解析が実際に完了しているか判定する（pending / no_images での DB デフォルト汚染を防止）。"""
    ext = visual_ext if isinstance(visual_ext, dict) else {}
    if str(ext.get("image_fetch_status") or "").strip().lower() == "no_images":
        return False
    if analysis_status is None:
        return True
    return str(analysis_status).strip().lower() == "completed"


def extract_stage2_image_features(
    property_obj: Any = None,
    image_analysis: dict[str, Any] | None = None,
) -> dict[str, float]:
    """image_handler.py / PropertyEvaluation の画像解析項目（基本14＋拡張14）を Stage 2 特徴量辞書へ変換する。"""
    wash_val = _resolve_raw(property_obj, image_analysis, "indoor_washing_machine_space")
    raw_ext = _resolve_raw(property_obj, image_analysis, "visual_extended_attributes")
    ext_dict = raw_ext if isinstance(raw_ext, dict) else {}
    feats = {
        "maintenance_score": _to_pos_float(_resolve_raw(property_obj, image_analysis, "maintenance_score")),
        "img_frontage_length_est": _to_pos_float(_resolve_raw(property_obj, image_analysis, "frontage_length_est")),
        "img_road_width_est": _to_pos_float(_resolve_raw(property_obj, image_analysis, "road_width_est")),
        "img_passage_width": _to_pos_float(_resolve_raw(property_obj, image_analysis, "passage_width")),
        "img_retaining_wall_risk_level": _to_enum_score(
            _resolve_raw(property_obj, image_analysis, "retaining_wall_risk"),
            _RETAINING_WALL_MAP,
        ),
        "img_ground_elevation_diff_m": _to_signed_float(
            _resolve_raw(property_obj, image_analysis, "ground_elevation_diff_m")
        ),
        "img_demolition_difficulty_level": _to_enum_score(
            _resolve_raw(property_obj, image_analysis, "demolition_difficulty"),
            _DEMOLITION_DIFFICULTY_MAP,
        ),
        "img_utility_pole_risk_level": _to_enum_score(
            _resolve_raw(property_obj, image_analysis, "utility_pole_risk"),
            _UTILITY_POLE_MAP,
        ),
        "img_foundation_crack_risk": _to_bool_flag(
            _resolve_raw(property_obj, image_analysis, "foundation_crack_risk")
        ),
        "img_water_leak_risk": _to_bool_flag(_resolve_raw(property_obj, image_analysis, "water_leak_risk")),
        "img_stair_steepness_level": _to_enum_score(
            _resolve_raw(property_obj, image_analysis, "stair_steepness"),
            _STAIR_STEEPNESS_MAP,
        ),
        "img_outdoor_washing_machine": _to_washing_machine_outdoor(wash_val),
        "img_exposed_pipes_risk": _to_bool_flag(_resolve_raw(property_obj, image_analysis, "exposed_pipes_risk")),
        "img_renovation_budget_level": _to_enum_score(
            _resolve_raw(property_obj, image_analysis, "renovation_budget_tier"),
            _RENOVATION_TIER_MAP,
        ),
    }
    feats.update(_extract_extended_stage2_features(ext_dict))
    return feats
