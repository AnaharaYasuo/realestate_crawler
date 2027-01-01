"""
バルク ML 評価の並列実行オーケストレーター (Issue #716)
"""

import gc
import logging
import os
import sys
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

from django.db import close_old_connections
from package.ml.constants import EVAL_DB_READ_CHUNK_SIZE, EVAL_DB_WRITE_BATCH_SIZE
from package.ml.evaluation.notifications import notify_slack
from package.ml.evaluation.persistence import (
    EVAL_MAP_FIELDS,
    clear_candidate_pool_cache,
    save_chunk,
)
from package.ml.evaluation.record_builder import resolve_company_and_type
from package.ml.evaluation.stage2_inference import (
    run_second_stage_prediction_for_evaluations,
)
from package.ml.evaluation.targets import (
    get_all_property_models,
    iter_unprocessed_chunks,
)
from package.ml.predict import (
    bulk_predict_first_stage,
    bulk_predict_first_stage_with_p10,
)
from package.models.evaluation import PropertyEvaluation
from package.utils.batch_metrics import BatchMetrics
from package.utils.deduplication import clear_real_property_cache

logger = logging.getLogger(__name__)

_DEFAULT_BULK_PREDICT = bulk_predict_first_stage

DEFAULT_CONCURRENCY = 2
DEFAULT_WRITE_BATCH_SIZE = EVAL_DB_WRITE_BATCH_SIZE
DEFAULT_READ_CHUNK_SIZE = EVAL_DB_READ_CHUNK_SIZE


def _save_chunk_with_retry(
    chunk: list[Any],
    predicted_prices: Sequence[int | float],
    existing_eval_map: dict[str, Any],
    company: str,
    property_type: str,
    model_name: str,
    save_kwargs: dict[str, Any],
    max_save_retries: int = 3,
) -> tuple[int, int]:
    """DB瞬断・過負荷（OperationalError/2006/2013）に対する指数バックオフ付きリトライ保存"""
    for save_attempt in range(max_save_retries):
        try:
            return save_chunk(
                chunk,
                [float(p) for p in predicted_prices],
                existing_eval_map,
                company,
                property_type,
                **save_kwargs,
            )
        except Exception as save_err:
            err_str = str(save_err).lower()
            is_db_err = any(k in err_str for k in ("operationalerror", "2006", "2013", "gone away", "lost connection", "lock wait", "deadlock"))
            if is_db_err and save_attempt < max_save_retries - 1:
                wait_sec = 2 ** save_attempt
                logger.warning(
                    "Transient DB error saving chunk for %s (attempt %d/%d): %s. Reconnecting and retrying in %ds...",
                    model_name, save_attempt + 1, max_save_retries, save_err, wait_sec,
                )
                close_old_connections()
                import time
                time.sleep(wait_sec)
            else:
                raise
    return 0, 0


def _run_stage2_for_completed_in_chunk(chunk: list[Any], existing_eval_map: dict[str, Any]) -> None:
    """チャンク内の画像解析完了済み物件をまとめて再取得し、Stage 2 推論を実行する。"""
    completed_url_to_prop: dict[str, Any] = {}
    for prop_obj in chunk:
        p_url = str(getattr(prop_obj, "pageUrl", None) or getattr(prop_obj, "url", None) or "")
        ev = existing_eval_map.get(p_url) if p_url else None
        if p_url and ev is not None and getattr(ev, "analysis_status", None) == "completed":
            completed_url_to_prop[p_url] = prop_obj
    if not completed_url_to_prop:
        return
    completed_evals = list(
        PropertyEvaluation.objects.filter(property_url__in=list(completed_url_to_prop.keys()))
    )
    completed_pairs = [
        (ev, completed_url_to_prop[ev.property_url])
        for ev in completed_evals
        if ev.property_url in completed_url_to_prop
    ]
    run_second_stage_prediction_for_evaluations(completed_pairs, save=True)


def evaluate_single_model(
    model: Any,
    existing_eval_map: dict[str, Any],
    force: bool,
    limit_per_model: int | None,
    batch_size: int = DEFAULT_WRITE_BATCH_SIZE,
    reevaluate_before: Any = None,
    skip_duplicate_check: bool = False,
    chunk_size: int = DEFAULT_READ_CHUNK_SIZE,
) -> tuple[int, int, int, int]:
    """単一モデルの物件群をストリーミング評価（スレッドセーフ）"""
    close_old_connections()
    model_name = model.__name__
    company, property_type = resolve_company_and_type(model_name)
    evaluated_count = 0
    passed_count = 0
    duplicate_count = 0
    total_skipped = 0

    try:
        chunk_iter = iter_unprocessed_chunks(
            model=model,
            existing_eval_map=existing_eval_map,
            force=force,
            limit=limit_per_model,
            chunk_size=chunk_size,
            reevaluate_before=reevaluate_before,
        )
        for chunk, skipped_in_chunk in chunk_iter:
            total_skipped += skipped_in_chunk
            if not chunk:
                continue

            save_kwargs: dict[str, Any] = {"batch_size": batch_size}
            if skip_duplicate_check:
                save_kwargs["skip_duplicate_check"] = skip_duplicate_check
            if bulk_predict_first_stage is _DEFAULT_BULK_PREDICT:
                predicted_prices, p10_prices = bulk_predict_first_stage_with_p10(chunk)
                save_kwargs["p10_prices"] = [float(p) for p in p10_prices]
            else:
                predicted_prices = bulk_predict_first_stage(chunk)

            p_cnt, d_cnt = _save_chunk_with_retry(
                chunk,
                predicted_prices,
                existing_eval_map,
                company,
                property_type,
                model_name,
                save_kwargs,
            )
            _run_stage2_for_completed_in_chunk(chunk, existing_eval_map)

            evaluated_count += len(chunk)
            passed_count += p_cnt
            duplicate_count += d_cnt
            logger.info("Evaluated %d properties for %s...", evaluated_count, model_name)
            sys.stdout.flush()
            gc.collect()
    finally:
        close_old_connections()
        gc.collect()

    return evaluated_count, total_skipped, passed_count, duplicate_count


def _build_slack_and_banner_messages(
    metrics: BatchMetrics,
    passed_total: int,
    duplicate_total: int,
    model_count: int,
    concurrency: int,
    failed_models: list[str],
) -> tuple[str, str]:
    """完了通知用 Slack メッセージおよびバナー文字列の構築"""
    custom_lines = [
        f"• *スクリーニング*: 1次通過(割安候補) {passed_total:,} 件 | 重複除外 {duplicate_total:,} 件",
        f"• *実行環境*: {model_count} モデル | 並行スレッド {concurrency}",
    ]
    if failed_models:
        custom_lines.append(f"⚠️ *評価失敗モデル*: {', '.join(failed_models)}")

    finish_msg = metrics.build_slack_summary(
        title="バルク価格推定完了",
        custom_lines=custom_lines,
        emoji="✅" if not failed_models else "⚠️",
    )
    banner = metrics.build_log_banner(
        title="Bulk ML Evaluation Batch",
        custom_sections=[
            f"• スクリーニング: 1次通過(割安候補) {passed_total:,} 件 | 重複除外 {duplicate_total:,} 件",
            f"• 実行環境    : {model_count} モデル | 並行スレッド {concurrency}",
        ],
    )
    return finish_msg, banner


def _read_positive_int_env(name: str, default: int) -> int:
    """環境変数を正の整数として読み取る（0 以下は ValueError）。"""
    value = int(os.getenv(name, str(default)))
    if value <= 0:
        raise ValueError(f"{name} must be a positive integer, got {value}")
    return value


def _resolve_positive_arg_or_env(explicit: int | None, env_name: str, default: int) -> int:
    val = int(explicit) if explicit is not None else _read_positive_int_env(env_name, default)
    if val <= 0:
        raise ValueError(f"{env_name} / CLI argument must be positive, got {val}")
    return val


def _build_skip_suffix(
    skip_portals: bool,
    skip_uncrawled: bool,
    reevaluate_before: Any,
    skip_duplicate_check: bool,
) -> str:
    parts: list[str] = []
    if skip_portals:
        parts.append(" [ポータル割愛]")
    if skip_uncrawled:
        parts.append(" [未巡回・中堅仲介割愛]")
    if reevaluate_before is not None:
        parts.append(f" [再評価対象: < {reevaluate_before}]")
    if skip_duplicate_check:
        parts.append(" [重複判定スキップ]")
    return "".join(parts)


def _try_notify_progress(model_name: str, cnt: int, skp: int, evaluated_count: int, active: bool) -> bool:
    if cnt <= 0 or not active:
        return active
    try:
        notify_slack(f"📊 【価格推定進捗】 {model_name}: 評価 {cnt} 件 (スキップ: {skp} 件) | 累計 {evaluated_count} 件完了")
        return True
    except (RuntimeError, OSError) as se:
        logger.warning("Per-model progress Slack notification failed: %s", se)
        return False


def _load_existing_eval_map(ptype: str, companies: list[str]) -> dict[str, Any]:
    """2GiB RAM 制約下の OOM 防止のため、物件種別・対象会社単位で既存評価マップを分割ロードする (Issue #1872)"""
    qs = PropertyEvaluation.objects.filter(property_type=ptype)
    if companies:
        qs = qs.filter(company__in=companies)
    return {e.property_url: e for e in qs.only(*EVAL_MAP_FIELDS)}


def run_bulk_evaluation(
    force: bool = False,
    limit_per_model: int | None = None,
    skip_portals: bool = False,
    skip_uncrawled: bool = False,
    reevaluate_before: Any = None,
    skip_duplicate_check: bool = False,
    concurrency: int | None = None,
    batch_size: int | None = None,
) -> None:
    """全モデルの未評価物件を一括価格推定・投資評価"""
    clear_real_property_cache()
    clear_candidate_pool_cache()
    concurrency = _resolve_positive_arg_or_env(concurrency, "BULK_EVAL_CONCURRENCY", DEFAULT_CONCURRENCY)
    batch_size = _resolve_positive_arg_or_env(batch_size, "BULK_EVAL_BATCH_SIZE", DEFAULT_WRITE_BATCH_SIZE)
    chunk_size = _read_positive_int_env("BULK_EVAL_CHUNK_SIZE", DEFAULT_READ_CHUNK_SIZE)
    logger.info(
        "🚀 Starting Bulk ML Evaluation Batch (Parallel Threads=%d, Write Batch Size=%d, Read Chunk Size=%d, force=%s, limit=%s, skip_portals=%s, skip_uncrawled=%s, reevaluate_before=%s, skip_duplicate_check=%s)...",
        concurrency, batch_size, chunk_size, force, limit_per_model, skip_portals, skip_uncrawled, reevaluate_before, skip_duplicate_check,
    )
    metrics = BatchMetrics(job_name="Bulk ML Evaluation")

    model_getter = globals().get("get_all_property_models", get_all_property_models)
    models = model_getter(skip_portals=skip_portals, skip_uncrawled=skip_uncrawled)
    slack_notifier = globals().get("notify_slack", notify_slack)
    single_evaluator = globals().get("evaluate_single_model", evaluate_single_model)

    if not models:
        logger.error("❌ No property models found for evaluation.")
        slack_notifier("⚠️ 【バルク価格推定エラー】 評価対象の物件モデルが0件でした。処理を中断します。")
        sys.exit(1)

    skip_suffix = _build_skip_suffix(skip_portals, skip_uncrawled, reevaluate_before, skip_duplicate_check)
    slack_notifier(
        f"🚀 【バルク価格推定開始】 未評価物件の一括価格予測および投資シミュレーション評価を開始します "
        f"(並行スレッド: {concurrency}, 全 {len(models)} モデル{skip_suffix})..."
    )

    evaluated_count, skipped_count, passed_total, duplicate_total = 0, 0, 0, 0
    failed_models: list[str] = []
    slack_progress_active = True

    # 2GiB RAM 制約下の OOM 防止のため、物件種別ごとにグループ化して処理し、
    # 種別切替時に既存評価マップ・モデルキャッシュ・重複照合キャッシュを解放 (Issue #1872)
    from package.ml.inference.model_registry import get_default_registry

    models_by_ptype: dict[str, list[Any]] = {}
    for m in models:
        _, ptype = resolve_company_and_type(m.__name__)
        models_by_ptype.setdefault(ptype, []).append(m)

    for ptype, ptype_models in models_by_ptype.items():
        ptype_companies = sorted({resolve_company_and_type(m.__name__)[0] for m in ptype_models})
        existing_eval_map = _load_existing_eval_map(ptype, ptype_companies)
        with ThreadPoolExecutor(max_workers=concurrency) as executor:
            future_to_model = {
                executor.submit(
                    single_evaluator, m, existing_eval_map, force, limit_per_model, batch_size, reevaluate_before, skip_duplicate_check, chunk_size
                ): m
                for m in ptype_models
            }
            for future in as_completed(future_to_model):
                m = future_to_model[future]
                try:
                    cnt, skp, p_cnt, d_cnt = future.result()
                    evaluated_count += cnt
                    skipped_count += skp
                    passed_total += p_cnt
                    duplicate_total += d_cnt
                    metrics.record_processed(cnt)
                    metrics.record_skipped(skp)
                    slack_progress_active = _try_notify_progress(
                        m.__name__, cnt, skp, evaluated_count, slack_progress_active
                    )
                except Exception:
                    failed_models.append(m.__name__)
                    metrics.record_failed(1)
                    logger.exception("Failed evaluating %s", m.__name__)
        existing_eval_map.clear()
        del existing_eval_map
        get_default_registry().clear_models()
        clear_real_property_cache()
        clear_candidate_pool_cache()
        gc.collect()

    metrics.total_count = evaluated_count + skipped_count
    metrics.finish()

    finish_msg, banner = _build_slack_and_banner_messages(
        metrics, passed_total, duplicate_total, len(models), concurrency, failed_models
    )
    notify_slack(finish_msg)
    logger.info("\n%s", banner)

    if failed_models:
        logger.error("❌ Bulk ML Evaluation failed on models: %s", failed_models)
        sys.exit(1)

    clear_real_property_cache()
    clear_candidate_pool_cache()
    logger.info("✅ Bulk ML Evaluation Finished! Evaluated: %d, Skipped (Already done): %d", evaluated_count, skipped_count)
    sys.stdout.flush()
