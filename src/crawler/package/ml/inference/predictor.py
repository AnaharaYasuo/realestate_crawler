"""一括ベクトル化推論 (bulk_predict) およびローカル予測エンジン (Issue #714)"""

import datetime
import logging
import os
from typing import Any

import numpy as np
import pandas as pd

from package.ml.features import FEATURE_SETS, build_features_batch
from package.ml.features.image_features import STAGE2_IMAGE_FULL_FEATURES
from package.ml.features.land_valuation_extras import refresh_anchor_log_unit_price_column
from package.ml.inference.ensemble import (
    align_features,
    apply_smearing_and_ensemble,
    compute_prediction_interval_p10,
)
from package.ml.inference.model_registry import ModelRegistry, get_default_registry
from package.utils.property_type_detector import PropertyTypeDetector

logger = logging.getLogger(__name__)


def detect_property_type(property_obj: Any) -> str:
    """オブジェクトまたは辞書から物件種別を判定（ML推論用に4基底モデルへマッピング）"""
    detected = PropertyTypeDetector.detect_from_object(property_obj)
    # ML推論モデルは mansion / kodate / apartment / tochi の4大基底
    if detected == "invest_kodate":
        return "kodate"
    return detected


_STAGE2_NAN_DEFAULT_COLS: frozenset[str] = frozenset(STAGE2_IMAGE_FULL_FEATURES) | frozenset(
    {"interior_score", "layout_score"}
)


def prepare_df_features(
    features_list: list[dict[str, Any]] | pd.DataFrame,
    feature_cols: list[str],
) -> pd.DataFrame:
    """特徴量辞書リストから DataFrame を生成し、未定義列を初期化（Stage 2 画像列は NaN 維持、float32 でメモリ半減）"""
    df = features_list.copy() if isinstance(features_list, pd.DataFrame) else pd.DataFrame(features_list)
    for col in feature_cols:
        if col not in df.columns:
            df[col] = np.nan if col in _STAGE2_NAN_DEFAULT_COLS else 0.0
    df = df[feature_cols].copy()

    # object 型列の正規化（None 等の欠損値を NaN に正規化しつつ数値化、変換不能な文字列を検出）
    for col in df.columns:
        if df[col].dtype == "object":
            converted = pd.to_numeric(df[col], errors="coerce")
            invalid_mask = df[col].notna() & converted.isna()
            if invalid_mask.any():
                invalid_val = df[col][invalid_mask].iloc[0]
                raise ValueError(
                    f"ML feature column '{col}' has invalid non-numeric value: {invalid_val!r}"
                )
            df[col] = converted

    # float64 列を float32 へキャストして推論ピークメモリを削減
    float_cols = df.select_dtypes(include=["float64"]).columns
    if len(float_cols) > 0:
        df[float_cols] = df[float_cols].astype(np.float32)

    return df


def _enrich_inference_df_with_location_encoder(
    features_list: list[dict[str, Any]],
    ptype: str,
    loc_encoder: Any,
) -> pd.DataFrame:
    """文字列所在地列が残っている段階で階層ベイズ・空間kNNエンコーダとアンカー対数単価を更新する"""
    raw_df = pd.DataFrame(features_list)
    if raw_df.empty:
        return raw_df
    applied_extended = False
    ext_fn = getattr(loc_encoder, "transform_extended", None) if loc_encoder is not None else None
    if callable(ext_fn):
        ext = ext_fn(raw_df)
        if isinstance(ext, dict):
            raw_df["chome_oof_unit_price"] = ext.get("chome_oof", 0.0)
            raw_df["station_walk_oof_unit_price"] = ext.get("station_walk_oof", 0.0)
            raw_df["building_oof_unit_price"] = ext.get("building_oof", 0.0)
            raw_df["knn_500m_oof_unit_price"] = ext.get("knn_500m_oof", 0.0)
            raw_df["knn_500m_comp_count"] = ext.get("knn_500m_count", 0.0)
            applied_extended = True
    if not applied_extended:
        transform_fn = getattr(loc_encoder, "transform", None) if loc_encoder is not None else None
        if callable(transform_fn):
            transformed = transform_fn(raw_df)
            if isinstance(transformed, tuple) and len(transformed) == 2:
                raw_df["chome_oof_unit_price"] = transformed[0]
                raw_df["station_walk_oof_unit_price"] = transformed[1]
    ptype_hint = "tochi" if ptype == "tochi" else ""
    raw_df["anchor_log_unit_price"] = refresh_anchor_log_unit_price_column(raw_df, property_type=ptype_hint)
    return raw_df


def _resolve_location_encoder(reg: ModelRegistry, ptype: str, stage_key: str, models_provider: Any) -> Any:
    """デフォルトファサード（_get_models_and_master）または明示注入されたエンコーダを解決する"""
    if not callable(models_provider) or getattr(models_provider, "__name__", "") == "_get_models_and_master":
        return reg.location_encoder(ptype, stage_key)
    if reg._location_encoders is not None:
        return reg.location_encoder(ptype, stage_key)
    return None


def group_properties_by_type(properties_list: list[Any]) -> dict[str, list[tuple[int, Any]]]:
    """物件リストを種別ごとにインデックス付きでグループ化"""
    grouped: dict[str, list[tuple[int, Any]]] = {}
    for idx, prop in enumerate(properties_list):
        ptype = detect_property_type(prop)
        grouped.setdefault(ptype, []).append((idx, prop))
    return grouped


def attach_image_scores(
    features_list: list[dict[str, Any]],
    sub_indices: list[int],
    interior_scores: list[float] | None,
    layout_scores: list[float] | None,
) -> None:
    """二次推論用の室内・間取りスコアを特徴量辞書に付与（欠損時はダミー値補完せず NaN 維持）"""
    for i, g_idx in enumerate(sub_indices):
        int_score = interior_scores[g_idx] if interior_scores and g_idx < len(interior_scores) else None
        lay_score = layout_scores[g_idx] if layout_scores and g_idx < len(layout_scores) else None
        features_list[i]["interior_score"] = float(int_score) if int_score is not None else float("nan")
        features_list[i]["layout_score"] = float(lay_score) if lay_score is not None else float("nan")


def predict_batch_ensemble(
    models: dict[str, Any],
    weights: dict[str, float],
    smearing_factor: float,
    df: pd.DataFrame,
) -> np.ndarray:
    """アンサンブルモデルによるバッチ予測"""
    preds_log_dict = {}
    for algo, model in models.items():
        if model and weights.get(algo, 0.0) > 0:
            df_for_pred = align_features(df, model)
            pred_log = model.predict(df_for_pred)
            preds_log_dict[algo] = np.array(pred_log)
    areas = df["area"].values
    return apply_smearing_and_ensemble(preds_log_dict, weights, smearing_factor, areas)


def predict_batch_ensemble_with_p10(
    models: dict[str, Any],
    weights: dict[str, float],
    smearing_factor: float,
    df: pd.DataFrame,
    p10_model: Any = None,
    p10_conformal_offset: float = 0.0,
) -> tuple[np.ndarray, np.ndarray]:
    """点予測値と Split Conformal 較正済み P10 下限予測値を一括算出（未保存時はアンサンブル分散フォールバック）"""
    preds_log_dict = {}
    for algo, model in models.items():
        if model and weights.get(algo, 0.0) > 0:
            df_for_pred = align_features(df, model)
            preds_log_dict[algo] = np.asarray(model.predict(df_for_pred), dtype=float)
    areas = np.asarray(df["area"].values, dtype=float)

    if p10_model is None:
        return compute_prediction_interval_p10(preds_log_dict, weights, smearing_factor, areas)

    point_preds = apply_smearing_and_ensemble(preds_log_dict, weights, smearing_factor, areas)
    df_p10 = align_features(df, p10_model)
    calibrated_log = np.asarray(p10_model.predict(df_p10), dtype=float) - float(p10_conformal_offset)
    p10_units = np.maximum(0.0, np.expm1(calibrated_log))
    p10_raw = p10_units * areas
    floor_positive = np.where(point_preds > 0.0, np.maximum(1.0, point_preds * 0.35), 0.0)
    p10_bounded = np.minimum(point_preds, np.maximum(floor_positive, p10_raw))
    return point_preds, p10_bounded


def _resolve_models_and_master(
    reg: ModelRegistry,
    ptype: str,
    stage_key: str,
    models_provider: Any,
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """モデル辞書および市場マスタを解決"""
    if callable(models_provider):
        first_m, second_m, mkt_master = models_provider(ptype)
        return (second_m if stage_key == "second" else first_m), mkt_master
    return reg.models(ptype, stage_key), reg.market_master()


def _resolve_weights_and_smearing(
    reg: ModelRegistry,
    ptype: str,
    stage_key: str,
    dynamic_weights: dict[str, Any] | None,
    smearing_factors: dict[str, Any] | None,
) -> tuple[dict[str, float], float]:
    """重みとスミアリング係数を解決"""
    if dynamic_weights and ptype in dynamic_weights:
        weights = dynamic_weights.get(ptype, {}).get(stage_key) or reg.weights(ptype, stage_key)
    else:
        weights = reg.weights(ptype, stage_key)

    if smearing_factors and ptype in smearing_factors:
        val = smearing_factors.get(ptype, {}).get(stage_key, 1.0)
        smearing_factor = float(val) if val and float(val) > 0 else 1.0
    else:
        smearing_factor = reg.smearing(ptype, stage_key)

    return weights, smearing_factor


def _extract_area_key(prop: Any) -> str:
    pref = prop.get("prefecture") if isinstance(prop, dict) else getattr(prop, "prefecture", "")
    city = prop.get("city") if isinstance(prop, dict) else getattr(prop, "city", "")
    pref_s = str(pref or "").strip()
    city_s = str(city or "").strip()
    return f"{pref_s}_{city_s}" if (pref_s and city_s) else ""


def _calibrate_single_prediction(
    val: float,
    prop: Any,
    ptype: str,
    reg: ModelRegistry,
    has_residual: bool,
    has_teacher: bool,
    dampen_fn: Any,
) -> float:
    area_key = _extract_area_key(prop)
    if has_residual:
        bias_factor = float(reg.residual_bias_factor(ptype, area_key=area_key))
        if not np.isclose(bias_factor, 1.0):
            val *= bias_factor
    if has_teacher:
        teacher_factor = float(reg.teacher_bias_factor(ptype, area_key=area_key))
        if 0.0 < teacher_factor < 1.0:
            val = dampen_fn(val, _extract_asking_price_man(prop), teacher_factor)
    return val


def _apply_bias_and_teacher_calibration(
    preds_arr: np.ndarray,
    ptype: str,
    reg: ModelRegistry,
    sub_props: list[Any] | None = None,
) -> np.ndarray:
    """残差バイアス補正（全体）および教師過大評価ダンピング（pred > asking のみ）を適用する。"""
    from package.ml.training.daily_feedback import apply_teacher_overestimate_dampening

    calibrated = np.asarray(preds_arr, dtype=np.float64).copy()
    has_residual = hasattr(reg, "residual_bias_factor")
    has_teacher = hasattr(reg, "teacher_bias_factor")
    if not has_residual and not has_teacher:
        return calibrated

    if sub_props is None or len(sub_props) != len(calibrated):
        bias_factor = float(reg.residual_bias_factor(ptype)) if has_residual else 1.0
        return calibrated * bias_factor if not np.isclose(bias_factor, 1.0) else calibrated

    for i, prop in enumerate(sub_props):
        calibrated[i] = _calibrate_single_prediction(
            float(calibrated[i]),
            prop,
            ptype,
            reg,
            has_residual,
            has_teacher,
            apply_teacher_overestimate_dampening,
        )
    return calibrated


def _predict_single_type_group(
    reg: ModelRegistry,
    ptype: str,
    items: list[tuple[int, Any]],
    stage_key: str,
    models_provider: Any,
    dynamic_weights: Any,
    smearing_factors: Any,
    features_list: list[dict[str, Any]] | None,
    interior_scores: list[float] | None,
    layout_scores: list[float] | None,
    total_props_len: int,
    final_results: list[int],
) -> None:
    models, mkt_master = _resolve_models_and_master(reg, ptype, stage_key, models_provider)
    if not models:
        return

    sub_indices = [idx for idx, _ in items]
    sub_props = [p for _, p in items]

    if features_list is not None and len(features_list) == total_props_len:
        group_features = [dict(features_list[idx]) for idx in sub_indices]
    else:
        group_features = build_features_batch(sub_props, ptype, mkt_comparison_master=mkt_master)

    if stage_key == "second":
        attach_image_scores(group_features, sub_indices, interior_scores, layout_scores)

    loc_encoder = _resolve_location_encoder(reg, ptype, stage_key, models_provider)
    raw_df = _enrich_inference_df_with_location_encoder(group_features, ptype, loc_encoder)
    feature_cols = FEATURE_SETS.get(ptype, {}).get(stage_key, [])
    df = prepare_df_features(raw_df, feature_cols)

    weights, smearing_factor = _resolve_weights_and_smearing(
        reg, ptype, stage_key, dynamic_weights, smearing_factors
    )

    preds_arr = predict_batch_ensemble(models, weights, smearing_factor, df)
    preds_arr = _apply_bias_and_teacher_calibration(preds_arr, ptype, reg, sub_props=sub_props)
    for i, val in enumerate(preds_arr):
        final_results[sub_indices[i]] = int(max(0, val))


def bulk_predict(
    properties_list: list[Any],
    stage: str = "first",
    interior_scores: list[float] | None = None,
    layout_scores: list[float] | None = None,
    registry: ModelRegistry | None = None,
    models_provider: Any = None,
    weights_provider: Any = None,
    smearing_provider: Any = None,
    features_list: list[dict[str, Any]] | None = None,
) -> list[int]:
    """複数物件に対する一括ベクトル化推論 (一次・二次統合)"""
    if not properties_list:
        return []

    reg = registry or get_default_registry()
    stage_key = "second" if "second" in stage.lower() else "first"
    grouped_props = group_properties_by_type(properties_list)
    final_results = [0] * len(properties_list)

    dynamic_weights = weights_provider(reg.model_dir) if callable(weights_provider) else None
    smearing_factors = smearing_provider(reg.model_dir) if callable(smearing_provider) else None

    for ptype, items in grouped_props.items():
        _predict_single_type_group(
            reg=reg,
            ptype=ptype,
            items=items,
            stage_key=stage_key,
            models_provider=models_provider,
            dynamic_weights=dynamic_weights,
            smearing_factors=smearing_factors,
            features_list=features_list,
            interior_scores=interior_scores,
            layout_scores=layout_scores,
            total_props_len=len(properties_list),
            final_results=final_results,
        )

    return final_results


ANOMALY_OVERPREDICTION_RATIO = 2.0
ANOMALY_UNDERPREDICTION_RATIO = 0.35


def _extract_asking_price_man(prop: Any) -> float:
    raw = prop.get("price") if isinstance(prop, dict) else getattr(prop, "price", None)
    if raw is None:
        return 0.0
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return 0.0
    # 100,000以上は円単位とみなして万円換算
    return val / 10000.0 if val >= 100000 else val


_ANOMALY_DIAG_COLS = (
    "area",
    "anchor_log_unit_price",
    "chome_oof_unit_price",
    "station_walk_oof_unit_price",
    "building_oof_unit_price",
    "kanrihi",
    "syuzen",
)


def _build_anomaly_feature_snapshot(raw_df: pd.DataFrame, row_idx: int) -> dict[str, float | None]:
    return {
        col: (round(float(raw_df[col].iloc[row_idx]), 4) if pd.notna(raw_df[col].iloc[row_idx]) else None)
        for col in _ANOMALY_DIAG_COLS
        if col in raw_df.columns
    }


def _log_prediction_anomalies(
    sub_props: list[Any],
    ptype: str,
    stage_key: str,
    raw_df: pd.DataFrame,
    pts: np.ndarray,
    p10s: np.ndarray,
) -> None:
    """売出価格と予測価格が著しく乖離した物件の特徴量スナップショットを構造化ログに記録する"""
    for i, prop in enumerate(sub_props):
        asking_man = _extract_asking_price_man(prop)
        pred_man = float(pts[i])
        if asking_man <= 0 or pred_man <= 0:
            continue
        ratio = pred_man / asking_man
        if ANOMALY_UNDERPREDICTION_RATIO < ratio < ANOMALY_OVERPREDICTION_RATIO:
            continue
        url = prop.get("pageUrl") if isinstance(prop, dict) else getattr(prop, "pageUrl", "")
        name = prop.get("propertyName") if isinstance(prop, dict) else getattr(prop, "propertyName", "")
        logger.warning(
            "ML_PREDICTION_ANOMALY: ptype=%s stage=%s ratio=%.2fx asking=%.1f pred=%.1f p10=%.1f name=%s url=%s features=%s",
            ptype,
            stage_key,
            ratio,
            asking_man,
            pred_man,
            float(p10s[i]),
            name,
            url,
            _build_anomaly_feature_snapshot(raw_df, i),
        )


def bulk_predict_with_p10(
    properties_list: list[Any],
    stage: str = "first",
    registry: ModelRegistry | None = None,
    models_provider: Any = None,
    weights_provider: Any = None,
    smearing_provider: Any = None,
    features_list: list[dict[str, Any]] | None = None,
    interior_scores: list[float] | None = None,
    layout_scores: list[float] | None = None,
) -> tuple[list[int], list[int]]:
    """複数物件に対する点予測値および P10 下限予測値の一括ベクトル化推論"""
    if not properties_list:
        return [], []

    reg = registry or get_default_registry()
    stage_key = "second" if "second" in stage.lower() else "first"
    grouped_props = group_properties_by_type(properties_list)
    point_results = [0] * len(properties_list)
    p10_results = [0] * len(properties_list)

    dynamic_weights = weights_provider(reg.model_dir) if callable(weights_provider) else None
    smearing_factors = smearing_provider(reg.model_dir) if callable(smearing_provider) else None

    for ptype, items in grouped_props.items():
        models, mkt_master = _resolve_models_and_master(reg, ptype, stage_key, models_provider)
        if not models:
            continue
        sub_indices = [idx for idx, _ in items]
        sub_props = [p for _, p in items]
        group_features = (
            [dict(features_list[idx]) for idx in sub_indices]
            if features_list is not None and len(features_list) == len(properties_list)
            else build_features_batch(sub_props, ptype, mkt_comparison_master=mkt_master)
        )
        if stage_key == "second":
            attach_image_scores(group_features, sub_indices, interior_scores, layout_scores)
        loc_encoder = _resolve_location_encoder(reg, ptype, stage_key, models_provider)
        raw_df = _enrich_inference_df_with_location_encoder(group_features, ptype, loc_encoder)
        df = prepare_df_features(raw_df, FEATURE_SETS.get(ptype, {}).get(stage_key, []))
        weights, sf = _resolve_weights_and_smearing(reg, ptype, stage_key, dynamic_weights, smearing_factors)
        p10_m = reg.p10_model(ptype, stage_key)
        p10_off = reg.p10_conformal_offset(ptype, stage_key)
        pts, p10s = predict_batch_ensemble_with_p10(models, weights, sf, df, p10_model=p10_m, p10_conformal_offset=p10_off)
        pts_cal = _apply_bias_and_teacher_calibration(pts, ptype, reg, sub_props=sub_props)
        ratios = np.where(pts > 0.0, pts_cal / np.maximum(pts, 1e-6), 1.0)
        p10s_cal = np.minimum(pts_cal, np.maximum(0.0, np.asarray(p10s, dtype=np.float64) * ratios))
        _log_prediction_anomalies(sub_props, ptype, stage_key, raw_df, pts_cal, p10s_cal)
        for i, idx in enumerate(sub_indices):
            pt_int = int(max(0, pts_cal[i]))
            p10_int = min(pt_int, int(max(0, p10s_cal[i])))
            point_results[idx] = pt_int
            p10_results[idx] = p10_int

    return point_results, p10_results


def _predict_stage_from_raw_features(
    raw_features: list[dict[str, Any]],
    ptype: str,
    stage: str,
    models_dict: dict[str, Any] | None,
    reg: ModelRegistry,
    models_provider: Any,
    dynamic_weights: Any,
    smearing_factors: Any,
    sub_props: list[Any] | None = None,
) -> list[int]:
    if not models_dict:
        return [0] * len(raw_features)
    loc_enc = _resolve_location_encoder(reg, ptype, stage, models_provider)
    raw_df = _enrich_inference_df_with_location_encoder(raw_features, ptype, loc_enc)
    cols = FEATURE_SETS.get(ptype, {}).get(stage, [])
    df_feat = prepare_df_features(raw_df, cols)
    weights, sf = _resolve_weights_and_smearing(reg, ptype, stage, dynamic_weights, smearing_factors)
    preds = predict_batch_ensemble(models_dict, weights, sf, df_feat)
    preds_cal = _apply_bias_and_teacher_calibration(preds, ptype, reg, sub_props=sub_props)
    return [int(max(0, val)) for val in preds_cal]


def predict_both_stages(
    properties_list: list[Any],
    interior_scores: list[float] | None = None,
    layout_scores: list[float] | None = None,
    registry: ModelRegistry | None = None,
    models_provider: Any = None,
    weights_provider: Any = None,
    smearing_provider: Any = None,
) -> list[tuple[int, int]]:
    """一次・二次理論価格を一括算出。特徴量抽出を1回のみ実行して一時メモリとレイテンシを削減 (Issue #717)"""
    if not properties_list:
        return []

    reg = registry or get_default_registry()
    grouped_props = group_properties_by_type(properties_list)
    results: list[tuple[int, int]] = [(0, 0)] * len(properties_list)

    dynamic_weights = weights_provider(reg.model_dir) if callable(weights_provider) else None
    smearing_factors = smearing_provider(reg.model_dir) if callable(smearing_provider) else None

    for ptype, items in grouped_props.items():
        sub_indices = [idx for idx, _ in items]
        sub_props = [p for _, p in items]

        models_first, mkt_master = _resolve_models_and_master(reg, ptype, "first", models_provider)
        models_second, _ = _resolve_models_and_master(reg, ptype, "second", models_provider)

        # 共通特徴量を 1 回のみ生成
        base_features = build_features_batch(sub_props, ptype, mkt_comparison_master=mkt_master)

        # 一次推論
        p1_list = _predict_stage_from_raw_features(
            base_features,
            ptype,
            "first",
            models_first,
            reg,
            models_provider,
            dynamic_weights,
            smearing_factors,
            sub_props=sub_props,
        )

        # 二次推論（室内・間取りスコアを付与）
        p2_list = [0] * len(sub_indices)
        if models_second:
            feat2 = [dict(f) for f in base_features]
            attach_image_scores(feat2, sub_indices, interior_scores, layout_scores)
            p2_list = _predict_stage_from_raw_features(
                feat2,
                ptype,
                "second",
                models_second,
                reg,
                models_provider,
                dynamic_weights,
                smearing_factors,
                sub_props=sub_props,
            )

        for i, idx in enumerate(sub_indices):
            results[idx] = (p1_list[i], p2_list[i])

    return results



def log_prediction_error(
    property_obj: Any,
    property_type: str,
    predicted_price: float,
    actual_price: float,
    features: dict[str, Any] | None = None,
) -> None:
    """乖離率が +-30% 以上の予測エラー物件をログファイルにCSV出力する (自己改善サイクルの基盤)"""
    if not actual_price or float(actual_price) <= 0:
        return

    features = features or {}
    predicted_price_man = float(predicted_price)
    actual_price_val = float(actual_price)
    actual_price_man = (actual_price_val / 10000.0) if actual_price_val >= 100_000.0 else actual_price_val

    area_val = features.get("area", 0) or features.get("tochi_menseki", 0)
    if not area_val or float(area_val) <= 0:
        return

    error_ratio = (predicted_price_man - actual_price_man) / actual_price_man
    if abs(error_ratio) >= 0.3:
        log_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "logs")
        os.makedirs(log_dir, exist_ok=True)
        log_path = os.path.join(log_dir, "prediction_errors.csv")

        def get_attr(obj: Any, name: str, default: Any = None) -> Any:
            if isinstance(obj, dict):
                return obj.get(name, default)
            return getattr(obj, name, default)

        page_url = get_attr(property_obj, "pageUrl", "") or get_attr(property_obj, "page_url", "")
        address = get_attr(property_obj, "address", "") or f"{features.get('prefecture', '')}{features.get('city', '')}"

        now_str = datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%d %H:%M:%S")
        row = {
            "timestamp": now_str,
            "property_type": property_type,
            "page_url": page_url,
            "address": address,
            "actual_price": actual_price,
            "predicted_price": predicted_price,
            "error_ratio": f"{error_ratio:.4f}",
            **{k: v for k, v in features.items() if k not in ["prefecture", "city", "station", "company", "kouzou"]},
        }

        df_row = pd.DataFrame([row])
        header = not os.path.exists(log_path)
        try:
            df_row.to_csv(log_path, mode="a", index=False, header=header, encoding="utf-8-sig")
            logger.info("ML: Logged prediction error for %s (Error: %.1f%%)", page_url, error_ratio * 100)
        except Exception:
            logger.exception("ML: Failed to write prediction error log")


