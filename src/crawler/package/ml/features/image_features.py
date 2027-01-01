"""
Stage 2 専用・画像解析由来リスク＆維持管理特徴量エンコーダ (Issue #2801 / Round 4-B Phase 2)。

- image_handler.py の Gemini 画像解析結果 (PropertyEvaluation に保存される 14 項目) を
  Stage 2 ML モデル用の数値特徴量へ変換する。
- Stage 1 (first) への選択バイアス混入を防ぐため、FEATURE_SETS[ptype]["second"] 専用とする。
- 未取得項目には架空のダミー値を補完せず 0.0 を返す。
"""

from __future__ import annotations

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
)

STAGE2_IMAGE_MANSION_FEATURES: tuple[str, ...] = (
    "maintenance_score",
    "img_water_leak_risk",
    "img_outdoor_washing_machine",
    "img_exposed_pipes_risk",
    "img_renovation_budget_level",
)

STAGE2_IMAGE_LAND_FEATURES: tuple[str, ...] = (
    "img_frontage_length_est",
    "img_road_width_est",
    "img_passage_width",
    "img_retaining_wall_risk_level",
    "img_ground_elevation_diff_m",
    "img_demolition_difficulty_level",
    "img_utility_pole_risk_level",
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


def _to_pos_float(val: Any) -> float:
    parsed = safe_float(val, None)
    if parsed is None or parsed <= 0.0:
        return 0.0
    return float(parsed)


def _to_bool_flag(val: Any) -> float:
    if isinstance(val, bool):
        return 1.0 if val else 0.0
    if isinstance(val, (int, float)):
        return 1.0 if float(val) >= 0.5 else 0.0
    if isinstance(val, str):
        return 1.0 if val.strip().lower() in ("true", "1", "yes") else 0.0
    return 0.0


def _to_enum_score(val: Any, mapping: dict[str, float]) -> float:
    if not val:
        return 0.0
    return mapping.get(str(val).strip().lower(), 0.0)


def extract_stage2_image_features(
    property_obj: Any = None,
    image_analysis: dict[str, Any] | None = None,
) -> dict[str, float]:
    """image_handler.py / PropertyEvaluation の 14 画像解析項目を Stage 2 特徴量辞書へ変換する。"""
    wash_raw = str(_resolve_raw(property_obj, image_analysis, "indoor_washing_machine_space") or "").strip().lower()
    return {
        "maintenance_score": _to_pos_float(_resolve_raw(property_obj, image_analysis, "maintenance_score")),
        "img_frontage_length_est": _to_pos_float(_resolve_raw(property_obj, image_analysis, "frontage_length_est")),
        "img_road_width_est": _to_pos_float(_resolve_raw(property_obj, image_analysis, "road_width_est")),
        "img_passage_width": _to_pos_float(_resolve_raw(property_obj, image_analysis, "passage_width")),
        "img_retaining_wall_risk_level": _to_enum_score(
            _resolve_raw(property_obj, image_analysis, "retaining_wall_risk"),
            _RETAINING_WALL_MAP,
        ),
        "img_ground_elevation_diff_m": _to_pos_float(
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
        "img_outdoor_washing_machine": 1.0 if wash_raw == "outdoor" else 0.0,
        "img_exposed_pipes_risk": _to_bool_flag(_resolve_raw(property_obj, image_analysis, "exposed_pipes_risk")),
        "img_renovation_budget_level": _to_enum_score(
            _resolve_raw(property_obj, image_analysis, "renovation_budget_tier"),
            _RENOVATION_TIER_MAP,
        ),
    }
