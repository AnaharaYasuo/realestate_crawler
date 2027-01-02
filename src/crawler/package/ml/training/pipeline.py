"""
機械学習パイプライン実行オーケストレータモジュール (Issue #715, #1151)
"""

import contextlib
import ctypes
import gc
import logging
import os
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import pandas as pd
from package.ml.constants import PROPERTY_TYPES
from package.ml.features import FEATURE_SETS
from package.ml.training.artifacts import (
    load_existing_metadata_dict,
    save_metadata,
    save_stage_models,
    sync_daily_feedback_metadata_from_storage,
    sync_existing_metadata_from_storage,
    upload_models_to_storage,
)
from package.ml.training.cleaning import clean_training_data
from package.ml.training.daily_feedback import (
    append_daily_error_history,
    apply_error_feedback_weights,
    build_teacher_hard_negative_error_map,
    compute_daily_error_summary,
    compute_feature_schema_hash,
    compute_residual_bias_table,
    compute_teacher_price_bias_table,
    detect_error_drift,
    evaluate_champion_challenger,
    load_previous_evaluation_feedback,
    load_teacher_feedback_records,
)
from package.ml.training.data_loader import (
    collect_model_classes_by_type,
    get_evaluation_and_duplicate_caches,
    stream_training_feature_chunks,
)
from package.ml.training.dummy_data import generate_dummy_data
from package.ml.training.ensemble import train_and_compare
from package.ml.training.market_master import (
    build_market_master_from_models,
)
from package.ml.training.sample_weights import calculate_time_decay_weights
from package.utils.batch_metrics import BatchMetrics, format_batch_duration
from package.utils.newrelic_helper import _read_cpu_metrics, _read_host_memory_fallback


@contextlib.contextmanager
def _suppress_ondemand_open_geo() -> Iterator[None]:
    """学習バッチ特徴量抽出中のオンデマンド外部 GSI HTTP 呼び出しを遮断し学習/推論整合性を保つ (Issue #2911)。"""
    prev = os.environ.get("ALLOW_ONDEMAND_OPEN_GEO")
    os.environ["ALLOW_ONDEMAND_OPEN_GEO"] = "0"
    try:
        yield
    finally:
        if prev is None:
            os.environ.pop("ALLOW_ONDEMAND_OPEN_GEO", None)
        else:
            os.environ["ALLOW_ONDEMAND_OPEN_GEO"] = prev


def _trim_process_memory() -> None:
    """GC 実行後に Linux glibc の malloc_trim(0) で空きヒープを OS へ返却する (Issue #1871)"""
    gc.collect()
    try:
        libc = ctypes.CDLL("libc.so.6")
        libc.malloc_trim(0)
    except (OSError, AttributeError):
        pass

logger = logging.getLogger(__name__)

DEFAULT_MAX_TRAINING_ITEMS = 25000


def _downcast_chunk_columns(df: pd.DataFrame) -> pd.DataFrame:
    """単一チャンクの数値列を float32 / downcasted int に圧縮"""
    for col in df.columns:
        if pd.api.types.is_float_dtype(df[col]):
            df[col] = df[col].astype("float32")
        elif pd.api.types.is_integer_dtype(df[col]):
            df[col] = pd.to_numeric(df[col], downcast="integer")
    return df


def _build_compact_dataframe(chunk_stream: Any) -> pd.DataFrame:
    """
    特徴量チャンクを逐次 DataFrame 化し、低精度型へ圧縮してメモリ常駐量を最小化 (Issue #1517)
    """
    dfs: list[pd.DataFrame] = []
    for chunk in chunk_stream:
        if chunk:
            dfs.append(_downcast_chunk_columns(pd.DataFrame(chunk)))
            del chunk

    if not dfs:
        return pd.DataFrame()

    full_df = pd.concat(dfs, ignore_index=True)
    del dfs
    gc.collect()

    for col in full_df.columns:
        if pd.api.types.is_object_dtype(full_df[col]) and col not in ("pageUrl", "url"):
            try:
                if full_df[col].nunique() < len(full_df) * 0.5:
                    full_df[col] = full_df[col].astype("category")
            except Exception as e:  # noqa: BLE001
                logger.debug("Skipped category downcast for column %s: %s", col, e)

    return full_df


def _chunk_single_items(first_item: Any, iterator: Any) -> Any:
    """単一要素イテレータを1000件チャンクのジェネレータに変換"""
    current_chunk = [first_item]
    for item in iterator:
        current_chunk.append(item)
        if len(current_chunk) >= 1000:
            yield current_chunk
            current_chunk = []
    if current_chunk:
        yield current_chunk


def _resolve_from_list(features_list: list[Any]) -> pd.DataFrame:
    """リスト入力からメモリ効率の良い DataFrame を解決"""
    if not features_list:
        return pd.DataFrame()
    if isinstance(features_list[0], list):
        return _build_compact_dataframe(features_list)
    return _downcast_chunk_columns(pd.DataFrame(features_list))


def _resolve_input_dataframe(features_iterator: Any) -> pd.DataFrame:
    """イテレータまたはリストからメモリ効率の良い DataFrame を解決"""
    if isinstance(features_iterator, list):
        return _resolve_from_list(features_iterator)

    if not hasattr(features_iterator, "__iter__"):
        return pd.DataFrame()

    sample = next(features_iterator, None)
    if sample is None:
        return pd.DataFrame()

    if isinstance(sample, list):
        def _rest_chunks():
            yield sample
            yield from features_iterator
        return _build_compact_dataframe(_rest_chunks())

    return _build_compact_dataframe(_chunk_single_items(sample, features_iterator))


def _extract_urls_for_feedback(df: pd.DataFrame) -> Any:
    """DataFrame から前日誤差フィードバック照合用の URL 配列を抽出する。"""
    if "pageUrl" in df.columns:
        return df["pageUrl"].values
    if "url" in df.columns:
        return df["url"].values
    return [""] * len(df)


def _promote_or_reject_stage(
    ptype: str,
    stage_key: str,
    ensemble: Any,
    all_ensemble_weights: dict[str, Any],
    all_smearing_factors: dict[str, Any],
    all_location_encoders: dict[str, Any] | None,
    all_p10_conformal: dict[str, Any] | None,
    champion_metrics: dict[str, Any] | None,
    updated_champion_metrics: dict[str, Any] | None,
    feature_cols: list[str] | None = None,
) -> bool:
    """Champion/Challenger ゲート判定を行い、昇格時のみメタデータを更新する。"""
    challenger: dict[str, Any] = {
        "oof_mape": getattr(ensemble, "oof_mape", None),
        "oof_mdape": getattr(ensemble, "oof_mdape", None),
    }
    if feature_cols:
        challenger["feature_schema_hash"] = compute_feature_schema_hash(feature_cols)
        challenger["feature_count"] = len(feature_cols)
    gate = evaluate_champion_challenger(ptype, stage_key, challenger, champion_metrics)
    if not gate["promote"]:
        logger.warning("[%s][%s] Champion/Challenger gate rejected update: %s", ptype, stage_key, gate["reason"])
        return False

    all_ensemble_weights.setdefault(ptype, {})[stage_key] = ensemble.weights
    all_smearing_factors.setdefault(ptype, {})[stage_key] = ensemble.smearing_factor
    if all_location_encoders is not None:
        all_location_encoders.setdefault(ptype, {})[stage_key] = ensemble.location_encoder
    if all_p10_conformal is not None:
        all_p10_conformal.setdefault(ptype, {})[stage_key] = ensemble.p10_conformal_offset
    if updated_champion_metrics is not None and challenger["oof_mape"] is not None:
        updated_champion_metrics.setdefault(ptype, {})[stage_key] = challenger
    return True


def _collect_daily_feedback_for_ptype(
    ptype: str,
    existing_error_history: dict[str, Any],
    all_residual_bias: dict[str, Any],
    all_teacher_bias: dict[str, Any] | None = None,
    teacher_records_out: list[dict[str, Any]] | None = None,
) -> dict[str, float]:
    """種別の前日評価結果および教師フィードバックを読み込み、誤差履歴・ドリフト監視・残差/教師バイアス補正テーブルを更新する。"""
    error_feedback_map, feedback_records = load_previous_evaluation_feedback(ptype)
    merged_error_map = dict(error_feedback_map)
    if feedback_records:
        err_summary = compute_daily_error_summary(feedback_records, ptype=ptype)
        drift_res = detect_error_drift(err_summary, existing_error_history.get(ptype))
        if drift_res["is_drifted"]:
            logger.warning("[%s] Daily error drift detected: %s", ptype, "; ".join(drift_res["reasons"]))
        append_daily_error_history(existing_error_history, ptype, err_summary)
        all_residual_bias[ptype] = compute_residual_bias_table(feedback_records)

    teacher_records = load_teacher_feedback_records(ptype=ptype)
    if teacher_records:
        if teacher_records_out is not None:
            teacher_records_out.extend(teacher_records)
        teacher_hn_map = build_teacher_hard_negative_error_map(teacher_records)
        for url, err_val in teacher_hn_map.items():
            if err_val > merged_error_map.get(url, 0.0):
                merged_error_map[url] = err_val
        if all_teacher_bias is not None:
            all_teacher_bias.update(
                compute_teacher_price_bias_table(
                    teacher_records,
                    normalize_ptype=True,
                    use_time_decay=True,
                    use_clean_ml_weight=True,
                )
            )
    return merged_error_map


def _update_teacher_bias_from_oof(
    df: pd.DataFrame,
    first_ensemble: Any,
    teacher_records: list[dict[str, Any]] | None,
    all_teacher_bias: dict[str, Any] | None,
    min_samples: int = 5,
) -> int:
    """新モデルの未ダンピング生 OOF 予測と教師妥当価格を照合し、非振動のバイアス補正を更新する (Issue #2940)。"""
    oof_preds = getattr(first_ensemble, "oof_pred_prices", None)
    if oof_preds is None or not teacher_records or all_teacher_bias is None:
        return 0
    urls = list(_extract_urls_for_feedback(df))
    if len(urls) != len(oof_preds):
        return 0
    oof_by_url: dict[str, float] = {}
    for url, pred_val in zip(urls, oof_preds):
        u = str(url or "").strip()
        if u and pred_val is not None and float(pred_val) > 0.0:
            oof_by_url[u] = float(pred_val)

    enriched: list[dict[str, Any]] = []
    matched = 0
    for rec in teacher_records:
        u = str(rec.get("property_url") or "").strip()
        raw_oof = oof_by_url.get(u)
        if raw_oof is not None:
            matched += 1
            enriched.append({**rec, "raw_oof_predicted_price_man": raw_oof})
        else:
            enriched.append(dict(rec))

    if matched >= min_samples:
        all_teacher_bias.update(
            compute_teacher_price_bias_table(
                enriched,
                normalize_ptype=True,
                use_time_decay=True,
                use_clean_ml_weight=True,
            )
        )
    if hasattr(first_ensemble, "oof_pred_prices"):
        first_ensemble.oof_pred_prices = None
    return matched


@dataclass
class DailyFeedbackContext:
    """日次・教師フィードバック学習コンテキスト (Issue #2940 / Sonar S107 準拠)。"""

    error_feedback_map: dict[str, float] | None = None
    teacher_records: list[dict[str, Any]] | None = None
    all_teacher_bias: dict[str, Any] | None = None


def train_property_type(
    ptype: str,
    features_iterator: Any,
    feature_sets: dict[str, Any],
    model_dir: str,
    all_ensemble_weights: dict[str, Any],
    all_smearing_factors: dict[str, Any],
    allow_dummy_fallback: bool | None = None,
    all_location_encoders: dict[str, Any] | None = None,
    all_p10_conformal: dict[str, Any] | None = None,
    on_stream_consumed: Any = None,
    champion_metrics: dict[str, Any] | None = None,
    updated_champion_metrics: dict[str, Any] | None = None,
    feedback_context: DailyFeedbackContext | None = None,
) -> dict[str, Any]:
    """単一種別のデータクレンジング、一次/二次アンサンブル学習、モデル保存を実行"""
    error_feedback_map = feedback_context.error_feedback_map if feedback_context else None
    teacher_records = feedback_context.teacher_records if feedback_context else None
    all_teacher_bias = feedback_context.all_teacher_bias if feedback_context else None
    ptype_start = time.perf_counter()
    mem_start_bytes, _, _ = _read_host_memory_fallback()
    mem_start_mb = round(mem_start_bytes / (1024 * 1024), 1)

    df = _resolve_input_dataframe(features_iterator)
    if callable(on_stream_consumed):
        on_stream_consumed()
    initial_count = len(df)

    logger.info("\n=========================================")
    logger.info(
        "Training models for Property Type: %s (records: %d, start RSS: %.1f MB)",
        ptype,
        initial_count,
        mem_start_mb,
    )
    logger.info("=========================================")
    sys.stdout.flush()
    used_dummy = False
    if len(df) < 10:
        allow_fallback = (
            allow_dummy_fallback
            if allow_dummy_fallback is not None
            else os.environ.get("ALLOW_DUMMY_DATA", "").lower() in ("1", "true", "yes")
        )
        if not allow_fallback:
            raise RuntimeError(
                f"Insufficient real training data for property type '{ptype}' (found {len(df)} records). "
                "Dummy data generation is disallowed in production mode."
            )
        logger.info(
            "Not enough real data for %s in DB (%d records). Generating dummy data (fallback allowed).",
            ptype,
            len(df),
        )
        df = generate_dummy_data(ptype)
        used_dummy = True

    before_clean = len(df)
    df = clean_training_data(df, ptype)
    after_clean = len(df)
    outliers_count = before_clean - after_clean

    dates = df["input_date"].values if "input_date" in df.columns else [None] * len(df)
    prices_man = df["price"].values if "price" in df.columns else None
    sample_weights = calculate_time_decay_weights(dates, prices_man=prices_man)
    if error_feedback_map:
        urls = _extract_urls_for_feedback(df)
        sample_weights = apply_error_feedback_weights(sample_weights, urls, error_feedback_map)

    # 一次モデルの訓練と Champion/Challenger ゲート判定
    first_cols = feature_sets[ptype]["first"]
    first_ensemble = train_and_compare(
        df,
        first_cols,
        f"{ptype} - First Stage (No Image)",
        sample_weight=sample_weights,
    )
    first_promoted = _promote_or_reject_stage(
        ptype,
        "first",
        first_ensemble,
        all_ensemble_weights,
        all_smearing_factors,
        all_location_encoders,
        all_p10_conformal,
        champion_metrics,
        updated_champion_metrics,
        feature_cols=first_cols,
    )
    if first_promoted:
        save_stage_models(first_ensemble, model_dir, ptype, "first")
    _update_teacher_bias_from_oof(df, first_ensemble, teacher_records, all_teacher_bias)
    del first_ensemble
    _trim_process_memory()

    # 二次モデルの訓練と Champion/Challenger ゲート判定
    second_cols = feature_sets[ptype]["second"]
    second_ensemble = train_and_compare(
        df,
        second_cols,
        f"{ptype} - Second Stage (With Image)",
        sample_weight=sample_weights,
    )
    # 二次モデル学習完了後は df / sample_weights を即時解放し、2GiB RAM 環境での joblib.dump 時ピークを抑える (Issue #1853)
    del df, sample_weights
    _trim_process_memory()
    second_promoted = _promote_or_reject_stage(
        ptype,
        "second",
        second_ensemble,
        all_ensemble_weights,
        all_smearing_factors,
        all_location_encoders,
        all_p10_conformal,
        champion_metrics,
        updated_champion_metrics,
        feature_cols=second_cols,
    )
    if second_promoted:
        save_stage_models(second_ensemble, model_dir, ptype, "second")

    duration = time.perf_counter() - ptype_start
    mem_end_bytes, _, _ = _read_host_memory_fallback()
    mem_end_mb = round(mem_end_bytes / (1024 * 1024), 1)
    cpu_metrics = _read_cpu_metrics() or {}
    proc_cpu_pct = cpu_metrics.get("cpuPercent", 0.0)
    sys_cpu_pct = cpu_metrics.get("systemCpuPercent", 0.0)

    summary = {
        "ptype": ptype,
        "input_count": initial_count,
        "valid_count": after_clean,
        "outliers_count": outliers_count,
        "duration_sec": duration,
        "used_dummy": used_dummy,
        "mem_start_mb": mem_start_mb,
        "mem_end_mb": mem_end_mb,
        "proc_cpu_pct": proc_cpu_pct,
        "sys_cpu_pct": sys_cpu_pct,
        "first_promoted": first_promoted,
        "second_promoted": second_promoted,
    }
    logger.info(
        "[%s] Completed in %s (Valid: %d, Filtered: %d, Dummy: %s, RSS: %.1f MB -> %.1f MB, CPU: %.1f%%)",
        ptype,
        format_batch_duration(duration),
        after_clean,
        outliers_count,
        used_dummy,
        mem_start_mb,
        mem_end_mb,
        proc_cpu_pct,
    )
    sys.stdout.flush()
    del second_ensemble
    _trim_process_memory()
    return summary


def resolve_target_property_types(raw_types: list[str] | str | None) -> list[str]:
    """CLI引数、環境変数、または既定値から対象種別リストを解決"""
    if raw_types is not None:
        if isinstance(raw_types, str):
            parts = [t.strip().lower() for t in raw_types.split(",") if t.strip()]
        else:
            parts = []
            for item in raw_types:
                parts.extend([t.strip().lower() for t in item.split(",") if t.strip()])
        valid = [t for t in parts if t in PROPERTY_TYPES]
        if valid:
            return valid

    env_val = os.environ.get("ML_TRAIN_PROPERTY_TYPES", "").strip().lower()
    if env_val:
        parts = [t.strip() for t in env_val.split(",") if t.strip()]
        valid = [t for t in parts if t in PROPERTY_TYPES]
        if valid:
            return valid

    return list(PROPERTY_TYPES)


def run_training(
    target_property_types: list[str] | str | None = None,
    allow_dummy_fallback: bool | None = None,
) -> None:
    """指定物件種別のストリーミング学習、メタデータ保存、GCSアップロードを実行 (Issue #1482)"""
    types_to_train = resolve_target_property_types(target_property_types)
    logger.info("Target property types for ML training: %s", types_to_train)

    eval_map, duplicate_urls = get_evaluation_and_duplicate_caches(
        property_types=types_to_train
    )
    models_by_type = collect_model_classes_by_type()

    # 軽量 values_list 走査により取引事例比較マスタを事前構築
    mkt_master = build_market_master_from_models(models_by_type, duplicate_urls)

    model_dir = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "models"
    )
    os.makedirs(model_dir, exist_ok=True)

    sync_daily_feedback_metadata_from_storage(model_dir)
    existing_champion_metrics = load_existing_metadata_dict(model_dir, "champion_metrics.joblib")
    existing_error_history = load_existing_metadata_dict(model_dir, "daily_error_history.joblib")

    metrics = BatchMetrics("ML Model Training")
    all_ensemble_weights: dict[str, Any] = {}
    all_smearing_factors: dict[str, Any] = {}
    all_location_encoders: dict[str, Any] = {}
    all_p10_conformal: dict[str, Any] = {}
    updated_champion_metrics: dict[str, Any] = {}
    all_residual_bias: dict[str, Any] = {}
    all_teacher_bias: dict[str, Any] = {}
    ptype_summaries = []
    any_dummy_used = False
    max_items = int(
        os.environ.get("ML_MAX_TRAINING_ITEMS", str(DEFAULT_MAX_TRAINING_ITEMS))
    )

    def _release_eval_caches() -> None:
        """最終種別のデータ読み込み完了後、学習ピーク前に不要キャッシュを解放 (Issue #1871)"""
        if isinstance(eval_map, dict):
            eval_map.clear()
        if isinstance(duplicate_urls, (set, dict)):
            duplicate_urls.clear()
        _trim_process_memory()

    with _suppress_ondemand_open_geo():
        for idx, ptype in enumerate(types_to_train):
            ptype_teacher_records: list[dict[str, Any]] = []
            error_feedback_map = _collect_daily_feedback_for_ptype(
                ptype,
                existing_error_history,
                all_residual_bias,
                all_teacher_bias=all_teacher_bias,
                teacher_records_out=ptype_teacher_records,
            )

            logger.info("[%s] Streaming and extracting training features (max_items=%d)...", ptype, max_items)
            stream = stream_training_feature_chunks(
                ptype,
                models_by_type,
                eval_map,
                duplicate_urls,
                mkt_master,
                max_items=max_items,
            )
            is_last_type = idx == len(types_to_train) - 1
            summary = train_property_type(
                ptype,
                stream,
                FEATURE_SETS,
                model_dir,
                all_ensemble_weights,
                all_smearing_factors,
                allow_dummy_fallback=allow_dummy_fallback,
                all_location_encoders=all_location_encoders,
                all_p10_conformal=all_p10_conformal,
                on_stream_consumed=_release_eval_caches if is_last_type else None,
                champion_metrics=existing_champion_metrics,
                updated_champion_metrics=updated_champion_metrics,
                feedback_context=DailyFeedbackContext(
                    error_feedback_map=error_feedback_map,
                    teacher_records=ptype_teacher_records,
                    all_teacher_bias=all_teacher_bias,
                ),
            )
            if summary.get("used_dummy"):
                any_dummy_used = True
            ptype_summaries.append(summary)
            metrics.record_processed(summary.get("valid_count", 0))
            del stream
            gc.collect()

    sync_existing_metadata_from_storage(model_dir)
    save_metadata(
        model_dir,
        all_ensemble_weights,
        all_smearing_factors,
        mkt_master,
        location_encoders=all_location_encoders,
        p10_conformal=all_p10_conformal,
        champion_metrics=updated_champion_metrics or None,
        residual_bias_corrections=all_residual_bias or None,
        daily_error_history=existing_error_history or None,
        teacher_price_bias_corrections=all_teacher_bias or None,
    )

    if any_dummy_used:
        logger.warning("Models trained with dummy fallback data. Skipping GCS upload.")
    else:
        upload_models_to_storage(model_dir)

    metrics.finish()
    custom_sections = [
        f"• {s['ptype'].upper():<10}: 有効 {s['valid_count']:,} 件 | 除外 {s['outliers_count']:,} 件 | RSS: {s.get('mem_start_mb', 0.0):.1f}MB->{s.get('mem_end_mb', 0.0):.1f}MB | CPU: {s.get('proc_cpu_pct', 0.0):.1f}% | 時間: {format_batch_duration(s['duration_sec'])}"
        for s in ptype_summaries
    ]
    logger.info(
        "\n%s",
        metrics.build_log_banner(
            title="ML Model Re-Training Batch", custom_sections=custom_sections
        ),
    )
    logger.info(
        "\nMachine learning training pipeline completed successfully for all property types!"
    )
