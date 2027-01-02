"""
Stage 2 画像解析反映後の実土地面積解決および bulk_predict_second_stage 共通推論ヘルパー (Issue #2838)。
"""

from __future__ import annotations

import logging
import math
from decimal import Decimal
from typing import Any

from package.ml.features.image_features import (
    STAGE2_IMAGE_EVAL_DB_COLUMNS,
    has_observed_stage2_image_analysis,
)
from package.ml.features.parsers import safe_float
from package.utils.converter import parse_menseki

logger = logging.getLogger(__name__)

_LAND_AREA_ATTRS: tuple[str, ...] = (
    "tochiMenseki",
    "tochi_menseki",
    "land_area_m2",
    "land_area",
    "landArea",
    "tochiMensekiStr",
)
_LAND_AREA_FALLBACK_ATTRS: tuple[str, ...] = (
    "area",
    "menseki",
    "mensekiStr",
)


def _positive_finite(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    parsed = safe_float(val, None)
    if parsed is None and isinstance(val, str) and val.strip():
        parsed_area = parse_menseki(val)
        if parsed_area is not None:
            parsed = float(parsed_area)
    if parsed is None or not math.isfinite(parsed) or parsed <= 0.0:
        return None
    return float(parsed)


def resolve_land_area_m2_for_evaluation(eval_obj: Any, prop_obj: Any = None) -> float | None:
    """PropertyEvaluation または紐づく物件本体モデルから正の実土地面積 (㎡) を解決する。"""
    direct = _positive_finite(getattr(eval_obj, "land_area_m2", None))
    if direct is not None:
        return direct
    if prop_obj is None:
        return None

    for attr in _LAND_AREA_ATTRS:
        val = _positive_finite(getattr(prop_obj, attr, None))
        if val is not None:
            return val

    ptype = str(getattr(eval_obj, "property_type", "") or "").lower()
    if "tochi" in ptype or "land" in ptype:
        for attr in _LAND_AREA_FALLBACK_ATTRS:
            val = _positive_finite(getattr(prop_obj, attr, None))
            if val is not None:
                return val
    return None


def build_image_analysis_dict_from_eval(eval_obj: Any) -> dict[str, Any]:
    """PropertyEvaluation から Stage 2 特徴量エンコード用の画像解析辞書を構築する。"""
    if not has_observed_stage2_image_analysis(
        getattr(eval_obj, "analysis_status", None),
        getattr(eval_obj, "visual_extended_attributes", None),
    ):
        return {}
    analysis: dict[str, Any] = {}
    for col in STAGE2_IMAGE_EVAL_DB_COLUMNS:
        val = getattr(eval_obj, col, None)
        if val is not None:
            analysis[col] = val
    for score_col in ("interior_score", "layout_score"):
        val = getattr(eval_obj, score_col, None)
        if val is not None:
            analysis[score_col] = val
    return analysis


def _to_optional_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _compute_p10_discount_pct(pred2_man: float, eval_obj: Any) -> float | None:
    price_man = _to_optional_float(getattr(eval_obj, "price_man", None))
    if price_man is None or price_man <= 0.0 or pred2_man <= 0.0:
        return None
    unc = _to_optional_float(getattr(eval_obj, "prediction_uncertainty_ratio", None)) or 0.0
    unc = min(0.95, max(0.0, unc))
    p10_est = pred2_man * (1.0 - unc)
    if p10_est <= 0.0:
        return None
    return round(((p10_est - price_man) / p10_est) * 100.0, 2)


def _prepare_stage2_inputs(
    valid_pairs: list[tuple[Any, Any]],
) -> tuple[list[Any], list[float], list[float]]:
    props: list[Any] = []
    interior_scores: list[float] = []
    layout_scores: list[float] = []
    for ev, prop in valid_pairs:
        try:
            prop._image_analysis = build_image_analysis_dict_from_eval(ev)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Could not attach _image_analysis to prop: %s", exc)
        props.append(prop)
        int_val = _to_optional_float(getattr(ev, "interior_score", None))
        lay_val = _to_optional_float(getattr(ev, "layout_score", None))
        interior_scores.append(int_val if int_val is not None else float("nan"))
        layout_scores.append(lay_val if lay_val is not None else float("nan"))
    return props, interior_scores, layout_scores


def _unpack_stage2_predictions(raw_output: Any) -> tuple[list[Any], list[Any] | None]:
    if (
        isinstance(raw_output, tuple)
        and len(raw_output) == 2
        and isinstance(raw_output[0], (list, tuple))
        and isinstance(raw_output[1], (list, tuple))
    ):
        return list(raw_output[0]), list(raw_output[1])
    if raw_output is None:
        return [], None
    return list(raw_output), None


def _compute_p10_discount_from_p10(p10_val: float, eval_obj: Any) -> float | None:
    price_man = _to_optional_float(getattr(eval_obj, "price_man", None))
    if price_man is None or price_man <= 0.0 or p10_val <= 0.0:
        return None
    return round(((p10_val - price_man) / p10_val) * 100.0, 2)


def _apply_stage2_p10_fields(
    ev: Any,
    pred2: float,
    p10_raw: Any,
    update_fields: list[str],
) -> None:
    p10_val = _to_optional_float(p10_raw)
    if p10_val is not None and p10_val > 0.0:
        bounded_p10 = min(p10_val, pred2)
        unc_ratio = round(min(0.95, max(0.0, (pred2 - bounded_p10) / pred2)), 4)
        ev.prediction_uncertainty_ratio = unc_ratio
        update_fields.append("prediction_uncertainty_ratio")
        new_disc = _compute_p10_discount_from_p10(bounded_p10, ev)
    else:
        new_disc = _compute_p10_discount_pct(pred2, ev)
    if new_disc is not None:
        ev.p10_discount_pct = new_disc
        update_fields.append("p10_discount_pct")


def _apply_stage2_predictions(
    valid_pairs: list[tuple[Any, Any]],
    preds: Any,
    p10s: list[Any] | None = None,
    *,
    save: bool,
) -> int:
    updated = 0
    for idx, ((ev, _prop), pred_raw) in enumerate(zip(valid_pairs, preds)):
        pred2 = _to_optional_float(pred_raw)
        if pred2 is None or pred2 <= 0.0:
            continue
        ev.second_stage_predicted_price = Decimal(round(pred2))
        update_fields = ["second_stage_predicted_price"]
        p10_raw = p10s[idx] if (p10s is not None and idx < len(p10s)) else None
        _apply_stage2_p10_fields(ev, pred2, p10_raw, update_fields)
        if save and hasattr(ev, "save"):
            ev.save(update_fields=update_fields)
        updated += 1
    return updated


def run_second_stage_prediction_for_evaluations(
    eval_prop_pairs: list[tuple[Any, Any]],
    *,
    predictor_fn: Any = None,
    save: bool = True,
) -> int:
    """
    画像解析完了済みの (PropertyEvaluation, prop_obj) ペアに対して bulk_predict_second_stage_with_p10 を実行し、
    second_stage_predicted_price / prediction_uncertainty_ratio / p10_discount_pct を更新する。
    Stage 2 モデル未学習・例外発生時は安全にフォールバックして 0 を返す。
    """
    valid_pairs = [(ev, prop) for ev, prop in eval_prop_pairs if ev is not None and prop is not None]
    if not valid_pairs:
        return 0

    props, interior_scores, layout_scores = _prepare_stage2_inputs(valid_pairs)
    if predictor_fn is None:
        from package.ml.predict import bulk_predict_second_stage_with_p10

        predictor_fn = bulk_predict_second_stage_with_p10

    try:
        raw_out = predictor_fn(
            props,
            interior_scores=interior_scores,
            layout_scores=layout_scores,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("Stage 2 bulk prediction skipped due to error (safe fallback): %s", exc)
        return 0

    preds, p10s = _unpack_stage2_predictions(raw_out)
    if not preds:
        logger.warning("Stage 2 bulk prediction returned empty results (model may not be trained yet).")
        return 0

    return _apply_stage2_predictions(valid_pairs, preds, p10s=p10s, save=save)
