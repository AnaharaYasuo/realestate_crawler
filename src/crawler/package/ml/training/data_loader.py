"""
機械学習用ストリーミングデータローダーモジュール (Issue #715)
"""

import logging
import time
from collections.abc import Callable, Iterator
from typing import Any, TypeVar

import numpy as np
from django.apps import apps
from django.db import (
    InterfaceError,
    OperationalError,
    close_old_connections,
    connection,
)
from package.ml.constants import COMPANIES
from package.ml.features import build_features_batch
from package.ml.features.image_features import (
    STAGE2_IMAGE_EVAL_DB_COLUMNS,
    STAGE2_IMAGE_FULL_FEATURES,
    extract_stage2_image_features,
    has_observed_stage2_image_analysis,
)
from package.models.evaluation import PropertyEvaluation
from package.utils.converter import parse_price

logger = logging.getLogger(__name__)

_T = TypeVar("_T")


def _execute_with_db_retry(
    fn: Callable[[], _T],
    *,
    label: str = "db_query",
    max_retries: int = 3,
    base_delay: float = 2.0,
) -> _T:
    """DB 一時切断 (OperationalError 2013/2006 等) 時に接続をリセットして指数バックオフ再試行する (Issue #2702)。"""
    last_exc: Exception | None = None
    for attempt in range(max_retries):
        try:
            return fn()
        except (OperationalError, InterfaceError) as exc:
            last_exc = exc
            logger.warning(
                "[ML DataLoader] Transient DB error during %s (attempt %d/%d): %s",
                label,
                attempt + 1,
                max_retries,
                exc,
            )
            try:
                close_old_connections()
                connection.close()
            except Exception as close_exc:  # noqa: BLE001
                logger.debug("Ignoring connection close error during retry: %s", close_exc)
            if attempt + 1 < max_retries:
                time.sleep(base_delay * (2**attempt))
    if last_exc is not None:
        raise last_exc
    raise RuntimeError(f"Unexpected retry termination for {label}")


EVAL_CACHE_CHUNK_SIZE = 50_000
_INVALID_HEAL_STATUSES = frozenset({"detected", "heal_requested", "ready_for_recrawl", "source_data_invalid"})


def _fetch_eval_cache_chunk(
    property_types: list[str] | None,
    last_pk: int,
    chunk_size: int = EVAL_CACHE_CHUNK_SIZE,
) -> list[tuple[Any, ...]]:
    """PK キーセットページネーションで PropertyEvaluation の評価・除外情報をチャンク取得する (Issue #2722)。"""
    base_qs = PropertyEvaluation.objects.filter(pk__gt=last_pk)
    if property_types:
        base_qs = base_qs.filter(property_type__in=property_types)
    return list(
        base_qs.order_by("pk").values_list(
            "pk",
            "property_url",
            "interior_score",
            "layout_score",
            "duplicate_of_id",
            "needs_parser_fix",
            "needs_recrawl",
            "data_quality_issue",
            "heal_status",
            *STAGE2_IMAGE_EVAL_DB_COLUMNS,
            "analysis_status",
        )[:chunk_size]
    )


def _is_invalid_eval_row(
    needs_parser_fix: Any,
    needs_recrawl: Any,
    data_quality_issue: Any,
    heal_status: Any,
) -> bool:
    return bool(
        needs_parser_fix
        or needs_recrawl
        or (data_quality_issue or "") != ""
        or heal_status in _INVALID_HEAL_STATUSES
    )


def _build_stage2_eval_cache_entry(
    row: tuple[Any, ...],
    img_col_count: int,
    nan_image_features: dict[str, float],
) -> tuple[float, float, dict[str, float]]:
    int_score, lay_score = row[2], row[3]
    int_val = float(int_score) if int_score is not None else float("nan")
    lay_val = float(lay_score) if lay_score is not None else float("nan")
    img_raw = dict(zip(STAGE2_IMAGE_EVAL_DB_COLUMNS, row[9 : 9 + img_col_count]))
    analysis_status = row[9 + img_col_count] if len(row) > 9 + img_col_count else None
    if has_observed_stage2_image_analysis(analysis_status, img_raw.get("visual_extended_attributes")):
        return (int_val, lay_val, extract_stage2_image_features(image_analysis=img_raw))
    return (int_val, lay_val, dict(nan_image_features))


def _accumulate_eval_cache_rows(
    rows: list[tuple[Any, ...]],
    eval_map: dict[str, tuple[Any, ...]],
    duplicate_urls: set[str],
    invalid_urls: set[str],
) -> int:
    last_pk = 0
    img_col_count = len(STAGE2_IMAGE_EVAL_DB_COLUMNS)
    nan_image_features = {col: float("nan") for col in STAGE2_IMAGE_FULL_FEATURES}
    for row in rows:
        last_pk = row[0]
        prop_url = row[1]
        if not prop_url:
            continue
        if len(row) >= 9 + img_col_count:
            eval_map[prop_url] = _build_stage2_eval_cache_entry(row, img_col_count, nan_image_features)
        else:
            int_val = float(row[2]) if row[2] is not None else float("nan")
            lay_val = float(row[3]) if row[3] is not None else float("nan")
            eval_map[prop_url] = (int_val, lay_val)
        if row[4] is not None:
            duplicate_urls.add(prop_url)
        if _is_invalid_eval_row(row[5], row[6], row[7], row[8]):
            invalid_urls.add(prop_url)
    return last_pk


def get_evaluation_and_duplicate_caches(
    property_types: list[str] | None = None,
) -> tuple[dict[str, tuple[float, float]], set[str]]:
    """PropertyEvaluation から PK チャンク単一走査で軽量に評価・重複・異常 URL をロード (Issue #2722)"""
    logger.info("Caching property evaluations and exclusions (property_types=%s)...", property_types or "all")
    eval_map: dict[str, tuple[float, float]] = {}
    duplicate_urls: set[str] = set()
    invalid_urls: set[str] = set()

    last_pk = 0
    while True:
        def _fetch_next(lp: int = last_pk) -> list[tuple[Any, ...]]:
            return _fetch_eval_cache_chunk(property_types, lp)

        rows = _execute_with_db_retry(
            _fetch_next,
            label=f"get_eval_cache_chunk(pk>{last_pk})",
        )
        if not rows:
            break
        last_pk = _accumulate_eval_cache_rows(rows, eval_map, duplicate_urls, invalid_urls)
        if len(rows) < EVAL_CACHE_CHUNK_SIZE:
            break

    excluded_urls = duplicate_urls | invalid_urls
    logger.info(
        "Cached %d evaluations; found %d excluded properties (%d duplicates, %d invalid/anomalies).",
        len(eval_map),
        len(excluded_urls),
        len(duplicate_urls),
        len(invalid_urls),
    )
    return eval_map, excluded_urls


def collect_model_classes_by_type() -> dict[str, list[tuple[str, Any]]]:
    """各社×種別の Django モデルクラス群を収集"""
    app_config = apps.get_app_config("package")
    models_by_type: dict[str, list[tuple[str, Any]]] = {
        "mansion": [],
        "kodate": [],
        "apartment": [],
        "tochi": [],
    }
    for model in app_config.get_models():
        model_name = model.__name__.lower()
        matched_company = next((c for c in COMPANIES if model_name.startswith(c)), None)
        if not matched_company:
            continue
        suffix = model_name[len(matched_company):]
        matched = False
        for ptype in ["mansion", "apartment", "tochi", "kodate"]:
            if ptype in suffix:
                models_by_type[ptype].append((matched_company, model))
                matched = True
                break
        if not matched and ("investment" in suffix or "building" in suffix):
            # 汎用 *Investment / *InvestmentBuilding モデル（Reguide, Odakyu, Smtrc, Sumai1, Sumirin, Kenbiya 等）
            # MizuhoInvestment は区分所有主体であるため mansion、それ以外は一棟収益（apartment）へ統合 (Issue #1343)
            target_ptype = "mansion" if matched_company == "mizuho" else "apartment"
            models_by_type[target_ptype].append((matched_company, model))
    return models_by_type


def normalize_training_price_man(price_num: Any, price_str: Any = None) -> float:
    """
    モデルの price / priceStr を万円単位の float に正規化 (Issue #1282)
    - priceStr が存在する場合は parse_price で円単位に変換して / 10000.0
    - priceStr がない場合: 500,000 以上は円単位とみなして / 10000.0、それ未満は万円単位
    """
    if not price_num:
        return 0.0
    try:
        val = float(price_num)
    except (ValueError, TypeError):
        return 0.0
    if val <= 0:
        return 0.0

    if price_str:
        p_from_str = parse_price(str(price_str))
        if p_from_str and p_from_str > 0:
            return float(p_from_str) / 10000.0

    if val >= 500_000.0:
        return val / 10000.0
    return val


def _collect_records_from_single_model(
    model: Any,
    company: str,
    duplicate_urls: set[str],
) -> list[tuple[Any, str, int, float, str]]:
    """単一モデルから values_list でレコードを抽出"""
    model_name = getattr(model, "__name__", "unknown")

    def _query_rows() -> list[Any]:
        return list(model.objects.order_by("pk").values_list("pk", "price", "pageUrl", "priceStr"))

    rows = _execute_with_db_retry(_query_rows, label=f"collect_records:{model_name}")
    records: list[tuple[Any, str, int, float, str]] = []
    for row in rows:
        pk = row[0]
        price = row[1] if len(row) > 1 else None
        page_url = row[2] if len(row) > 2 else ""
        price_str = row[3] if len(row) > 3 else None
        if not price or price <= 0:
            continue
        if page_url in duplicate_urls:
            continue
        price_man = normalize_training_price_man(price, price_str)
        if price_man <= 0:
            continue
        records.append((model, company, pk, price_man, page_url or ""))
    return records


def _collect_lightweight_records_for_ptype(
    models_list: list[tuple[str, Any]],
    duplicate_urls: set[str],
) -> list[tuple[Any, str, int, float, str]]:
    """ORM インスタンスを生成せず、values_list で (model, company, pk, price_man, page_url) を収集"""
    records: list[tuple[Any, str, int, float, str]] = []
    for company, model in models_list:
        try:
            records.extend(_collect_records_from_single_model(model, company, duplicate_urls))
        except Exception as e:  # noqa: BLE001
            logger.warning("Could not query model %s: %s", getattr(model, "__name__", "unknown"), e)
    return records


def _process_model_chunk(
    model: Any,
    pks: list[int],
    pk_map: dict[int, tuple[str, int, float, str]],
    ptype: str,
    eval_map: dict[str, tuple[float, float]],
    mkt_master: dict[tuple[str, str, str, int], float],
) -> list[dict[str, Any]]:
    """単一モデルのチャンクから特徴量を抽出しリストとして生成（即時モデル破棄）"""
    try:
        model_name = getattr(model, "__name__", "unknown")
        objs = _execute_with_db_retry(
            lambda: list(model.objects.filter(pk__in=pks)),
            label=f"process_chunk:{model_name}",
        )
        if not objs:
            logger.warning("No model instances found for model %s with pks: %s", getattr(model, "__name__", "unknown"), pks[:5])
            return []
        features_chunk = build_features_batch(objs, ptype, mkt_comparison_master=mkt_master)
        results = []
        for obj, feat in zip(objs, features_chunk):
            pk_val = getattr(obj, "pk", None)
            item_info = pk_map.get(int(pk_val)) if pk_val is not None else None
            if item_info is None:
                continue
            _, _, price_man, page_url = item_info
            eval_entry = eval_map.get(page_url, (float("nan"), float("nan")))
            int_score = float(eval_entry[0])
            lay_score = float(eval_entry[1])

            feat["price"] = price_man
            feat["interior_score"] = int_score
            feat["layout_score"] = lay_score
            if len(eval_entry) >= 3 and isinstance(eval_entry[2], dict):
                feat.update(eval_entry[2])
            feat["input_date"] = getattr(obj, "inputDate", None) or getattr(obj, "inputDateTime", None)
            results.append(feat)
        del objs
        del features_chunk
        if not results:
            logger.warning(
                "Chunk of objects for model %s yielded 0 features (ptype: %s)",
                getattr(model, "__name__", "unknown"),
                ptype,
            )
        return results
    except Exception as e:  # noqa: BLE001
        logger.warning("Failed to fetch chunk for model %s: %s", getattr(model, "__name__", "unknown"), e)
        return []


def stream_training_feature_chunks(
    ptype: str,
    models_by_type: dict[str, list[tuple[str, Any]]],
    eval_map: dict[str, tuple[float, float]],
    duplicate_urls: set[str],
    mkt_master: dict[tuple[str, str, str, int], float],
    max_items: int = 50000,
    seed: int = 42,
    chunk_size: int = 1000,
) -> Iterator[list[dict[str, Any]]]:
    """
    指定種別の学習アイテムをチャンク取得し、バッチ単位で特徴量リストを yield (Issue #1517)
    各チャンク処理後に ORM モデルおよび中間配列を即時解放し、メモリ常駐を最小化
    """
    models_list = models_by_type.get(ptype, [])
    records = _collect_lightweight_records_for_ptype(models_list, duplicate_urls)

    if len(records) > max_items:
        rng = np.random.default_rng(seed)
        sampled_indices = rng.choice(len(records), size=max_items, replace=False)
        records = [records[i] for i in sampled_indices]

    by_model_pks: dict[Any, list[tuple[str, int, float, str]]] = {}
    for model, company, pk, price, page_url in records:
        by_model_pks.setdefault(model, []).append((company, pk, price, page_url))
    del records

    for model, pks_info in by_model_pks.items():
        for i in range(0, len(pks_info), chunk_size):
            chunk = pks_info[i : i + chunk_size]
            pk_map = {item[1]: item for item in chunk}
            feats = _process_model_chunk(
                model=model,
                pks=list(pk_map.keys()),
                pk_map=pk_map,
                ptype=ptype,
                eval_map=eval_map,
                mkt_master=mkt_master,
            )
            del pk_map
            del chunk
            if feats:
                yield feats
                del feats


def stream_training_features(
    ptype: str,
    models_by_type: dict[str, list[tuple[str, Any]]],
    eval_map: dict[str, tuple[float, float]],
    duplicate_urls: set[str],
    mkt_master: dict[tuple[str, str, str, int], float],
    max_items: int = 50000,
    seed: int = 42,
    chunk_size: int = 1000,
) -> Iterator[dict[str, Any]]:
    """
    指定種別の学習アイテムをチャンク取得し、即座に特徴量化して1件ずつイテレータとして返却
    ORM オブジェクトの全件常駐を防止 (互換維持)
    """
    for chunk in stream_training_feature_chunks(
        ptype=ptype,
        models_by_type=models_by_type,
        eval_map=eval_map,
        duplicate_urls=duplicate_urls,
        mkt_master=mkt_master,
        max_items=max_items,
        seed=seed,
        chunk_size=chunk_size,
    ):
        yield from chunk
