"""Issue #2914: 特徴量スキーマ認識型 Champion/Challenger ゲート検証テスト"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from package.ml.training.daily_feedback import (
    compute_feature_schema_hash,
    evaluate_champion_challenger,
)


def test_compute_feature_schema_hash_is_deterministic_and_sensitive():
    assert compute_feature_schema_hash(None) == ""
    assert compute_feature_schema_hash([]) == ""
    base = ["area", "chikunen", "walk_min"]
    h1 = compute_feature_schema_hash(base)
    h2 = compute_feature_schema_hash(list(base))
    h_with_img = compute_feature_schema_hash([*base, "img_kitchen_modernity"])
    assert len(h1) == 16
    assert h1 == h2
    assert h1 != h_with_img


def test_schema_migration_gate_promotes_within_bounds_and_rejects_regression():
    legacy_registry = {"mansion": {"second": {"oof_mape": 17.45, "oof_mdape": 12.88}}}
    new_hash = compute_feature_schema_hash(["area", "img_kitchen_modernity"])

    # 旧ハッシュ未保持 -> 新スキーマ: 18.01 <= min(60.0, 17.45 * 1.35=23.56) -> 昇格
    res_mansion = evaluate_champion_challenger(
        "mansion",
        "second",
        {"oof_mape": 18.01, "oof_mdape": 13.0, "feature_schema_hash": new_hash},
        legacy_registry,
    )
    assert res_mansion["promote"] is True
    assert res_mansion["schema_migrated"] is True
    assert "promoted_schema_migration" in res_mansion["reason"]

    # tochi 実例: 32.57 <= min(60.0, 27.94 * 1.35=37.72) -> 昇格
    res_tochi = evaluate_champion_challenger(
        "tochi",
        "second",
        {"oof_mape": 32.57, "feature_schema_hash": new_hash},
        {"tochi": {"second": {"oof_mape": 27.94}}},
    )
    assert res_tochi["promote"] is True
    assert res_tochi["schema_migrated"] is True

    # 壊滅的劣化 (30.0 > 15.0 * 1.35 = 20.25) -> 移行時でも拒否
    res_bad = evaluate_champion_challenger(
        "mansion",
        "second",
        {"oof_mape": 30.0, "feature_schema_hash": new_hash},
        {"mansion": {"second": {"oof_mape": 15.0, "feature_schema_hash": "oldhash000000000"}}},
    )
    assert res_bad["promote"] is False
    assert res_bad["schema_migrated"] is True
    assert "rejected_schema_migration" in res_bad["reason"]


def test_same_schema_keeps_strict_102_ratio_and_force_override(monkeypatch):
    h = compute_feature_schema_hash(["area", "img_kitchen_modernity"])
    registry = {"mansion": {"second": {"oof_mape": 17.45, "feature_schema_hash": h}}}

    # 同一スキーマでは 18.01 > 17.45 * 1.02 (17.80) を厳格拒否
    res_same = evaluate_champion_challenger(
        "mansion",
        "second",
        {"oof_mape": 18.01, "feature_schema_hash": h},
        registry,
    )
    assert res_same["promote"] is False
    assert "schema_migrated" not in res_same

    # ML_FORCE_PROMOTE_CHAMPION=1 で強制昇格
    monkeypatch.setenv("ML_FORCE_PROMOTE_CHAMPION", "1")
    res_force = evaluate_champion_challenger(
        "mansion",
        "second",
        {"oof_mape": 18.01, "feature_schema_hash": h},
        registry,
    )
    assert res_force["promote"] is True
    assert res_force["reason"] == "force_promoted"


def test_train_property_type_records_schema_hash_and_promotes_on_migration(tmp_path):
    from package.ml.training.ensemble import TrainedEnsemble
    from package.ml.training.pipeline import train_property_type

    ens = TrainedEnsemble(
        models={"lgb": MagicMock()},
        weights={"lgb": 1.0},
        smearing_factor=1.0,
        oof_mape=18.01,
        oof_mdape=13.0,
    )
    df_rows = [
        {"price": 3000 + i * 100, "area": 60.0, "input_date": "2026-12-09", "pageUrl": f"u{i}", "f1": float(i)}
        for i in range(15)
    ]
    feature_sets = {"mansion": {"first": ["f1"], "second": ["f1", "img_kitchen_modernity"]}}
    legacy_champ = {
        "mansion": {
            "first": {"oof_mape": 17.45, "oof_mdape": 12.88},
            "second": {"oof_mape": 17.45, "oof_mdape": 12.88},
        }
    }
    all_weights: dict = {}
    all_smearing: dict = {}
    updated_champ: dict = {}

    with (
        patch("package.ml.training.pipeline.clean_training_data", side_effect=lambda df, _p: df),
        patch("package.ml.training.pipeline.train_and_compare", return_value=ens),
        patch("package.ml.training.pipeline.save_stage_models") as mock_save,
    ):
        summary = train_property_type(
            "mansion",
            df_rows,
            feature_sets,
            str(tmp_path),
            all_weights,
            all_smearing,
            champion_metrics=legacy_champ,
            updated_champion_metrics=updated_champ,
        )

    assert summary["first_promoted"] is True
    assert summary["second_promoted"] is True
    assert mock_save.call_count == 2
    assert updated_champ["mansion"]["first"]["feature_count"] == 1
    assert updated_champ["mansion"]["second"]["feature_count"] == 2
    assert updated_champ["mansion"]["first"]["feature_schema_hash"] == compute_feature_schema_hash(["f1"])
    assert updated_champ["mansion"]["second"]["feature_schema_hash"] == compute_feature_schema_hash(
        ["f1", "img_kitchen_modernity"]
    )
    assert updated_champ["mansion"]["second"]["oof_mape"] == pytest.approx(18.01)
