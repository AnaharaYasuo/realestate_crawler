"""
前日推定結果を活用した日次精度向上フィードバックモジュール (Issue #2100)

1. 日次予測誤差ログ＆ドリフト監視
2. 高誤差サンプル（ハードネガティブ）重み付け＆エリア・種別残差バイアス補正
3. 日次モデル比較ゲート（Champion / Challenger）
"""

from __future__ import annotations

import datetime
import hashlib
import logging
import os
from collections.abc import Sequence
from typing import Any

import numpy as np

logger = logging.getLogger(__name__)

MAX_HISTORY_DAYS = 90


def _to_positive_float(val: Any) -> float | None:
    if val is None:
        return None
    try:
        f = float(val)
    except (ValueError, TypeError):
        return None
    if not np.isfinite(f) or f <= 0.0:
        return None
    return f


def compute_daily_error_summary(
    records: list[dict[str, Any]],
    ptype: str,
    evaluation_date: str | None = None,
    high_error_threshold: float = 0.30,
) -> dict[str, Any]:
    """前日推定結果レコード群から種別・エリア別の誤差サマリー (MAPE / MdAPE / バイアス率) を算出する。"""
    eval_date = evaluation_date or datetime.datetime.now(datetime.UTC).date().isoformat()

    abs_pct_errors: list[float] = []
    signed_bias_ratios: list[float] = []
    high_error_count = 0
    area_buckets: dict[str, list[tuple[float, float]]] = {}

    for rec in records:
        actual = _to_positive_float(rec.get("actual_price"))
        pred = _to_positive_float(rec.get("predicted_price"))
        if actual is None or pred is None:
            continue

        rel_err = abs(actual - pred) / actual
        bias_ratio = (actual - pred) / pred
        abs_pct_errors.append(rel_err * 100.0)
        signed_bias_ratios.append(bias_ratio)
        if rel_err >= high_error_threshold:
            high_error_count += 1

        area_key = str(rec.get("area_key") or "").strip()
        if area_key:
            area_buckets.setdefault(area_key, []).append((rel_err * 100.0, bias_ratio))

    if not abs_pct_errors:
        return {
            "date": eval_date,
            "ptype": ptype,
            "sample_count": 0,
            "mape": 0.0,
            "mdape": 0.0,
            "median_bias_ratio": 0.0,
            "high_error_count": 0,
            "high_error_rate": 0.0,
            "area_metrics": {},
        }

    err_arr = np.array(abs_pct_errors, dtype=np.float64)
    bias_arr = np.array(signed_bias_ratios, dtype=np.float64)

    area_metrics: dict[str, dict[str, float | int]] = {}
    for area_key, pairs in area_buckets.items():
        a_errs = np.array([p[0] for p in pairs], dtype=np.float64)
        a_bias = np.array([p[1] for p in pairs], dtype=np.float64)
        area_metrics[area_key] = {
            "count": len(pairs),
            "mape": round(float(np.mean(a_errs)), 4),
            "mdape": round(float(np.median(a_errs)), 4),
            "median_bias_ratio": round(float(np.median(a_bias)), 4),
        }

    sample_count = len(abs_pct_errors)
    return {
        "date": eval_date,
        "ptype": ptype,
        "sample_count": sample_count,
        "mape": round(float(np.mean(err_arr)), 4),
        "mdape": round(float(np.median(err_arr)), 4),
        "median_bias_ratio": round(float(np.median(bias_arr)), 4),
        "high_error_count": high_error_count,
        "high_error_rate": round(high_error_count / sample_count, 4),
        "area_metrics": area_metrics,
    }


def detect_error_drift(
    current_summary: dict[str, Any],
    previous_history: list[dict[str, Any]] | None,
    delta_threshold_pt: float = 3.0,
    abs_threshold_pct: float = 35.0,
) -> dict[str, Any]:
    """当日の誤差サマリーと直近履歴を比較して精度ドリフトを検知する。"""
    reasons: list[str] = []
    sample_count = int(current_summary.get("sample_count", 0))
    cur_mape = float(current_summary.get("mape", 0.0))

    if sample_count == 0:
        return {"is_drifted": False, "reasons": [], "delta_mape_pt": 0.0}

    if cur_mape > abs_threshold_pct:
        reasons.append(f"MAPE {cur_mape:.2f}% exceeded absolute threshold {abs_threshold_pct:.2f}%")

    delta_mape_pt = 0.0
    if previous_history:
        valid_prev = [h for h in previous_history if isinstance(h, dict) and "mape" in h]
        if valid_prev:
            prev_mape = float(valid_prev[-1]["mape"])
            delta_mape_pt = round(cur_mape - prev_mape, 4)
            if delta_mape_pt >= delta_threshold_pt:
                reasons.append(
                    f"MAPE degraded by +{delta_mape_pt:.2f}pt vs previous ({prev_mape:.2f}% -> {cur_mape:.2f}%)"
                )

    return {
        "is_drifted": len(reasons) > 0,
        "reasons": reasons,
        "delta_mape_pt": delta_mape_pt,
    }


def append_daily_error_history(
    history_map: dict[str, list[dict[str, Any]]],
    ptype: str,
    summary: dict[str, Any],
    max_days: int = MAX_HISTORY_DAYS,
) -> dict[str, list[dict[str, Any]]]:
    """種別ごとの日次誤差履歴に当日サマリーを追記し、直近 max_days 件に保持する。"""
    if summary.get("sample_count", 0) <= 0:
        return history_map
    entries = list(history_map.get(ptype, []))
    compact = {k: v for k, v in summary.items() if k != "area_metrics"}
    # 同日のエントリがあれば上書き
    entries = [e for e in entries if e.get("date") != compact.get("date")]
    entries.append(compact)
    history_map[ptype] = entries[-max_days:]
    return history_map


def apply_error_feedback_weights(
    base_weights: np.ndarray,
    urls: Any,
    error_map: dict[str, float] | None,
    max_boost: float = 1.8,
    error_threshold: float = 0.20,
    outlier_cap: float = 1.50,
) -> np.ndarray:
    """
    前日推定誤差が大きい物件（ハードネガティブ）に対してサンプル重みを緩やかにブーストする。
    異常値（>= outlier_cap）はパース不備や特殊物件のノイズ保護のためブーストしない。
    """
    weights = np.asarray(base_weights, dtype=np.float64).copy()
    if len(weights) == 0 or not error_map:
        return weights

    multipliers = np.ones(len(weights), dtype=np.float64)
    for idx, url in enumerate(urls):
        if not url:
            continue
        err = error_map.get(str(url))
        if err is None or not np.isfinite(err):
            continue
        abs_err = abs(float(err))
        if error_threshold <= abs_err < outlier_cap:
            # error_threshold..1.0 の範囲で 1.0..max_boost へ線形スケール
            ratio = min(1.0, (abs_err - error_threshold) / max(0.05, 1.0 - error_threshold))
            multipliers[idx] = 1.0 + (max_boost - 1.0) * ratio

    adjusted = weights * multipliers
    mean_w = float(np.mean(adjusted))
    if mean_w > 0.0 and np.isfinite(mean_w):
        adjusted = adjusted / mean_w
    return adjusted.astype(np.float64)


def compute_residual_bias_table(
    records: list[dict[str, Any]],
    min_samples: int = 10,
    shrinkage: float = 20.0,
    clip_range: tuple[float, float] = (0.85, 1.15),
) -> dict[str, Any]:
    """
    前日推定結果から Empirical-Bayes 平滑化済みの乗算残差バイアス補正テーブルを算出する。
    各係数は actual / predicted の中央値を 1.0 側へ shrinkage し、clip_range で過補正を防ぐ。
    """
    lo, hi = clip_range
    all_ratios: list[float] = []
    area_ratios: dict[str, list[float]] = {}

    for rec in records:
        actual = _to_positive_float(rec.get("actual_price"))
        pred = _to_positive_float(rec.get("predicted_price"))
        if actual is None or pred is None:
            continue
        ratio = actual / pred
        if not (0.2 <= ratio <= 5.0):
            continue
        all_ratios.append(ratio)
        area_key = str(rec.get("area_key") or "").strip()
        if area_key:
            area_ratios.setdefault(area_key, []).append(ratio)

    if len(all_ratios) < min_samples:
        return {"global": 1.0, "areas": {}, "sample_count": len(all_ratios)}

    raw_global = float(np.median(all_ratios))
    n_global = float(len(all_ratios))
    smoothed_global = (n_global * raw_global + shrinkage * 1.0) / (n_global + shrinkage)
    global_factor = round(float(np.clip(smoothed_global, lo, hi)), 4)

    areas: dict[str, float] = {}
    for area_key, vals in area_ratios.items():
        if len(vals) < min_samples:
            continue
        raw_area = float(np.median(vals))
        n_area = float(len(vals))
        smoothed_area = (n_area * raw_area + shrinkage * global_factor) / (n_area + shrinkage)
        areas[area_key] = round(float(np.clip(smoothed_area, lo, hi)), 4)

    return {
        "global": global_factor,
        "areas": areas,
        "sample_count": len(all_ratios),
    }


def resolve_residual_bias_factor(
    bias_tables: dict[str, Any] | None,
    ptype: str,
    area_key: str = "",
) -> float:
    """推論時に種別・エリアに対応する残差バイアス補正係数を解決する（未登録時は 1.0）。"""
    if not isinstance(bias_tables, dict):
        return 1.0
    table = bias_tables.get(ptype)
    if not isinstance(table, dict):
        return 1.0
    areas = table.get("areas")
    if area_key and isinstance(areas, dict) and area_key in areas:
        val = _to_positive_float(areas[area_key])
        if val is not None:
            return val
    global_val = _to_positive_float(table.get("global"))
    return global_val if global_val is not None else 1.0


_ML_PTYPE_ALIASES: dict[str, tuple[str, ...]] = {
    "mansion": ("mansion", "invest_mansion", "investmentmansion"),
    "kodate": ("kodate", "invest_kodate", "investmentkodate"),
    "apartment": (
        "apartment",
        "invest_apartment",
        "investmentapartment",
        "investment",
        "investmentbuilding",
    ),
    "tochi": ("tochi", "land"),
}
_ALIAS_TO_ML_PTYPE: dict[str, str] = {
    alias: base for base, aliases in _ML_PTYPE_ALIASES.items() for alias in aliases
}


def normalize_ml_property_type(raw_ptype: str | None) -> str:
    """教師/DB の物件種別表記ゆれを 4 基底 ML モデル種別へ正規化する。"""
    key = str(raw_ptype or "").strip().lower()
    return _ALIAS_TO_ML_PTYPE.get(key, key)


def _extract_record_area_key(rec: dict[str, Any]) -> str:
    direct = str(rec.get("area_key") or "").strip()
    if direct:
        return direct
    pref = str(rec.get("prefecture") or "").strip()
    city = str(rec.get("city") or "").strip()
    return f"{pref}_{city}" if (pref and city) else ""


def _weighted_median(values: Sequence[float], weights: Sequence[float] | None = None) -> float:
    arr = np.asarray(values, dtype=np.float64)
    if len(arr) == 0:
        return 1.0
    if weights is None or len(weights) != len(arr):
        return float(np.median(arr))
    w = np.clip(np.asarray(weights, dtype=np.float64), 0.0, None)
    total_w = float(np.sum(w))
    if total_w <= 1e-12:
        return float(np.median(arr))
    order = np.argsort(arr)
    sorted_vals = arr[order]
    cum_w = np.cumsum(w[order]) / total_w
    idx = int(np.searchsorted(cum_w, 0.5, side="left"))
    return float(sorted_vals[min(idx, len(sorted_vals) - 1)])


def _compute_teacher_record_weight(
    rec: dict[str, Any],
    *,
    use_time_decay: bool,
    half_life_days: float,
    reference_date: datetime.date,
    use_clean_ml_weight: bool,
) -> float:
    weight = 1.0
    if use_clean_ml_weight:
        if rec.get("clean_ml_weight") is not None:
            weight *= float(np.clip(float(rec["clean_ml_weight"]), 0.05, 1.0))
        elif rec.get("failure_layer") or rec.get("reason_tags"):
            from package.ml.teacher_residual_vector import (
                compute_clean_ml_weight,
                compute_teacher_reason_axis_weights,
            )

            is_s2 = str(rec.get("latest_eval_stage") or "").strip().lower() == "stage2"
            shares = compute_teacher_reason_axis_weights(
                rec.get("reason_tags"),
                failure_layer=str(rec.get("failure_layer") or ""),
                teacher_summary=str(rec.get("teacher_summary") or ""),
                is_stage2_completed=is_s2,
            )
            weight *= compute_clean_ml_weight(
                shares,
                failure_layer=str(rec.get("failure_layer") or ""),
                reason_tags=rec.get("reason_tags") or (),
                is_stage2_completed=is_s2,
            )
    if use_time_decay and half_life_days > 0.0:
        raw_date = str(rec.get("exported_date") or "").strip()[:10]
        try:
            rec_date = datetime.date.fromisoformat(raw_date)
            age_days = max(0, (reference_date - rec_date).days)
            weight *= 0.5 ** (age_days / float(half_life_days))
        except ValueError:
            pass
    return weight


def _compute_teacher_area_bias(
    area_entries: dict[str, list[tuple[float, float]]],
    global_factor: float,
    min_area_samples: int,
    area_shrinkage: float,
    lo: float,
    hi: float,
) -> dict[str, float]:
    areas: dict[str, float] = {}
    for area_key, pairs in area_entries.items():
        if len(pairs) < min_area_samples:
            continue
        vals = [p[0] for p in pairs]
        ws = [p[1] for p in pairs]
        raw_area = _weighted_median(vals, ws)
        eff_n = float(sum(ws))
        smoothed_area = (eff_n * raw_area + area_shrinkage * global_factor) / (eff_n + area_shrinkage)
        areas[area_key] = round(float(np.clip(smoothed_area, lo, hi)), 4)
    return areas


def _collect_teacher_bias_buckets(
    teacher_records: list[dict[str, Any]],
    *,
    normalize_ptype: bool,
    use_time_decay: bool,
    half_life_days: float,
    ref_date: datetime.date,
    use_clean_ml_weight: bool,
) -> tuple[dict[str, list[tuple[float, float]]], dict[str, dict[str, list[tuple[float, float]]]]]:
    by_ptype: dict[str, list[tuple[float, float]]] = {}
    by_ptype_area: dict[str, dict[str, list[tuple[float, float]]]] = {}
    for rec in teacher_records:
        raw_ptype = str(rec.get("property_type") or "").strip().lower()
        ptype = normalize_ml_property_type(raw_ptype) if normalize_ptype else raw_ptype
        fair = _to_positive_float(rec.get("teacher_fair_price_man"))
        pred = _to_positive_float(rec.get("raw_oof_predicted_price_man")) or _to_positive_float(
            rec.get("ml_predicted_price_man")
        )
        if not ptype or fair is None or pred is None:
            continue
        ratio = fair / pred
        if not (0.15 <= ratio <= 3.0):
            continue
        w = _compute_teacher_record_weight(
            rec,
            use_time_decay=use_time_decay,
            half_life_days=half_life_days,
            reference_date=ref_date,
            use_clean_ml_weight=use_clean_ml_weight,
        )
        by_ptype.setdefault(ptype, []).append((ratio, w))
        area_key = _extract_record_area_key(rec)
        if area_key:
            by_ptype_area.setdefault(ptype, {}).setdefault(area_key, []).append((ratio, w))
    return by_ptype, by_ptype_area


def compute_teacher_price_bias_table(
    teacher_records: list[dict[str, Any]],
    *,
    min_samples: int = 5,
    shrinkage: float = 15.0,
    clip_range: tuple[float, float] = (0.55, 1.10),
    normalize_ptype: bool = False,
    min_area_samples: int = 5,
    area_shrinkage: float = 10.0,
    use_time_decay: bool = False,
    half_life_days: float = 90.0,
    reference_date: datetime.date | None = None,
    use_clean_ml_weight: bool = False,
) -> dict[str, dict[str, Any]]:
    """
    ブラウザ Gemini 教師フィードバック（teacher_fair_price_man / raw_oof or ml_predicted_price_man）から、
    種別別・エリア別の Empirical-Bayes 平滑化済み過大予測バイアス補正テーブルを算出する (Issue #2791, #2864, #2904, #2940)。
    """
    lo, hi = clip_range
    ref_date = reference_date or datetime.datetime.now(datetime.UTC).date()
    by_ptype, by_ptype_area = _collect_teacher_bias_buckets(
        teacher_records,
        normalize_ptype=normalize_ptype,
        use_time_decay=use_time_decay,
        half_life_days=half_life_days,
        ref_date=ref_date,
        use_clean_ml_weight=use_clean_ml_weight,
    )

    result: dict[str, dict[str, Any]] = {}
    for ptype, pairs in by_ptype.items():
        if len(pairs) < min_samples:
            continue
        ratios = [p[0] for p in pairs]
        ws = [p[1] for p in pairs]
        raw_med = _weighted_median(ratios, ws)
        eff_n = float(sum(ws))
        smoothed = (eff_n * raw_med + shrinkage * 1.0) / (eff_n + shrinkage)
        factor = round(float(np.clip(smoothed, lo, hi)), 4)
        areas = _compute_teacher_area_bias(
            by_ptype_area.get(ptype, {}),
            factor,
            min_area_samples,
            area_shrinkage,
            lo,
            hi,
        )
        result[ptype] = {
            "global": factor,
            "areas": areas,
            "sample_count": len(ratios),
            "effective_sample_count": round(eff_n, 2),
            "raw_median_ratio": round(raw_med, 4),
        }
    return result


def build_teacher_hard_negative_error_map(
    teacher_records: list[dict[str, Any]],
    *,
    min_rel_error: float = 0.20,
) -> dict[str, float]:
    """教師妥当価格と最新予測価格の乖離が大きい URL を、連続クリーン重み減衰付きでマップへ変換する。"""
    error_map: dict[str, float] = {}
    ref_date = datetime.datetime.now(datetime.UTC).date()
    for rec in teacher_records:
        url = str(rec.get("property_url") or "").strip()
        fair = _to_positive_float(rec.get("teacher_fair_price_man"))
        pred = _to_positive_float(rec.get("latest_ml_predicted_price_man")) or _to_positive_float(
            rec.get("ml_predicted_price_man")
        )
        if not url or fair is None or pred is None:
            continue
        rel_err = abs(pred - fair) / pred
        has_quality_hint = bool(
            rec.get("clean_ml_weight") is not None
            or rec.get("reason_tags")
            or str(rec.get("failure_layer") or "").strip().upper() == "PARSER"
        )
        clean_w = (
            _compute_teacher_record_weight(
                rec,
                use_time_decay=False,
                half_life_days=90.0,
                reference_date=ref_date,
                use_clean_ml_weight=True,
            )
            if has_quality_hint
            else 1.0
        )
        weighted_err = rel_err * clean_w
        if weighted_err >= min_rel_error:
            prev = error_map.get(url, 0.0)
            if weighted_err > prev:
                error_map[url] = round(float(weighted_err), 4)
    return error_map


def apply_teacher_overestimate_dampening(
    predicted_price: float,
    asking_price: float,
    teacher_factor: float,
) -> float:
    """教師過大評価係数を pred > asking の上振れ幅にのみ適用し、選択バイアスを抑えつつ割安錯覚を抑制する。"""
    if asking_price <= 0.0 or predicted_price <= asking_price:
        return float(predicted_price)
    if not (0.0 < teacher_factor < 1.0):
        return float(predicted_price)
    return float(asking_price + (predicted_price - asking_price) * teacher_factor)


def _record_area_key(area_map: dict[str, str], url: Any, pref: Any, city: Any) -> None:
    pref_s = str(pref or "").strip()
    city_s = str(city or "").strip()
    if url and pref_s and city_s:
        area_map[str(url)] = f"{pref_s}_{city_s}"


def _fill_eval_meta_by_ids(
    model_cls: Any,
    eval_ids: list[int],
    step: int,
    area_map: dict[str, str],
    latest_pred_map: dict[int, tuple[float | None, str]],
) -> None:
    unique_eids = list(dict.fromkeys(int(eid) for eid in eval_ids if eid is not None))
    for i in range(0, len(unique_eids), step):
        chunk = unique_eids[i : i + step]
        rows = model_cls.objects.filter(id__in=chunk).values_list(
            "id",
            "property_url",
            "prefecture",
            "city",
            "first_stage_predicted_price",
            "second_stage_predicted_price",
            "analysis_status",
        )
        for eid, url, pref, city, p1, p2, status in rows:
            _record_area_key(area_map, url, pref, city)
            p2_val = _to_positive_float(p2)
            is_s2 = str(status or "").strip().lower() == "completed" and p2_val is not None
            latest_pred_map[int(eid)] = (p2_val, "stage2") if is_s2 else (_to_positive_float(p1), "stage1")


def _fill_missing_areas_by_urls(
    model_cls: Any,
    urls: list[str],
    step: int,
    area_map: dict[str, str],
) -> None:
    missing_urls = [u for u in dict.fromkeys(urls) if u and u not in area_map]
    for i in range(0, len(missing_urls), step):
        chunk = missing_urls[i : i + step]
        rows = model_cls.objects.filter(property_url__in=chunk).values_list(
            "property_url", "prefecture", "city"
        )
        for url, pref, city in rows:
            _record_area_key(area_map, url, pref, city)


def _resolve_teacher_eval_meta(
    eval_ids: list[int],
    urls: list[str],
    chunk_size: int = 500,
) -> tuple[dict[str, str], dict[int, tuple[float | None, str]]]:
    """PropertyEvaluation から area_key マップと最新有効予測価格・ステージをバッチ照合する。"""
    area_map: dict[str, str] = {}
    latest_pred_map: dict[int, tuple[float | None, str]] = {}
    try:
        from package.models.evaluation import PropertyEvaluation

        step = max(1, int(chunk_size))
        _fill_eval_meta_by_ids(PropertyEvaluation, eval_ids, step, area_map, latest_pred_map)
        _fill_missing_areas_by_urls(PropertyEvaluation, urls, step, area_map)
    except Exception as exc:  # noqa: BLE001
        logger.debug("Teacher eval metadata resolution skipped: %s", exc)
    return area_map, latest_pred_map


def load_teacher_feedback_records(
    ptype: str | None = None,
    lookback_days: int = 180,
) -> list[dict[str, Any]]:
    """DB の PickupTeacherFeedback から教師フィードバックレコードを読み込み、最新有効予測価格を付与する。"""
    try:
        from django.utils import timezone
        from package.models.evaluation import PickupTeacherFeedback

        qs = PickupTeacherFeedback.objects.all()
        if lookback_days > 0:
            since = timezone.now() - datetime.timedelta(days=lookback_days)
            qs = qs.filter(updated_at__gte=since)
        if ptype:
            norm_ptype = normalize_ml_property_type(ptype)
            aliases = _ML_PTYPE_ALIASES.get(norm_ptype, (norm_ptype,))
            qs = qs.filter(property_type__in=aliases)
        raw_rows = list(
            qs.values_list(
                "evaluation_id",
                "exported_date",
                "property_type",
                "property_url",
                "asking_price_man",
                "ml_predicted_price_man",
                "teacher_fair_price_man",
                "teacher_verdict",
                "failure_layer",
                "reason_tags",
                "teacher_summary",
                "suggested_rule",
            )
        )
        area_map, latest_map = _resolve_teacher_eval_meta(
            [int(r[0]) for r in raw_rows if r[0] is not None],
            [str(r[3] or "").strip() for r in raw_rows],
        )
        records: list[dict[str, Any]] = []
        for (
            eid, exp_date, pt, url, asking, ml_pred, fair, verdict, layer, tags, summary, rule
        ) in raw_rows:
            latest_pred, latest_stage = latest_map.get(int(eid), (None, "stage1")) if eid is not None else (None, "stage1")
            records.append(
                {
                    "evaluation_id": int(eid) if eid is not None else None,
                    "exported_date": str(exp_date or ""),
                    "property_type": pt,
                    "property_url": url,
                    "asking_price_man": asking,
                    "ml_predicted_price_man": ml_pred,
                    "latest_ml_predicted_price_man": latest_pred,
                    "latest_eval_stage": latest_stage,
                    "teacher_fair_price_man": fair,
                    "teacher_verdict": verdict,
                    "failure_layer": layer,
                    "reason_tags": list(tags or []),
                    "teacher_summary": str(summary or ""),
                    "suggested_rule": str(rule or ""),
                    "area_key": area_map.get(str(url or "").strip(), ""),
                }
            )
        return records
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed to load teacher feedback records (ptype=%s): %s", ptype, exc)
        return []


def compute_feature_schema_hash(feature_cols: Sequence[str] | None) -> str:
    """特徴量列名リストから決定的な16桁SHA-256スキーマハッシュを算出する (Issue #2914)。"""
    if not feature_cols:
        return ""
    payload = "\n".join(str(c) for c in feature_cols).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:16]


def _evaluate_schema_migration_gate(
    ch_mape: float,
    champ_mape: float,
    prev_schema: str,
    ch_schema: str,
    max_ratio: float,
    max_mape: float,
) -> dict[str, Any]:
    """特徴量スキーマ変更時のガード付き移行ゲート判定を行う (Issue #2914)。"""
    mig_max = min(float(max_mape), float(champ_mape) * float(max_ratio))
    promote = ch_mape <= mig_max
    prev_label = prev_schema or "legacy"
    reason = (
        f"promoted_schema_migration ({prev_label}->{ch_schema}, "
        f"challenger MAPE {ch_mape:.2f}% <= migration threshold {mig_max:.2f}%)"
        if promote
        else f"rejected_schema_migration ({prev_label}->{ch_schema}, "
        f"challenger MAPE {ch_mape:.2f}% > migration threshold {mig_max:.2f}%, champion={champ_mape:.2f}%)"
    )
    return {
        "promote": promote,
        "reason": reason,
        "champion_mape": champ_mape,
        "challenger_mape": ch_mape,
        "schema_migrated": True,
    }


def evaluate_champion_challenger(
    ptype: str,
    stage_key: str,
    challenger_metrics: dict[str, Any] | None,
    champion_registry: dict[str, Any] | None,
    max_degradation_ratio: float = 1.02,
    schema_migration_max_ratio: float = 1.35,
    schema_migration_max_mape: float = 60.0,
    force_promote: bool = False,
) -> dict[str, Any]:
    """
    Challenger モデルの OOF MAPE を前日 Champion モデルと比較し、昇格可否を判定する。
    特徴量スキーマ変更（旧ハッシュ未保持含む）時はガード付き移行判定を適用し、同一スキーマ時は厳格な 1.02x 判定を維持する (Issue #2914)。
    """
    ch_mape = _to_positive_float((challenger_metrics or {}).get("oof_mape"))
    if ch_mape is None:
        return {
            "promote": True,
            "reason": "challenger_oof_mape_unavailable",
            "champion_mape": None,
            "challenger_mape": None,
        }

    prev_stage = (
        (champion_registry or {}).get(ptype, {}).get(stage_key, {})
        if isinstance(champion_registry, dict)
        else {}
    )
    champ_mape = _to_positive_float(prev_stage.get("oof_mape") if isinstance(prev_stage, dict) else None)
    force_flag = force_promote or os.getenv("ML_FORCE_PROMOTE_CHAMPION", "").strip().lower() in ("1", "true", "yes")
    if force_flag:
        return {
            "promote": True,
            "reason": "force_promoted",
            "champion_mape": champ_mape,
            "challenger_mape": ch_mape,
        }
    if champ_mape is None:
        return {
            "promote": True,
            "reason": "no_existing_champion",
            "champion_mape": None,
            "challenger_mape": ch_mape,
        }

    ch_schema = str((challenger_metrics or {}).get("feature_schema_hash") or "").strip()
    prev_schema = str(prev_stage.get("feature_schema_hash") or "").strip() if isinstance(prev_stage, dict) else ""
    if ch_schema and ch_schema != prev_schema:
        return _evaluate_schema_migration_gate(
            ch_mape=ch_mape,
            champ_mape=champ_mape,
            prev_schema=prev_schema,
            ch_schema=ch_schema,
            max_ratio=schema_migration_max_ratio,
            max_mape=schema_migration_max_mape,
        )

    allowed_max = champ_mape * max_degradation_ratio
    promote = ch_mape <= allowed_max
    reason = (
        f"promoted (challenger MAPE {ch_mape:.2f}% <= threshold {allowed_max:.2f}%)"
        if promote
        else f"rejected (challenger MAPE {ch_mape:.2f}% > threshold {allowed_max:.2f}%, champion={champ_mape:.2f}%)"
    )
    return {
        "promote": promote,
        "reason": reason,
        "champion_mape": champ_mape,
        "challenger_mape": ch_mape,
    }


def _append_feedback_row(
    error_map: dict[str, float],
    records: list[dict[str, Any]],
    url: Any,
    actual_p: Any,
    pred_p: Any,
    pref: Any,
    city: Any,
) -> None:
    """1 行分の実価格・予測価格から誤差マップと集計レコードへ追記する。"""
    actual = _to_positive_float(actual_p)
    pred = _to_positive_float(pred_p)
    if actual is None or pred is None:
        return
    if url:
        error_map[str(url)] = abs(actual - pred) / actual
    pref_s = str(pref or "").strip()
    city_s = str(city or "").strip()
    area_key = f"{pref_s}_{city_s}" if (pref_s and city_s) else ""
    records.append(
        {
            "property_url": str(url or ""),
            "actual_price": actual,
            "predicted_price": pred,
            "area_key": area_key,
        }
    )


def _load_feedback_from_viewer_active(
    aliases: tuple[str, ...],
    *,
    chunk_size: int = 5000,
) -> tuple[dict[str, float], list[dict[str, Any]]]:
    """ViewerActiveProperty から evaluation_id PK キーセットページングで高速読込する。"""
    from package.models.viewer import ViewerActiveProperty

    error_map: dict[str, float] = {}
    records: list[dict[str, Any]] = []
    last_id = 0
    while True:
        rows = list(
            ViewerActiveProperty.objects.filter(
                evaluation_id__gt=last_id,
                property_type__in=aliases,
                price_man__gt=0,
                predicted_price_man__gt=0,
            )
            .order_by("evaluation_id")
            .values_list(
                "evaluation_id",
                "page_url",
                "price_man",
                "predicted_price_man",
                "prefecture",
                "city",
            )[:chunk_size]
        )
        if not rows:
            break
        for _eid, url, actual_p, pred_p, pref, city in rows:
            _append_feedback_row(error_map, records, url, actual_p, pred_p, pref, city)
        last_id = int(rows[-1][0])
        if len(rows) < chunk_size:
            break
    return error_map, records


def _load_feedback_from_property_evaluation(
    aliases: tuple[str, ...],
    since: datetime.datetime,
    *,
    max_scan: int = 20000,
    chunk_size: int = 2000,
) -> tuple[dict[str, float], list[dict[str, Any]]]:
    """PropertyEvaluation を analyzed_at 有界 ID 取得 + PK チャンクで2段階読込する。"""
    from package.models.evaluation import PropertyEvaluation

    recent_ids = list(
        PropertyEvaluation.objects.filter(analyzed_at__gte=since)
        .order_by("-analyzed_at")
        .values_list("id", flat=True)[:max_scan]
    )
    error_map: dict[str, float] = {}
    records: list[dict[str, Any]] = []
    for i in range(0, len(recent_ids), chunk_size):
        chunk = recent_ids[i : i + chunk_size]
        rows = PropertyEvaluation.objects.filter(
            id__in=chunk,
            property_type__in=aliases,
            price_man__gt=0,
            duplicate_of__isnull=True,
        ).values_list(
            "property_url",
            "price_man",
            "first_stage_predicted_price",
            "second_stage_predicted_price",
            "prefecture",
            "city",
        )
        for url, actual_p, first_p, second_p, pref, city in rows:
            pred_p = second_p if _to_positive_float(second_p) is not None else first_p
            _append_feedback_row(error_map, records, url, actual_p, pred_p, pref, city)
    return error_map, records


def load_previous_evaluation_feedback(
    ptype: str,
    lookback_days: int = 7,
) -> tuple[dict[str, float], list[dict[str, Any]]]:
    """
    ViewerActiveProperty（第一経路・PK チャンク読込）または PropertyEvaluation（空時の有界2段階フォールバック）
    から直近の評価結果を取得し、(url -> relative_error マップ, 誤差集計用レコードリスト) を返す (Issue #2875)。
    DB未接続時やテスト環境では警告ログを出して安全に空結果を返す。
    """
    try:
        from django.utils import timezone

        norm_ptype = normalize_ml_property_type(ptype)
        aliases = _ML_PTYPE_ALIASES.get(norm_ptype, (norm_ptype,))
        try:
            error_map, records = _load_feedback_from_viewer_active(aliases)
            if error_map or records:
                return error_map, records
        except Exception as exc:  # noqa: BLE001
            logger.debug("ViewerActiveProperty feedback load skipped for %s: %s", ptype, exc)

        since = timezone.now() - datetime.timedelta(days=lookback_days)
        return _load_feedback_from_property_evaluation(aliases, since)
    except Exception as e:  # noqa: BLE001
        logger.warning("Skipping previous evaluation feedback load for %s: %s", ptype, e)
        return {}, []
