"""
意味的ズレベクトル (TreeSHAP 12ドメイン意味軸 × Gemini Embedding 差分ベクトル) による
継続評価・クラスタリング・前回比比較・k-NN 近傍検索モジュール (Issue #2940).

固定カテゴリ（4層/5択）では表現できない複合要因や未知の失敗パターンを、
- 軸付き意味ズレベクトル `axis_vector` (12 次元・符号付き・無料)
- 意味差密埋め込みベクトル `sem_vector` (768 次元・L2 正規化差分・Gemini Embedding)
の二重連続ベクトル Δ_i = (Δ_axis, Δ_sem) として保持・追跡する。
"""

from __future__ import annotations

import datetime
import hashlib
import logging
import math
import os
import re
import time
from collections.abc import Sequence
from typing import Any

import joblib
import numpy as np

logger = logging.getLogger(__name__)

RESIDUAL_VECTOR_ARTIFACT_NAME = "teacher_residual_vectors.joblib"
DEFAULT_EMBEDDING_MODEL = "gemini-embedding-001"
DEFAULT_EMBEDDING_DIM = 768
MAX_ABS_LOG_RESIDUAL = 2.5

SEMANTIC_RESIDUAL_AXES: tuple[str, ...] = (
    "location_anchor",
    "station_access",
    "scale_area",
    "age_earthquake",
    "structure_units",
    "legal_rights",
    "fixed_cost_hoa",
    "macro_demand",
    "land_shape_hazard",
    "visual_condition",
    "yield_cashflow",
    "input_integrity",
)

_AXIS_INDEX: dict[str, int] = {name: i for i, name in enumerate(SEMANTIC_RESIDUAL_AXES)}
_NUM_AXES = len(SEMANTIC_RESIDUAL_AXES)

# 特徴量名サブストリング -> 12 意味軸（上から順に優先判定）
_FEATURE_AXIS_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("visual_condition", ("img_", "interior_score", "layout_score", "maintenance_score", "water_leak", "clutter")),
    ("fixed_cost_hoa", ("kanrihi", "syuzen", "hoa", "land_rent", "fixed_cost")),
    ("legal_rights", ("leasehold", "saikenchiku", "shigaika", "kenchiku_joken", "rights_ratio", "special_sale", "psychological", "negative_special", "sublease", "urbanization")),
    ("yield_cashflow", ("income_approach", "dcf_", "annual_rent", "occupancy", "gross_yield", "net_yield", "dscr")),
    ("macro_demand", ("pop_", "future_", "income", "macro_", "induction", "cagr", "momentum", "elderly", "working_age", "single_household", "low_demand")),
    ("land_shape_hazard", ("plot_", "maguchi", "road_", "setback", "corner", "double_sided", "sunlight", "south_facing", "dem_", "elev", "slope", "flood", "landslide", "tsunami", "liquefaction", "red_zone", "retaining_wall", "shape_", "kagechi", "chimoku", "bouka", "private_road", "cul_de_sac", "chisei")),
    ("station_access", ("walk_min", "station_", "passenger_volume", "bus_")),
    ("age_earthquake", ("chikunen", "taishin", "depreciation", "lifespan", "vintage", "furuya", "demolition")),
    ("structure_units", ("kouzou", "rc_or_src", "is_wood", "total_units", "area_per_unit", "terrace", "townhouse", "rentou", "itto_building", "self_managed", "owner_change", "company_tier", "major_company", "room_count", "ldk", "studio", "floor_")),
    ("scale_area", ("tochi_menseki", "building_area", "potential_floor_area", "max_building", "max_floor", "youseki", "kenpei", "volume_", "lot_to_building", "land_to_building", "scale_", "area")),
    ("input_integrity", ("is_missing", "is_legacy", "is_chikunen_unknown", "non_conforming", "contradiction")),
)

_TAG_TO_AXIS: dict[str, tuple[str, float]] = {
    "ml_too_high": ("location_anchor", 0.6),
    "underpriced_model": ("location_anchor", 0.6),
    "strong_location": ("location_anchor", 0.8),
    "weak_area": ("macro_demand", 1.0),
    "high_vacancy_area": ("macro_demand", 1.0),
    "poor_exit_liquidity": ("macro_demand", 0.85),
    "far_from_station": ("station_access", 1.0),
    "bus_access": ("station_access", 1.0),
    "small_area": ("scale_area", 1.0),
    "old_earthquake": ("age_earthquake", 1.0),
    "aged_wood_structure": ("age_earthquake", 0.9),
    "low_units": ("structure_units", 1.0),
    "terrace_house": ("structure_units", 1.0),
    "self_managed": ("structure_units", 0.9),
    "owner_change": ("structure_units", 0.8),
    "leasehold": ("legal_rights", 1.0),
    "non_rebuildable": ("legal_rights", 1.0),
    "setback_or_private_road": ("legal_rights", 0.9),
    "sublease": ("legal_rights", 0.8),
    "high_fixed_cost": ("fixed_cost_hoa", 1.0),
    "narrow_road": ("land_shape_hazard", 0.9),
    "retaining_wall": ("land_shape_hazard", 1.0),
    "hazard_risk": ("land_shape_hazard", 1.0),
    "flagpole_land": ("land_shape_hazard", 1.0),
    "visual_deterioration": ("visual_condition", 1.0),
    "poor_exterior": ("visual_condition", 1.0),
    "low_net_yield": ("yield_cashflow", 1.0),
    "high_cf_quality": ("yield_cashflow", 0.8),
    "good_bargain": ("location_anchor", 0.7),
    "data_parse_error": ("input_integrity", 1.2),
}

_SUMMARY_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("input_integrity", ("誤パース", "誤抽出", "抽出漏れ", "未検知", "データ誤り", "混入", "異常値", "欠損")),
    ("legal_rights", ("借地", "定期借地", "再建築不可", "市街化調整", "共有持分", "心理的瑕疵", "告知事項", "サブリース", "地代")),
    ("fixed_cost_hoa", ("管理費", "修繕積立", "固定費", "ランニングコスト")),
    ("structure_units", ("テラスハウス", "連棟", "長屋", "自主管理", "総戸数", "戸数", "オーナーチェンジ", "木造", "s造")),
    ("station_access", ("バス便", "徒歩", "駅距離", "乗降", "過疎駅")),
    ("age_earthquake", ("旧耐震", "築古", "築年", "耐震", "古家")),
    ("macro_demand", ("人口減少", "人口減", "郊外", "過疎", "空室", "流動性", "出口", "需要")),
    ("land_shape_hazard", ("擁壁", "旗竿", "狭小", "接道", "ハザード", "浸水", "崖", "セットバック", "私道")),
    ("visual_condition", ("写真", "内装", "劣化", "雨漏り", "傾き", "外観", "リフォーム")),
    ("yield_cashflow", ("実質利回り", "利回り", "dscr", "cf", "キャッシュフロー", "積算")),
    ("scale_area", ("狭小面積", "専有面積", "コンパクト", "面積")),
)

_LAYER_AXIS_HINTS: dict[str, tuple[tuple[str, float], ...]] = {
    "PARSER": (("input_integrity", 0.9),),
    "FILTER": (("yield_cashflow", 0.35), ("macro_demand", 0.35)),
    "ML_OVERESTIMATE": (("location_anchor", 0.6),),
    "QUALITATIVE_RISK": (("visual_condition", 0.45), ("macro_demand", 0.35)),
}


def _to_pos_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        parsed = float(str(val).replace(",", "").strip())
    except (TypeError, ValueError):
        return None
    return parsed if (math.isfinite(parsed) and parsed > 0.0) else None


def _l2_normalize(vec: np.ndarray) -> np.ndarray:
    arr = np.asarray(vec, dtype=np.float64)
    norm = float(np.linalg.norm(arr))
    if not math.isfinite(norm) or norm <= 1e-12:
        return np.zeros_like(arr, dtype=np.float64)
    return arr / norm


def _normalize_tags(raw_tags: Any) -> list[str]:
    if not raw_tags:
        return []
    if isinstance(raw_tags, str):
        tokens = [t.strip().lower().replace(" ", "_") for t in raw_tags.replace("、", ",").split(",")]
        return [t for t in tokens if t]
    return [str(t).strip().lower().replace(" ", "_") for t in raw_tags if str(t).strip()]


def map_feature_to_semantic_axis(feature_name: str) -> str:
    """ML 特徴量名を 12 ドメイン意味軸のいずれかへ写像する。"""
    lname = str(feature_name or "").strip().lower()
    if not lname:
        return "location_anchor"
    for axis, patterns in _FEATURE_AXIS_RULES:
        if any(pat in lname for pat in patterns):
            return axis
    return "location_anchor"


def aggregate_shap_to_axis_vector(
    feature_names: Sequence[str],
    shap_values: Sequence[float],
) -> np.ndarray:
    """TreeSHAP 寄与値（バイアス項を除外可）を 12 ドメイン意味軸ベクトルへ集約する。"""
    vec = np.zeros(_NUM_AXES, dtype=np.float64)
    limit = min(len(feature_names), len(shap_values))
    for i in range(limit):
        val = float(shap_values[i])
        if not math.isfinite(val):
            continue
        axis = map_feature_to_semantic_axis(feature_names[i])
        vec[_AXIS_INDEX[axis]] += val
    return vec


def _add_keyword_weights(weights: np.ndarray, summary_text: str) -> None:
    lowered = str(summary_text or "").lower()
    if not lowered:
        return
    for axis, kws in _SUMMARY_KEYWORDS:
        if any(kw in lowered for kw in kws):
            weights[_AXIS_INDEX[axis]] += 0.45


def compute_teacher_reason_axis_weights(
    reason_tags: Any,
    *,
    failure_layer: str = "",
    teacher_summary: str = "",
    is_stage2_completed: bool = False,
) -> np.ndarray:
    """教師のマルチタグ・主因レイヤー・要約文から 12 意味軸への連続配分（合計 1.0）を算出する。"""
    weights = np.zeros(_NUM_AXES, dtype=np.float64)
    tags = _normalize_tags(reason_tags)
    for tag in tags:
        mapped = _TAG_TO_AXIS.get(tag)
        if mapped is not None:
            weights[_AXIS_INDEX[mapped[0]]] += mapped[1]

    _add_keyword_weights(weights, teacher_summary)

    layer_upper = str(failure_layer or "").strip().upper()
    for axis, boost in _LAYER_AXIS_HINTS.get(layer_upper, ()):
        weights[_AXIS_INDEX[axis]] += boost

    if is_stage2_completed:
        # Stage 2 画像解析済みの場合は未観測による視覚ペナルティ比重を抑える
        weights[_AXIS_INDEX["visual_condition"]] *= 0.6

    total = float(weights.sum())
    if total <= 1e-12:
        weights[_AXIS_INDEX["location_anchor"]] = 1.0
        return weights
    return weights / total


def compute_clean_ml_weight(
    axis_shares: Sequence[float] | np.ndarray,
    *,
    failure_layer: str = "",
    reason_tags: Sequence[str] | str = (),
    is_stage2_completed: bool = False,
) -> float:
    """入力破損・未解析視覚要因の割合に応じて滑らかに減衰する連続クリーン重み [0.05, 1.0] を返す。"""
    shares = np.asarray(axis_shares, dtype=np.float64)
    if len(shares) != _NUM_AXES:
        shares = np.zeros(_NUM_AXES, dtype=np.float64)
    total = float(np.sum(np.abs(shares)))
    norm_shares = np.abs(shares) / total if total > 1e-12 else np.zeros(_NUM_AXES, dtype=np.float64)

    integrity_share = float(norm_shares[_AXIS_INDEX["input_integrity"]])
    visual_share = float(norm_shares[_AXIS_INDEX["visual_condition"]])
    layer_upper = str(failure_layer or "").strip().upper()
    tags = set(_normalize_tags(reason_tags))

    penalty = 0.72 * integrity_share
    if not is_stage2_completed:
        penalty += 0.45 * visual_share
    if layer_upper == "PARSER":
        penalty = max(penalty, 0.75)
    if "data_parse_error" in tags:
        penalty = max(penalty, 0.70)

    return round(float(np.clip(1.0 - penalty, 0.05, 1.0)), 4)


def format_top_axes(axis_vec: Sequence[float] | np.ndarray, top_k: int = 3) -> str:
    """符号付き意味ズレベクトルの上位寄与軸を短い可読文字列へ整形する。"""
    arr = np.asarray(axis_vec, dtype=np.float64)
    ranked = sorted(
        ((SEMANTIC_RESIDUAL_AXES[i], float(arr[i])) for i in range(min(_NUM_AXES, len(arr)))),
        key=lambda x: abs(x[1]),
        reverse=True,
    )
    parts = [f"{name}({val:+.2f})" for name, val in ranked[:top_k] if abs(val) >= 0.01]
    return ", ".join(parts) if parts else "balanced(0.00)"


def _blend_axis_shares(
    teacher_shares: np.ndarray,
    model_axis_contrib: Sequence[float] | np.ndarray | None,
) -> np.ndarray:
    if model_axis_contrib is None:
        return teacher_shares
    m_abs = np.abs(np.asarray(model_axis_contrib, dtype=np.float64))
    if len(m_abs) != _NUM_AXES:
        return teacher_shares
    m_sum = float(m_abs.sum())
    if m_sum <= 1e-12:
        return teacher_shares
    blended = 0.65 * teacher_shares + 0.35 * (m_abs / m_sum)
    b_sum = float(blended.sum())
    return blended / b_sum if b_sum > 1e-12 else teacher_shares


def compute_semantic_residual_record(
    rec: dict[str, Any],
    *,
    model_axis_contrib: Sequence[float] | np.ndarray | None = None,
) -> dict[str, Any]:
    """1 件の教師レコードと最新予測価格から符号付き 12 軸意味的ズレベクトルを算出する。"""
    pred = _to_pos_float(rec.get("latest_ml_predicted_price_man")) or _to_pos_float(
        rec.get("ml_predicted_price_man")
    )
    fair = _to_pos_float(rec.get("teacher_fair_price_man"))
    stage = str(rec.get("latest_eval_stage") or "stage1").strip().lower()
    is_stage2 = stage == "stage2"

    if pred is not None and fair is not None:
        raw_log = math.log(pred / fair)
        log_res = float(np.clip(raw_log, -MAX_ABS_LOG_RESIDUAL, MAX_ABS_LOG_RESIDUAL))
        gap_pct = round((pred - fair) / fair * 100.0, 1)
    else:
        log_res = 0.0
        gap_pct = None

    teacher_shares = compute_teacher_reason_axis_weights(
        rec.get("reason_tags"),
        failure_layer=str(rec.get("failure_layer") or ""),
        teacher_summary=str(rec.get("teacher_summary") or ""),
        is_stage2_completed=is_stage2,
    )
    blended_shares = _blend_axis_shares(teacher_shares, model_axis_contrib)
    axis_vector = blended_shares * log_res
    clean_weight = compute_clean_ml_weight(
        teacher_shares,
        failure_layer=str(rec.get("failure_layer") or ""),
        reason_tags=rec.get("reason_tags") or (),
        is_stage2_completed=is_stage2,
    )
    top_model_axes = format_top_axes(model_axis_contrib, top_k=3) if model_axis_contrib is not None else ""
    model_text = build_model_view_text(rec, top_model_axes=top_model_axes)
    teacher_text = build_teacher_view_text(rec)
    emb_key = hashlib.sha256(f"{model_text}\n{teacher_text}".encode()).hexdigest()[:16]

    return {
        "evaluation_id": int(rec["evaluation_id"]),
        "property_type": str(rec.get("property_type") or ""),
        "property_url": str(rec.get("property_url") or ""),
        "latest_eval_stage": stage,
        "latest_ml_predicted_price_man": pred,
        "teacher_fair_price_man": fair,
        "log_residual": round(log_res, 4),
        "gap_vs_teacher_pct": gap_pct,
        "axis_vector": axis_vector,
        "top_axes_text": format_top_axes(axis_vector, top_k=3),
        "clean_ml_weight": clean_weight,
        "model_view_text": model_text,
        "teacher_view_text": teacher_text,
        "embedding_cache_key": emb_key,
    }


def build_model_view_text(rec: dict[str, Any], top_model_axes: str = "") -> str:
    """モデル側の見立て（種別・予測価格・売出価格・ステージ・TreeSHAP 上位要因）を短文化する。"""
    ptype = str(rec.get("property_type") or "unknown")
    ask = _to_pos_float(rec.get("asking_price_man"))
    pred = _to_pos_float(rec.get("latest_ml_predicted_price_man")) or _to_pos_float(
        rec.get("ml_predicted_price_man")
    )
    stage = str(rec.get("latest_eval_stage") or "stage1")
    parts = [
        f"model_view type={ptype}",
        f"stage={stage}",
        f"asking={round(ask)}man" if ask else "asking=NA",
        f"predicted={round(pred)}man" if pred else "predicted=NA",
    ]
    if top_model_axes:
        parts.append(f"shap_top={top_model_axes}")
    return " | ".join(parts)


def build_teacher_view_text(rec: dict[str, Any]) -> str:
    """教師側の見立て（妥当価格・判定・複合タグ・要約・提案ルール）を短文化する。"""
    fair = _to_pos_float(rec.get("teacher_fair_price_man"))
    verdict = str(rec.get("teacher_verdict") or "")
    layer = str(rec.get("failure_layer") or "")
    tags = ",".join(_normalize_tags(rec.get("reason_tags")))
    summary = str(rec.get("teacher_summary") or "").strip()[:200]
    rule = str(rec.get("suggested_rule") or "").strip()[:140]
    parts = [
        f"teacher_view verdict={verdict}",
        f"fair={round(fair)}man" if fair else "fair=NA",
        f"layer={layer}",
    ]
    if tags:
        parts.append(f"tags={tags}")
    if summary:
        parts.append(f"summary={summary}")
    if rule:
        parts.append(f"rule={rule}")
    return " | ".join(parts)


def _parse_retry_delay_sec(exc_text: str) -> float | None:
    """429 RESOURCE_EXHAUSTED エラー文から retryDelay / retry in Xs を安全に抽出する。"""
    for pattern in (r"retryDelay[^0-9]{1,8}(\d+(?:\.\d+)?)s", r"retry in (\d+(?:\.\d+)?)s"):
        match = re.search(pattern, exc_text)
        if match:
            try:
                delay = float(match.group(1))
                return min(75.0, max(1.0, delay + 1.5))
            except ValueError:
                return None
    return None


def _embed_batch_with_retry(
    client: Any,
    texts: list[str],
    model: str,
    output_dim: int,
    max_attempts: int = 4,
) -> list[np.ndarray]:
    from google.genai import types

    config = types.EmbedContentConfig(
        output_dimensionality=output_dim,
        task_type="SEMANTIC_SIMILARITY",
    )
    for attempt in range(max_attempts):
        try:
            resp = client.models.embed_content(model=model, contents=texts, config=config)
            return [_l2_normalize(np.asarray(e.values, dtype=np.float64)) for e in resp.embeddings]
        except Exception as exc:
            exc_text = str(exc)
            is_retryable = "429" in exc_text or "RESOURCE_EXHAUSTED" in exc_text or "503" in exc_text
            if not is_retryable or attempt >= max_attempts - 1:
                raise
            wait_sec = _parse_retry_delay_sec(exc_text) or (2.0 * (2**attempt))
            logger.info("Gemini embedding retry %d/%d after %.1fs", attempt + 1, max_attempts, wait_sec)
            time.sleep(wait_sec)
    return []


def _populate_missing_diff_cache(
    missing_idx: list[int],
    model_texts: Sequence[str],
    teacher_texts: Sequence[str],
    keys: list[str],
    cache: dict[str, np.ndarray],
    *,
    api_key: str | None,
    model: str,
    output_dim: int,
    batch_size: int,
    max_new_items: int | None = None,
    batch_interval_sec: float = 0.0,
) -> int:
    resolved_key = api_key if api_key is not None else os.environ.get("GEMINI_API_KEY", "").strip()
    if not resolved_key:
        logger.info("GEMINI_API_KEY not set; skipping semantic diff embeddings.")
        return 0
    target_idx = (
        missing_idx[:max_new_items]
        if (max_new_items is not None and max_new_items > 0)
        else missing_idx
    )
    embedded_now = 0
    try:
        from google import genai

        client = genai.Client(api_key=resolved_key)
        step = max(1, min(batch_size, 45))
        for start in range(0, len(target_idx), step):
            if start > 0 and batch_interval_sec > 0.0:
                logger.info("Pacing Gemini embeddings: sleeping %.1fs before next chunk", batch_interval_sec)
                time.sleep(batch_interval_sec)
            chunk_idx = target_idx[start : start + step]
            e_models = _embed_batch_with_retry(client, [model_texts[i] for i in chunk_idx], model, output_dim)
            e_teachers = _embed_batch_with_retry(client, [teacher_texts[i] for i in chunk_idx], model, output_dim)
            for idx, em, et in zip(chunk_idx, e_models, e_teachers):
                cache[keys[idx]] = _l2_normalize(em - et).astype(np.float32)
                embedded_now += 1
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Semantic diff embedding interrupted after %d new items (partial cache kept): %s",
            embedded_now,
            exc,
        )
    return embedded_now


def compute_semantic_diff_embeddings(
    model_texts: Sequence[str],
    teacher_texts: Sequence[str],
    residuals: Sequence[float],
    *,
    api_key: str | None = None,
    model: str = DEFAULT_EMBEDDING_MODEL,
    output_dim: int = DEFAULT_EMBEDDING_DIM,
    batch_size: int = 45,
    cache_keys: Sequence[str] | None = None,
    existing_unit_diff_cache: dict[str, np.ndarray] | None = None,
    max_new_items: int | None = None,
    batch_interval_sec: float = 62.0,
) -> tuple[np.ndarray | None, dict[str, np.ndarray]]:
    """
    gemini-embedding-001 (768次元・手動L2正規化) で Δ_sem = L2Norm(e_model - e_teacher) * |r_i| を算出する。
    高残差優先・45件/62秒ペーシング・部分キャッシュ保持を行い、キャッシュ0件時のみ None へフォールバックする。
    """
    n = min(len(model_texts), len(teacher_texts), len(residuals))
    cache = dict(existing_unit_diff_cache or {})
    if n == 0:
        return np.zeros((0, output_dim), dtype=np.float32), cache

    keys = (
        list(cache_keys[:n])
        if cache_keys is not None and len(cache_keys) >= n
        else [hashlib.sha256(f"{model_texts[i]}\n{teacher_texts[i]}".encode()).hexdigest()[:16] for i in range(n)]
    )
    missing_idx = [i for i in range(n) if keys[i] not in cache]
    if missing_idx:
        missing_idx.sort(key=lambda i: -abs(float(residuals[i])))
        _populate_missing_diff_cache(
            missing_idx,
            model_texts,
            teacher_texts,
            keys,
            cache,
            api_key=api_key,
            model=model,
            output_dim=output_dim,
            batch_size=batch_size,
            max_new_items=max_new_items,
            batch_interval_sec=batch_interval_sec,
        )

    if not any(keys[i] in cache for i in range(n)):
        return None, cache

    out = np.zeros((n, output_dim), dtype=np.float32)
    for i in range(n):
        vec = cache.get(keys[i])
        if vec is not None and len(vec) == output_dim:
            out[i] = vec.astype(np.float32) * abs(float(residuals[i]))
    return out, cache


def _combine_normalized_vectors(
    axis_vectors: np.ndarray,
    sem_vectors: np.ndarray | None,
) -> np.ndarray:
    n = len(axis_vectors)
    axis_norm = np.vstack([_l2_normalize(axis_vectors[i]) for i in range(n)]) if n else np.zeros((0, _NUM_AXES))
    if sem_vectors is None or len(sem_vectors) != n:
        return axis_norm
    sem_norm = np.vstack([_l2_normalize(sem_vectors[i]) for i in range(n)]) if n else np.zeros((0, sem_vectors.shape[1]))
    return np.hstack([0.55 * axis_norm, 0.45 * sem_norm])


def _assign_greedy_cosine_clusters(
    order: list[int],
    unit_vecs: np.ndarray,
    sim_threshold: float,
) -> list[list[int]]:
    clusters: list[list[int]] = []
    centroids: list[np.ndarray] = []
    for idx in order:
        vec = unit_vecs[idx]
        best_cid = -1
        best_sim = sim_threshold
        for cid, cent in enumerate(centroids):
            sim = float(np.dot(vec, cent))
            if sim >= best_sim:
                best_sim = sim
                best_cid = cid
        if best_cid < 0:
            clusters.append([idx])
            centroids.append(_l2_normalize(vec))
        else:
            clusters[best_cid].append(idx)
            count = len(clusters[best_cid])
            centroids[best_cid] = _l2_normalize(((count - 1) * centroids[best_cid] + vec) / count)
    return clusters


def _build_cluster_summary(
    cid: int,
    member_indices: list[int],
    items: Sequence[dict[str, Any]],
    axis_vectors: np.ndarray,
) -> tuple[dict[str, Any], str]:
    sub_axes = axis_vectors[member_indices]
    mean_axis = np.mean(sub_axes, axis=0)
    top_idx = int(np.argmax(np.abs(mean_axis)))
    dom_axis = SEMANTIC_RESIDUAL_AXES[top_idx]
    direction = "over" if mean_axis[top_idx] >= 0 else "under"
    label = f"C{cid:02d}:{dom_axis}_{direction}"
    energy = float(sum(abs(float(items[i].get("log_residual") or 0.0)) for i in member_indices))
    gaps = [float(items[i]["gap_vs_teacher_pct"]) for i in member_indices if items[i].get("gap_vs_teacher_pct") is not None]
    weights = [float(items[i].get("clean_ml_weight") or 1.0) for i in member_indices]
    rep = items[member_indices[0]]
    summary = {
        "cluster_label": label,
        "dominant_axis": dom_axis,
        "direction": direction,
        "count": len(member_indices),
        "residual_energy": round(energy, 3),
        "mean_gap_pct": round(float(np.mean(gaps)), 1) if gaps else 0.0,
        "mean_clean_weight": round(float(np.mean(weights)), 3),
        "top_axes_text": format_top_axes(mean_axis, top_k=3),
        "sample_eval_ids": [int(items[i]["evaluation_id"]) for i in member_indices[:5]],
        "representative_summary": str(rep.get("teacher_view_text") or "")[:160],
    }
    return summary, label


def cluster_semantic_residuals(
    items: Sequence[dict[str, Any]],
    axis_vectors: np.ndarray,
    *,
    sem_vectors: np.ndarray | None = None,
    min_abs_log_residual: float = 0.15,
    sim_threshold: float = 0.68,
) -> tuple[list[dict[str, Any]], dict[int, str]]:
    """
    顕著な残差物件を正規化ベクトル空間で決定的コサイン・セントロイドクラスタリングし、
    残差エネルギー Σ|r_i| 降順のクラスタ一覧と {evaluation_id: cluster_label} を返す。
    """
    eligible = [
        i
        for i, item in enumerate(items)
        if abs(float(item.get("log_residual") or 0.0)) >= min_abs_log_residual
    ]
    if not eligible:
        return [], {}

    eligible.sort(
        key=lambda i: (-abs(float(items[i].get("log_residual") or 0.0)), int(items[i]["evaluation_id"]))
    )
    combined = _combine_normalized_vectors(axis_vectors, sem_vectors)
    unit_combined = np.vstack([_l2_normalize(combined[i]) for i in range(len(items))])
    raw_clusters = _assign_greedy_cosine_clusters(eligible, unit_combined, sim_threshold)

    provisional: list[tuple[float, list[int]]] = [
        (
            float(sum(abs(float(items[i].get("log_residual") or 0.0)) for i in mem)),
            mem,
        )
        for mem in raw_clusters
    ]
    provisional.sort(key=lambda x: (-x[0], -len(x[1]), int(items[x[1][0]]["evaluation_id"])))

    summaries: list[dict[str, Any]] = []
    eval_to_label: dict[int, str] = {}
    for cid, (_energy, mem) in enumerate(provisional, start=1):
        summary, label = _build_cluster_summary(cid, mem, items, axis_vectors)
        summaries.append(summary)
        for i in mem:
            eval_to_label[int(items[i]["evaluation_id"])] = label
    return summaries, eval_to_label


def summarize_axis_residuals(axis_vectors: np.ndarray) -> dict[str, dict[str, float]]:
    """12 ドメイン意味軸ごとの残差エネルギー・件数・平均絶対値・平均符号付き値を集計する。"""
    arr = np.asarray(axis_vectors, dtype=np.float64)
    if arr.ndim != 2 or arr.shape[1] != _NUM_AXES:
        arr = np.zeros((0, _NUM_AXES), dtype=np.float64)
    result: dict[str, dict[str, float]] = {}
    for j, name in enumerate(SEMANTIC_RESIDUAL_AXES):
        col = arr[:, j] if len(arr) else np.zeros(0, dtype=np.float64)
        active = col[np.abs(col) >= 0.01]
        result[name] = {
            "count": float(len(active)),
            "energy": round(float(np.sum(np.abs(col))), 3) if len(col) else 0.0,
            "mean_abs": round(float(np.mean(np.abs(active))), 4) if len(active) else 0.0,
            "mean_signed": round(float(np.mean(active)), 4) if len(active) else 0.0,
        }
    return result


def compare_axis_snapshots(
    prev_axes: dict[str, dict[str, float]] | None,
    curr_axes: dict[str, dict[str, float]],
    *,
    delta_threshold: float = 0.05,
) -> list[dict[str, Any]]:
    """前回 vs 今回の 12 意味軸残差エネルギーを比較し、IMPROVED / REGRESSED / STABLE を判定する。"""
    prev_map = prev_axes or {}
    rows: list[dict[str, Any]] = []
    for axis in SEMANTIC_RESIDUAL_AXES:
        curr = curr_axes.get(axis, {"count": 0.0, "energy": 0.0, "mean_abs": 0.0, "mean_signed": 0.0})
        prev = prev_map.get(axis)
        curr_e = float(curr.get("energy", 0.0))
        prev_e = float(prev.get("energy", curr_e)) if isinstance(prev, dict) else curr_e
        delta = round(curr_e - prev_e, 3)
        if prev is None:
            status = "BASELINE"
        elif delta <= -delta_threshold:
            status = "IMPROVED"
        elif delta >= delta_threshold:
            status = "REGRESSED"
        else:
            status = "STABLE"
        rows.append(
            {
                "axis": axis,
                "count": int(curr.get("count", 0)),
                "prev_energy": round(prev_e, 3),
                "curr_energy": round(curr_e, 3),
                "delta_energy": delta,
                "mean_signed": float(curr.get("mean_signed", 0.0)),
                "status": status,
            }
        )
    rows.sort(key=lambda r: -r["curr_energy"])
    return rows


def query_similar_residual_neighbors(
    query_axis_vec: Sequence[float] | np.ndarray,
    stored_axis_vecs: np.ndarray,
    stored_meta: Sequence[dict[str, Any]],
    *,
    query_sem_vec: Sequence[float] | np.ndarray | None = None,
    stored_sem_vecs: np.ndarray | None = None,
    top_k: int = 3,
    min_similarity: float = 0.55,
) -> list[dict[str, Any]]:
    """過去のズレベクトル空間からコサイン近傍 Top-k を検索する（動的 Few-Shot / 局所慎重化用）。"""
    n = min(len(stored_axis_vecs), len(stored_meta))
    if n == 0 or top_k <= 0:
        return []

    use_sem = (
        query_sem_vec is not None
        and stored_sem_vecs is not None
        and len(stored_sem_vecs) >= n
    )
    q_axis = _l2_normalize(np.asarray(query_axis_vec, dtype=np.float64))
    q_vec = (
        np.concatenate([0.55 * q_axis, 0.45 * _l2_normalize(np.asarray(query_sem_vec, dtype=np.float64))])
        if use_sem
        else q_axis
    )
    q_norm = _l2_normalize(q_vec)
    if float(np.linalg.norm(q_norm)) <= 1e-12:
        return []

    s_matrix = (
        _combine_normalized_vectors(stored_axis_vecs[:n], stored_sem_vecs[:n])
        if use_sem
        else _combine_normalized_vectors(stored_axis_vecs[:n], None)
    )
    hits: list[dict[str, Any]] = []
    for i in range(n):
        row_vec = _l2_normalize(s_matrix[i])
        sim = float(np.dot(q_norm, row_vec))
        if sim >= min_similarity:
            hits.append({"similarity": round(sim, 4), **dict(stored_meta[i])})
    hits.sort(key=lambda h: -h["similarity"])
    return hits[:top_k]


def save_residual_vector_artifact(model_dir: str, artifact: dict[str, Any]) -> str:
    """教師残差ベクトルアーティファクトを `model_dir/teacher_residual_vectors.joblib` へ保存する。"""
    os.makedirs(model_dir, exist_ok=True)
    path = os.path.join(model_dir, RESIDUAL_VECTOR_ARTIFACT_NAME)
    payload = dict(artifact)
    payload.setdefault("updated_at_utc", datetime.datetime.now(datetime.UTC).isoformat())
    payload.setdefault("axes", list(SEMANTIC_RESIDUAL_AXES))
    joblib.dump(payload, path)
    return path


def load_residual_vector_artifact(model_dir: str) -> dict[str, Any]:
    """教師残差ベクトルアーティファクトを安全に読み込む（未存在・破損時は空 dict）。"""
    path = os.path.join(model_dir, RESIDUAL_VECTOR_ARTIFACT_NAME)
    if not os.path.exists(path):
        return {}
    try:
        data = joblib.load(path)
        return dict(data) if isinstance(data, dict) else {}
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed to load residual vector artifact %s: %s", path, exc)
        return {}
