"""
Issue #2838: Stage 2 E2E 配線・スキーマ整合・NaN 維持・配信ゲートの単体テスト。
"""

from __future__ import annotations

import math
from decimal import Decimal
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from package.ml.evaluation.stage2_inference import (
    resolve_land_area_m2_for_evaluation,
    run_second_stage_prediction_for_evaluations,
)
from package.ml.features.image_features import extract_stage2_image_features
from package.ml.inference.predictor import attach_image_scores, prepare_df_features
from package.ml.training.ensemble import (
    TrainedEnsemble,
    get_cv_strategy,
    prepare_features_and_target,
    train_and_compare,
)
from package.models.evaluation import PropertyEvaluation
from package.utils.batch_image_pipeline import DELIVERABLE_ANALYSIS_STATUS
from scripts.ops.fetch_stage2_property_images import mark_evaluation_no_images_completed
from scripts.ops.send_recommendations import filter_deliverable_stage2_candidates


def test_property_evaluation_apply_image_analysis_sets_scores_and_extended_attrs():
    ev = PropertyEvaluation(
        company="mitsui",
        property_type="kodate",
        property_id=1,
        property_url="https://example.com/kodate/1",
    )
    ev.apply_image_analysis(
        {
            "interior_score": 4.2,
            "layout_score": 3.8,
            "maintenance_score": 4.0,
            "retaining_wall_risk": "stone_masonry",
            "visual_extended_attributes": {"parking_car_count_realistic": 2},
        }
    )
    assert ev.interior_score == pytest.approx(4.2)
    assert ev.layout_score == pytest.approx(3.8)
    assert ev.maintenance_score == pytest.approx(4.0)
    assert ev.retaining_wall_risk == "stone_masonry"
    assert ev.visual_extended_attributes["parking_car_count_realistic"] == 2


def test_resolve_land_area_m2_falls_back_to_property_body():
    ev_with_land = SimpleNamespace(land_area_m2=120.5, property_type="kodate")
    assert resolve_land_area_m2_for_evaluation(ev_with_land, None) == pytest.approx(120.5)

    ev_missing = SimpleNamespace(land_area_m2=None, property_type="kodate")
    prop_body = SimpleNamespace(tochiMenseki=Decimal("98.40"))
    assert resolve_land_area_m2_for_evaluation(ev_missing, prop_body) == pytest.approx(98.4)

    prop_str = SimpleNamespace(tochiMenseki=None, tochiMensekiStr="150.25㎡")
    assert resolve_land_area_m2_for_evaluation(ev_missing, prop_str) == pytest.approx(150.25)

    ev_tochi = SimpleNamespace(land_area_m2=0.0, property_type="tochi")
    prop_tochi = SimpleNamespace(area=210.0)
    assert resolve_land_area_m2_for_evaluation(ev_tochi, prop_tochi) == pytest.approx(210.0)


def test_run_second_stage_prediction_updates_price_and_falls_back_safely():
    class _FakeEval:
        def __init__(self) -> None:
            self.price_man = 4000
            self.prediction_uncertainty_ratio = 0.10
            self.interior_score = 4.0
            self.layout_score = 3.5
            self.maintenance_score = 4.0
            self.second_stage_predicted_price = None
            self.p10_discount_pct = None
            self.saved_fields = None

        def save(self, update_fields=None) -> None:
            self.saved_fields = update_fields

    ev = _FakeEval()
    prop = SimpleNamespace()
    captured: dict = {}

    def _fake_predictor(props, *, interior_scores, layout_scores):
        captured["analysis"] = getattr(props[0], "_image_analysis", None)
        captured["interior"] = interior_scores
        captured["layout"] = layout_scores
        return [5000]

    updated = run_second_stage_prediction_for_evaluations([(ev, prop)], predictor_fn=_fake_predictor, save=True)
    assert updated == 1
    assert ev.second_stage_predicted_price == Decimal("5000")
    # P10 = 5000 * 0.9 = 4500, discount = (4500 - 4000) / 4500 * 100 = 11.11%
    assert ev.p10_discount_pct == pytest.approx(11.11)
    assert captured["analysis"]["maintenance_score"] == pytest.approx(4.0)
    assert captured["interior"] == [4.0]
    assert captured["layout"] == [3.5]

    # 例外発生時は安全フォールバックで 0 を返す
    def _boom_predictor(props, *, interior_scores, layout_scores):
        raise RuntimeError("Stage 2 model not trained")

    assert run_second_stage_prediction_for_evaluations([(ev, prop)], predictor_fn=_boom_predictor, save=True) == 0


def test_stage2_features_preserve_nan_for_missing_and_zero_for_explicit_none():
    feats = extract_stage2_image_features(
        image_analysis={
            "retaining_wall_risk": "none",
            "foundation_crack_risk": False,
            "indoor_washing_machine_space": "indoor",
            "visual_extended_attributes": {"adjacent_nuisance_visible": []},
        }
    )
    assert feats["img_retaining_wall_risk_level"] == pytest.approx(0.0)
    assert feats["img_foundation_crack_risk"] == pytest.approx(0.0)
    assert feats["img_outdoor_washing_machine"] == pytest.approx(0.0)
    assert feats["img_adjacent_nuisance_count"] == pytest.approx(0.0)
    # 未取得項目は NaN 維持
    assert math.isnan(feats["maintenance_score"])
    assert math.isnan(feats["img_frontage_length_est"])
    assert math.isnan(feats["img_water_leak_risk"])
    assert math.isnan(feats["img_flagpole_alley_length_m"])


def test_predictor_and_ensemble_preserve_nan_and_use_groupkfold():
    feats = [{}]
    attach_image_scores(feats, [0], None, None)
    assert math.isnan(feats[0]["interior_score"])
    assert math.isnan(feats[0]["layout_score"])

    df_pred = prepare_df_features(
        [{"area": 70.0}],
        ["area", "interior_score", "img_retaining_wall_risk_level"],
    )
    assert df_pred["area"].iloc[0] == pytest.approx(70.0)
    assert np.isnan(df_pred["interior_score"].iloc[0])
    assert np.isnan(df_pred["img_retaining_wall_risk_level"].iloc[0])

    df_train = pd.DataFrame(
        {
            "price": [3000.0, 3200.0, 4100.0, 4200.0, 5000.0, 5100.0],
            "area": [60.0, 62.0, 70.0, 71.0, 80.0, 81.0],
            "building_group": ["b1", "b1", "b2", "b2", "b3", "b3"],
            "maintenance_score": [4.0, None, "3.5", None, None, 2.0],
        }
    )
    X, _y = prepare_features_and_target(df_train, ["area", "maintenance_score", "img_water_leak_risk"])
    assert np.isnan(X["maintenance_score"].iloc[1])
    assert X["maintenance_score"].iloc[2] == pytest.approx(3.5)
    assert X["img_water_leak_risk"].isna().all()

    cv, desc = get_cv_strategy(df_train)
    assert "GroupKFold" in desc
    assert cv is not None


def test_mark_no_images_completed_and_delivery_gate_behavior():
    ev_no_img = SimpleNamespace(
        analysis_status="pending",
        visual_extended_attributes={"existing": 1},
        save=lambda update_fields=None: None,
    )
    mark_evaluation_no_images_completed(ev_no_img)
    assert ev_no_img.analysis_status == DELIVERABLE_ANALYSIS_STATUS
    assert ev_no_img.visual_extended_attributes["image_fetch_status"] == "no_images"
    assert ev_no_img.visual_extended_attributes["existing"] == 1

    ev_pending = SimpleNamespace(analysis_status="pending")
    ev_done = SimpleNamespace(analysis_status=DELIVERABLE_ANALYSIS_STATUS)

    # 定常運用: completed のみ通過
    assert filter_deliverable_stage2_candidates([ev_pending, ev_done], has_any_completed_in_db=True) == [ev_done]
    # 定常運用: DB に completed が 1 件以上あれば未解析候補は抑制 (0件)
    assert filter_deliverable_stage2_candidates([ev_pending], has_any_completed_in_db=True) == []
    # 初回ブートストラップ: DB に completed が 0 件なら Stage 1 候補へ安全フォールバック
    assert filter_deliverable_stage2_candidates([ev_pending], has_any_completed_in_db=False) == [ev_pending]
    # フォールバック明示無効時は 0 件
    assert (
        filter_deliverable_stage2_candidates(
            [ev_pending],
            allow_bootstrap_fallback=False,
            has_any_completed_in_db=False,
        )
        == []
    )


def test_train_and_compare_stage2_with_nan_and_groupkfold():
    rng = np.random.default_rng(42)
    n = 18
    groups = [f"bldg_{i // 3}" for i in range(n)]
    areas = rng.uniform(55.0, 95.0, size=n)
    prices = areas * rng.uniform(55.0, 75.0, size=n)
    df = pd.DataFrame(
        {
            "price": prices,
            "area": areas,
            "building_group": groups,
            "address1": ["東京都"] * n,
            "address2": ["渋谷区"] * n,
            "station1": ["渋谷"] * n,
            "walk1": rng.integers(3, 14, size=n),
            "interior_score": [np.nan if i % 2 == 0 else float(3.0 + (i % 3) * 0.5) for i in range(n)],
            "layout_score": [np.nan if i % 3 == 0 else float(3.5) for i in range(n)],
            "maintenance_score": [np.nan if i % 2 == 1 else float(4.0) for i in range(n)],
            "img_water_leak_risk": [np.nan if i % 2 == 1 else float(i % 2) for i in range(n)],
        }
    )
    feature_cols = ["area", "walk1", "interior_score", "layout_score", "maintenance_score", "img_water_leak_risk"]
    ensemble = train_and_compare(df, feature_cols, "kodate - Second Stage (NaN Test)")
    assert isinstance(ensemble, TrainedEnsemble)
    assert len(ensemble) > 0
    assert sum(ensemble.weights.values()) == pytest.approx(1.0, rel=1e-3)

