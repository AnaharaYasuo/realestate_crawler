"""Issue #2100: 前日推定結果を活用した日次精度向上ループの単体テスト"""

from __future__ import annotations

import os
from unittest.mock import MagicMock, patch

import joblib
import numpy as np
import pandas as pd
import pytest


def test_compute_daily_error_summary_and_drift_detection():
    from package.ml.training.daily_feedback import (
        compute_daily_error_summary,
        detect_error_drift,
    )

    records = [
        {"property_url": "u1", "actual_price": 5000, "predicted_price": 4500, "area_key": "東京都_港区"},
        {"property_url": "u2", "actual_price": 4000, "predicted_price": 4000, "area_key": "東京都_港区"},
        {"property_url": "u3", "actual_price": 3000, "predicted_price": 2000, "area_key": "大阪府_中央区"},
        # 無効レコードはスキップされる
        {"property_url": "u4", "actual_price": 0, "predicted_price": 3000, "area_key": "東京都_港区"},
    ]

    summary = compute_daily_error_summary(records, ptype="mansion", evaluation_date="2026-12-10")
    assert summary["ptype"] == "mansion"
    assert summary["sample_count"] == 3
    assert summary["high_error_count"] == 1  # u3: |3000-2000|/3000 = 33.3% >= 30%
    assert summary["mape"] > 0.0
    assert summary["mdape"] >= 0.0
    assert "東京都_港区" in summary["area_metrics"]

    # 前日比で大幅悪化 -> ドリフト検知
    prev_history = [{"date": "2026-12-09", "mape": 10.0, "mdape": 8.0}]
    drift = detect_error_drift(summary, prev_history, delta_threshold_pt=3.0, abs_threshold_pct=35.0)
    assert drift["is_drifted"] is True
    assert len(drift["reasons"]) >= 1

    # 前日と同水準 -> ドリフトなし
    prev_same = [{"date": "2026-12-09", "mape": summary["mape"], "mdape": summary["mdape"]}]
    no_drift = detect_error_drift(summary, prev_same, delta_threshold_pt=3.0, abs_threshold_pct=35.0)
    assert no_drift["is_drifted"] is False


def test_apply_error_feedback_weights_boosts_hard_negatives_only():
    from package.ml.training.daily_feedback import apply_error_feedback_weights

    base_weights = np.array([1.0, 1.0, 1.0, 1.0], dtype=np.float64)
    urls = ["u_ok", "u_hard", "u_outlier", "u_unknown"]
    error_map = {
        "u_ok": 0.05,       # 5%: ブースト対象外
        "u_hard": 0.45,     # 45%: ハードネガティブ -> ブースト対象
        "u_outlier": 2.50,  # 250%: 異常値上限超過 -> ノイズ保護のためブーストしない
    }

    adjusted = apply_error_feedback_weights(
        base_weights,
        urls,
        error_map,
        max_boost=1.8,
        error_threshold=0.20,
        outlier_cap=1.50,
    )

    assert len(adjusted) == 4
    assert np.isclose(np.mean(adjusted), 1.0, atol=1e-6)
    # ハードネガティブが通常・外れ値・未知より大きい重みを持つ
    assert adjusted[1] > adjusted[0]
    assert adjusted[1] > adjusted[2]
    assert np.isclose(adjusted[0], adjusted[2], atol=1e-6)
    assert np.isclose(adjusted[0], adjusted[3], atol=1e-6)


def test_compute_residual_bias_table_and_resolve_factor():
    from package.ml.training.daily_feedback import (
        compute_residual_bias_table,
        resolve_residual_bias_factor,
    )

    # 全体的に実際価格が予測より10%高いエリアと、極端に高い（クリップ対象）エリア
    records = [
        {"actual_price": 1100, "predicted_price": 1000, "area_key": "東京都_渋谷区"}
        for _ in range(30)
    ] + [
        {"actual_price": 2000, "predicted_price": 1000, "area_key": "極端エリア"}
        for _ in range(30)
    ]

    table = compute_residual_bias_table(
        records,
        min_samples=10,
        shrinkage=20.0,
        clip_range=(0.85, 1.15),
    )
    assert "global" in table
    assert "areas" in table
    assert 1.0 < table["areas"]["東京都_渋谷区"] <= 1.15
    # クリップ上限 1.15 を超えないこと
    assert table["areas"]["極端エリア"] <= 1.15

    factor_shibuya = resolve_residual_bias_factor({"mansion": table}, "mansion", "東京都_渋谷区")
    assert factor_shibuya == pytest.approx(table["areas"]["東京都_渋谷区"])

    # 未知エリアは global へフォールバック
    factor_unknown = resolve_residual_bias_factor({"mansion": table}, "mansion", "未知エリア")
    assert factor_unknown == pytest.approx(table["global"])

    # 未登録種別は 1.0
    assert resolve_residual_bias_factor({}, "tochi", "東京都_渋谷区") == 1.0


def test_evaluate_champion_challenger_gate():
    from package.ml.training.daily_feedback import evaluate_champion_challenger

    # Champion 未登録時は常に昇格
    res_new = evaluate_champion_challenger(
        ptype="mansion",
        stage_key="first",
        challenger_metrics={"oof_mape": 18.0, "oof_mdape": 14.0},
        champion_registry={},
    )
    assert res_new["promote"] is True

    # Challenger が Champion より改善 -> 昇格
    registry = {"mansion": {"first": {"oof_mape": 18.0, "oof_mdape": 14.0}}}
    res_better = evaluate_champion_challenger(
        ptype="mansion",
        stage_key="first",
        challenger_metrics={"oof_mape": 16.5, "oof_mdape": 13.0},
        champion_registry=registry,
    )
    assert res_better["promote"] is True

    # Challenger が Champion より大幅劣化 -> 昇格拒否
    res_worse = evaluate_champion_challenger(
        ptype="mansion",
        stage_key="first",
        challenger_metrics={"oof_mape": 22.0, "oof_mdape": 17.0},
        champion_registry=registry,
        max_degradation_ratio=1.02,
    )
    assert res_worse["promote"] is False


def test_save_metadata_persists_daily_feedback_artifacts(tmp_path):
    from package.ml.training.artifacts import DAILY_FEEDBACK_METADATA_FILES, save_metadata

    assert "champion_metrics.joblib" in DAILY_FEEDBACK_METADATA_FILES
    assert "residual_bias_corrections.joblib" in DAILY_FEEDBACK_METADATA_FILES
    assert "daily_error_history.joblib" in DAILY_FEEDBACK_METADATA_FILES

    model_dir = str(tmp_path)
    save_metadata(
        model_dir,
        all_ensemble_weights={"mansion": {"first": {"lgbm": 1.0}}},
        all_smearing_factors={"mansion": {"first": 1.02}},
        champion_metrics={"mansion": {"first": {"oof_mape": 15.2, "oof_mdape": 11.8}}},
        residual_bias_corrections={"mansion": {"global": 1.03, "areas": {"東京都_港区": 1.05}}},
        daily_error_history={"mansion": [{"date": "2026-12-10", "mape": 16.0}]},
    )

    loaded_champ = joblib.load(os.path.join(model_dir, "champion_metrics.joblib"))
    loaded_bias = joblib.load(os.path.join(model_dir, "residual_bias_corrections.joblib"))
    loaded_hist = joblib.load(os.path.join(model_dir, "daily_error_history.joblib"))

    assert loaded_champ["mansion"]["first"]["oof_mape"] == pytest.approx(15.2)
    assert loaded_bias["mansion"]["areas"]["東京都_港区"] == pytest.approx(1.05)
    assert loaded_hist["mansion"][0]["mape"] == pytest.approx(16.0)


def test_train_property_type_skips_overwrite_when_challenger_rejected(tmp_path):
    from package.ml.training.ensemble import TrainedEnsemble
    from package.ml.training.pipeline import train_property_type

    model_dir = str(tmp_path)
    # 既存の Champion モデルより明確に劣化した Challenger を返すモック
    bad_ensemble = TrainedEnsemble(
        models={"lgbm": MagicMock()},
        weights={"lgbm": 1.0},
        smearing_factor=1.0,
        oof_mape=30.0,
        oof_mdape=25.0,
    )

    df_rows = [
        {"price": 3000 + i * 100, "area": 60.0, "input_date": "2026-12-09", "pageUrl": f"u{i}", "f1": float(i)}
        for i in range(15)
    ]
    feature_sets = {"mansion": {"first": ["f1"], "second": ["f1"]}}
    champion_registry = {
        "mansion": {
            "first": {"oof_mape": 15.0, "oof_mdape": 12.0},
            "second": {"oof_mape": 14.0, "oof_mdape": 11.0},
        }
    }
    all_weights: dict = {}
    all_smearing: dict = {}

    with (
        patch("package.ml.training.pipeline.clean_training_data", side_effect=lambda df, ptype: df),
        patch("package.ml.training.pipeline.train_and_compare", return_value=bad_ensemble),
        patch("package.ml.training.pipeline.save_stage_models") as mock_save_stage,
    ):
        summary = train_property_type(
            "mansion",
            df_rows,
            feature_sets,
            model_dir,
            all_weights,
            all_smearing,
            champion_metrics=champion_registry,
        )

    assert mock_save_stage.call_count == 0
    assert "mansion" not in all_weights
    assert summary["first_promoted"] is False
    assert summary["second_promoted"] is False
