"""
全社の予測価格乖離異常レコード（3倍超または0.33倍未満）修復スクリプト (Issue #1116)
"""
import logging
import os
import sys
import time
from typing import Any

_current_dir = os.path.dirname(os.path.abspath(__file__))
_crawler_dir = os.path.dirname(_current_dir)
if _crawler_dir not in sys.path:
    sys.path.insert(0, _crawler_dir)

import realestateSettings

realestateSettings.configure()

from package.ml.constants import EVAL_DB_WRITE_BATCH_SIZE
from package.ml.evaluation.record_builder import apply_stage1_prediction_fields
from package.ml.investment_evaluator import evaluate_investment_property
from package.ml.predict import (
    bulk_predict_first_stage,
    bulk_predict_first_stage_with_p10,
)
from package.models.evaluation import PropertyEvaluation
from scripts.ops.send_recommendations import (
    batch_resolve_properties,
    is_investment_type,
    normalize_asking_price_man,
)

_DEFAULT_BULK_PREDICT = bulk_predict_first_stage

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")

BATCH_SIZE = EVAL_DB_WRITE_BATCH_SIZE

def find_all_anomalous_evaluation_records() -> list[tuple[Any, Any]]:
    """全社の PropertyEvaluation から売出価格と3倍超または0.33倍未満で乖離している異常レコードを走査"""
    logger.info("Scanning ALL companies for anomalous predicted prices...")
    
    # 乖離の可能性のある全レコードを走査（特に高額予測または高スコア候補）
    target_qs = list(PropertyEvaluation.objects.filter(
        first_stage_predicted_price__isnull=False
    ).exclude(first_stage_predicted_price=0))
    logger.info(f"Total evaluated records fetched: {len(target_qs):,}")
    
    prop_map = batch_resolve_properties(target_qs)
    anomalous = []
    
    for ev in target_qs:
        p = prop_map.get(ev.property_url)
        if not p or not getattr(p, "price", None):
            continue
        ask_man = normalize_asking_price_man(p.price)
        if ask_man <= 0:
            continue
        p1 = float(ev.first_stage_predicted_price or 0.0)
        ratio = p1 / ask_man
        if ratio > 3.0 or ratio < 0.33:
            anomalous.append((ev, p))
            
    logger.info(f"Found {len(anomalous):,} anomalous evaluation records across all companies.")
    return anomalous

def _predict_repair_chunk_with_p10(chunk_props: list[Any]) -> tuple[list[Any], list[Any]]:
    if bulk_predict_first_stage is _DEFAULT_BULK_PREDICT:
        preds, p10s = bulk_predict_first_stage_with_p10(chunk_props)
        return list(preds), list(p10s)
    preds = list(bulk_predict_first_stage(chunk_props))
    return preds, [None] * len(preds)


def repair_anomalous_records(anomalous_pairs: list[tuple[Any, Any]]) -> int:
    """異常レコードを最新モデルで一括再推論・更新"""
    if not anomalous_pairs:
        logger.info("No anomalous records to repair.")
        return 0
        
    total_repaired = 0
    t0 = time.time()
    
    for i in range(0, len(anomalous_pairs), BATCH_SIZE):
        chunk = anomalous_pairs[i:i + BATCH_SIZE]
        chunk_evs = [pair[0] for pair in chunk]
        chunk_props = [pair[1] for pair in chunk]
        
        preds, p10s = _predict_repair_chunk_with_p10(chunk_props)
        
        for ev, prop, pred_price, p10_price in zip(chunk_evs, chunk_props, preds, p10s):
            ask_man = normalize_asking_price_man(prop.price)
            apply_stage1_prediction_fields(ev, ask_man, pred_price, p10_price, prop=prop)
            
            if is_investment_type(ev.property_type):
                evaluate_investment_property(prop, ev)
                
        update_fields = [
            "first_stage_predicted_price",
            "first_stage_p10_price",
            "prediction_uncertainty_ratio",
            "p10_discount_pct",
            "is_anomaly",
            "anomaly_reason",
            "is_first_stage_passed",
            "total_investment_score",
            "investment_score",
            "cashflow_score",
            "finance_score",
            "estimated_sekisan_price",
            "net_operating_income",
            "debt_service",
            "cash_flow",
            "dscr",
            "coc_return",
            "sekisan_ratio",
        ]
        PropertyEvaluation.objects.bulk_update(chunk_evs, update_fields, batch_size=BATCH_SIZE)
        total_repaired += len(chunk)
        logger.info(f"Repaired {total_repaired:,} / {len(anomalous_pairs):,} records...")
        
    elapsed = time.time() - t0
    logger.info(f"✅ Successfully repaired {total_repaired:,} records in {elapsed:.1f}s.")
    return total_repaired

def main():
    anomalous_pairs = find_all_anomalous_evaluation_records()
    repair_anomalous_records(anomalous_pairs)

if __name__ == "__main__":
    main()
