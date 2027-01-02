"""
不動産評価データの外れ値・異常値自動検出モジュール (Issue #2504)

パーサーの桁ズレ（円/万円混同・面積誤パース等）により予測価格・DCF・積算比率が
物理的妥当範囲を超過したレコードを統一ルールで検出し、Viewer API で自動隔離する。
"""

from __future__ import annotations

import math
from typing import Any

MIN_VALID_PRICE_MAN = 50.0
MAX_VALID_PRICE_MAN = 500_000.0  # 50億円
MAX_VALID_LAND_AREA_M2 = 100_000.0  # 10ha
MAX_VALID_BUILDING_AREA_M2 = 50_000.0  # 5ha
MAX_PREDICTION_RATIO = 3.0
MIN_PREDICTION_RATIO = 0.33
MAX_DCF_RATIO = 4.0
MAX_SEKISAN_RATIO_PCT = 500.0
MIN_INVEST_YIELD_PCT = 1.0
MAX_INVEST_YIELD_PCT = 35.0


def _to_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool) or val == "":
        return None
    try:
        parsed = float(val)
        return None if (math.isnan(parsed) or math.isinf(parsed)) else parsed
    except (TypeError, ValueError):
        return None


def _get(obj: Any, attr: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(attr, default)
    return getattr(obj, attr, default)


def normalize_price_man(raw_price: Any) -> float | None:
    """円または万円単位の価格値を万円(float)へ正規化する。"""
    val = _to_float(raw_price)
    if val is None or val <= 0.0:
        return None
    return val / 10_000.0 if val >= 100_000.0 else val


def _is_investment_ptype(ptype: str) -> bool:
    low = (ptype or "").lower().replace("_", "")
    return any(k in low for k in ("invest", "apartment", "building"))


def _first_positive_float(sources: tuple[Any, ...], attrs: tuple[str, ...]) -> float | None:
    for src in sources:
        for attr in attrs:
            val = _to_float(_get(src, attr, None))
            if val is not None and val > 0.0:
                return val
    return None


def _check_area_outlier(prop: Any, eval_rec: Any) -> str | None:
    land_area = _first_positive_float(
        (eval_rec, prop),
        ("land_area_m2", "tochiMenseki", "tochi_menseki"),
    )
    if land_area is not None and land_area > MAX_VALID_LAND_AREA_M2:
        return "area_outlier"
    bldg_area = _first_positive_float(
        (eval_rec, prop),
        ("building_area_m2", "tatemonoMenseki", "menseki"),
    )
    if bldg_area is not None and bldg_area > MAX_VALID_BUILDING_AREA_M2:
        return "area_outlier"
    return None


def _check_valuation_outliers(price_man: float, eval_rec: Any) -> str | None:
    pred_man = _to_float(
        _get(eval_rec, "second_stage_predicted_price", None)
        or _get(eval_rec, "first_stage_predicted_price", None)
    )
    if pred_man is not None and pred_man > 0.0:
        if pred_man >= MAX_VALID_PRICE_MAN:
            return "prediction_divergence_outlier"
        pred_ratio = pred_man / price_man
        if pred_ratio > MAX_PREDICTION_RATIO or pred_ratio < MIN_PREDICTION_RATIO:
            return "prediction_divergence_outlier"

    dcf_man = _to_float(_get(eval_rec, "dcf_theoretical_price", None))
    if dcf_man is not None and dcf_man > 0.0 and (dcf_man / price_man) > MAX_DCF_RATIO:
        return "dcf_divergence_outlier"

    sekisan_ratio = _to_float(_get(eval_rec, "sekisan_ratio", None))
    if sekisan_ratio is not None and sekisan_ratio > MAX_SEKISAN_RATIO_PCT:
        return "sekisan_ratio_outlier"
    return None


def _check_yield_outlier(prop: Any, eval_rec: Any) -> str | None:
    ptype = str(_get(eval_rec, "property_type", "") or _get(prop, "propertyType", "") or "")
    gross_yield = _to_float(_get(prop, "grossYield", None))
    if (
        _is_investment_ptype(ptype)
        and gross_yield is not None
        and gross_yield > 0.0
        and (gross_yield < MIN_INVEST_YIELD_PCT or gross_yield > MAX_INVEST_YIELD_PCT)
    ):
        return "gross_yield_outlier"
    return None


def evaluate_property_anomaly(prop: Any, eval_rec: Any) -> tuple[bool, str | None]:
    """
    物件および評価レコードが異常値（隔離対象）かを判定し、(is_anomaly, anomaly_reason) を返す。
    """
    heal_status = str(_get(eval_rec, "heal_status", "healthy") or "healthy").strip().lower()
    if heal_status and heal_status != "healthy":
        return True, f"heal_status:{heal_status}"
    if bool(_get(eval_rec, "needs_parser_fix", False)):
        return True, "needs_parser_fix"

    price_man = normalize_price_man(_get(prop, "price", None))
    if price_man is None or price_man <= MIN_VALID_PRICE_MAN or price_man >= MAX_VALID_PRICE_MAN:
        return True, "price_outlier"

    reason = (
        _check_area_outlier(prop, eval_rec)
        or _check_valuation_outliers(price_man, eval_rec)
        or _check_yield_outlier(prop, eval_rec)
    )
    return (True, reason) if reason else (False, None)
