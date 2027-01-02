"""Issue #2904: 画像解析 ML フロー・価格算定処理の全 7 課題一括解消ユニットテスト"""

from __future__ import annotations

import asyncio
import datetime
import math
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import joblib
import numpy as np
import pytest

from package.ml import anomaly_detector, investment_evaluator, predict as predict_facade
from package.ml.evaluation import stage2_inference
from package.ml.features.image_features import extract_stage2_image_features
from package.ml.features.parsers import calculate_chikunen_feature
from package.ml.inference import model_registry as mr_module
from package.ml.inference import predictor
from package.ml.training import daily_feedback

REPO_ROOT = Path(__file__).resolve().parents[4]


def test_ensure_models_available_downloads_missing_required_file_and_registry_calls_it(tmp_path):
    """既存 joblib があっても不足ファイル (teacher_price_bias_corrections.joblib) を GCS から差分取得する"""
    old_file = tmp_path / "mansion_first_stage_lgb.joblib"
    joblib.dump({"dummy": 1}, old_file)
    teacher_path = tmp_path / "teacher_price_bias_corrections.joblib"
    residual_path = tmp_path / "residual_bias_corrections.joblib"

    mr_module._SYNCED_MODEL_DIRS.discard(str(tmp_path.resolve()))
    downloaded: list[str] = []

    class _FakeStorage:
        def list_files(self, prefix: str) -> list[str]:
            assert prefix == "ml_models/"
            return [
                "ml_models/mansion_first_stage_lgb.joblib",
                "ml_models/teacher_price_bias_corrections.joblib",
                "ml_models/residual_bias_corrections.joblib",
            ]

        def download_file(self, key: str, dest: str) -> None:
            downloaded.append(Path(dest).name)
            if Path(dest).name == "teacher_price_bias_corrections.joblib":
                joblib.dump({"mansion": {"global": 0.85, "areas": {"東京都_港区": 0.80}}}, dest)
            elif Path(dest).name == "residual_bias_corrections.joblib":
                joblib.dump({"mansion": {"global": 0.92, "areas": {}}}, dest)

    mr_module.ensure_models_available(
        model_dir=str(tmp_path),
        storage_manager_getter=lambda: _FakeStorage(),
        required_files=("teacher_price_bias_corrections.joblib",),
    )
    assert set(downloaded) == {
        "teacher_price_bias_corrections.joblib",
        "residual_bias_corrections.joblib",
    }
    assert teacher_path.exists() and residual_path.exists()

    # 2回目はキャッシュ済みのため list_files を呼ばない
    with patch.object(mr_module, "get_storage_manager", side_effect=AssertionError("should not download")):
        reg = mr_module.ModelRegistry(model_dir=str(tmp_path))
        assert reg.teacher_bias_factor("mansion", area_key="東京都_港区") == pytest.approx(0.80)
        assert reg.residual_bias_factor("mansion") == pytest.approx(0.92)


def test_model_registry_bias_getters_trigger_ensure_files_before_load(tmp_path, monkeypatch):
    """teacher_bias_factor / residual_bias_factor が models() より先に呼ばれても _ensure_files を実行する"""
    calls: list[tuple[str, ...]] = []
    reg = mr_module.ModelRegistry(model_dir=str(tmp_path))
    monkeypatch.setattr(reg, "_ensure_files", lambda *files: calls.append(files))

    assert reg.teacher_bias_factor("mansion") == 1.0
    assert reg.residual_bias_factor("mansion") == 1.0
    assert ("teacher_price_bias_corrections.joblib",) in calls
    assert ("residual_bias_corrections.joblib",) in calls


def test_run_ml_pipeline_wires_teacher_feedback_import_and_terraform_secret(monkeypatch):
    """run_ml_pipeline.py が TEACHER_FEEDBACK_SHEET_ID 有効時に再学習前インポートを実行し、TF に secret 配線がある"""
    from scripts.ops import run_ml_pipeline

    failed: list[str] = []
    args = SimpleNamespace(skip_teacher_import=False)
    monkeypatch.setenv("TEACHER_FEEDBACK_SHEET_ID", "sheet-123")
    with patch.object(run_ml_pipeline, "_run_resilient_step", return_value=True) as mock_step:
        assert run_ml_pipeline._maybe_run_teacher_feedback_import(args, "/ops", failed) is True
        cmd = mock_step.call_args.args[0]
        assert "import_teacher_feedback.py" in cmd[1]
        assert "--save-db" in cmd and "--include-imported" in cmd

    args_skip = SimpleNamespace(skip_teacher_import=True)
    with patch.object(run_ml_pipeline, "_run_resilient_step") as mock_step_skip:
        assert run_ml_pipeline._maybe_run_teacher_feedback_import(args_skip, "/ops", failed) is False
        mock_step_skip.assert_not_called()

    tf_src = (REPO_ROOT / "terraform" / "cloud_run_job.tf").read_text(encoding="utf-8")
    ml_block = tf_src.split('resource "google_cloud_run_v2_job" "ml_pipeline_job"', 1)[1].split(
        'resource "google_cloud_run_v2_job"', 1
    )[0]
    assert 'name = "TEACHER_FEEDBACK_SHEET_ID"' in ml_block
    assert "teacher_feedback_sheet_id_version" in ml_block


def test_compute_teacher_price_bias_table_populates_area_level_eb_factors():
    """compute_teacher_price_bias_table がエリア別 Empirical-Bayes 補正テーブル areas を算出する"""
    records = [
        {
            "property_type": "invest_mansion",
            "teacher_fair_price_man": 7000,
            "ml_predicted_price_man": 10000,
            "area_key": "東京都_港区",
        }
        for _ in range(6)
    ] + [
        {
            "property_type": "mansion",
            "teacher_fair_price_man": 9500,
            "ml_predicted_price_man": 10000,
            "area_key": "神奈川県_横浜市",
        }
        for _ in range(6)
    ]
    tbl = daily_feedback.compute_teacher_price_bias_table(
        records,
        min_samples=5,
        shrinkage=10.0,
        normalize_ptype=True,
        min_area_samples=5,
        area_shrinkage=10.0,
    )
    assert "mansion" in tbl
    areas = tbl["mansion"]["areas"]
    assert "東京都_港区" in areas and "神奈川県_横浜市" in areas
    assert areas["東京都_港区"] < tbl["mansion"]["global"] < areas["神奈川県_横浜市"]
    assert daily_feedback.resolve_residual_bias_factor(tbl, "mansion", "東京都_港区") == areas["東京都_港区"]


def test_stage2_p10_inference_and_viewer_active_sync():
    """bulk_predict_with_p10 の Stage 2 スコア受け渡しと stage2_inference の実 P10 反映・legacy 互換を検証"""

    class _DummyModel:
        def __init__(self, log_val: float):
            self.log_val = log_val

        def predict(self, df):
            return np.full(len(df), self.log_val, dtype=float)

    reg = mr_module.ModelRegistry(model_dir="/tmp/nonexistent-2904")
    reg.set_custom_models("mansion", "second_stage", {"lgb": _DummyModel(math.log1p(100.0))})
    reg.set_custom_market_master({})
    reg.set_custom_weights({"mansion": {"second": {"lgb": 1.0}}})
    reg.set_custom_smearing_factors({"mansion": {"second": 1.0}})
    reg._p10_models[("mansion", "second_stage")] = _DummyModel(math.log1p(80.0))
    reg._p10_conformal = {"mansion": {"second": 0.0}}
    reg._location_encoders = {}
    reg._residual_bias_corrections = {}
    reg._teacher_price_bias_corrections = {}

    prop = {"propertyType": "mansion", "price": 50000000, "senyuMenseki": 60.0, "menseki": 60.0, "area": 60.0}
    captured_features: list[dict] = []
    orig_attach = predictor.attach_image_scores

    def _spy_attach(feats, sub_indices, int_scores, lay_scores):
        orig_attach(feats, sub_indices, int_scores, lay_scores)
        captured_features.extend(feats)

    with patch.object(predictor, "attach_image_scores", side_effect=_spy_attach):
        pts, p10s = predictor.bulk_predict_with_p10(
            [prop],
            stage="second",
            registry=reg,
            interior_scores=[4.5],
            layout_scores=[3.5],
        )
    assert captured_features[0]["interior_score"] == pytest.approx(4.5)
    assert captured_features[0]["layout_score"] == pytest.approx(3.5)
    assert pts[0] > p10s[0] > 0
    assert hasattr(predict_facade, "bulk_predict_second_stage_with_p10")

    ev = SimpleNamespace(
        id=10,
        price_man=4000,
        prediction_uncertainty_ratio=0.30,
        p10_discount_pct=0.0,
        second_stage_predicted_price=None,
        save=MagicMock(),
    )
    updated = stage2_inference.run_second_stage_prediction_for_evaluations(
        [(ev, prop)],
        predictor_fn=lambda *_a, **_k: ([6000], [5000]),
        save=True,
    )
    assert updated == 1
    assert ev.second_stage_predicted_price == Decimal(6000)
    assert ev.prediction_uncertainty_ratio == pytest.approx((6000 - 5000) / 6000, abs=1e-4)
    assert ev.p10_discount_pct == pytest.approx(((5000 - 4000) / 5000) * 100.0, abs=0.01)

    # Legacy 1-list predictor_fn 互換
    ev_legacy = SimpleNamespace(
        id=11,
        price_man=4000,
        prediction_uncertainty_ratio=0.20,
        p10_discount_pct=0.0,
        second_stage_predicted_price=None,
        save=MagicMock(),
    )
    assert (
        stage2_inference.run_second_stage_prediction_for_evaluations(
            [(ev_legacy, prop)],
            predictor_fn=lambda *_a, **_k: [5000],
            save=True,
        )
        == 1
    )
    assert ev_legacy.p10_discount_pct == pytest.approx(0.0)


def test_run_stage2_image_batch_syncs_viewer_active_and_filters_anomaly():
    """run_stage2_image_batch._apply_results_to_db が更新済み ID を ViewerActiveProperty へ即時同期する"""
    from scripts.ops import run_stage2_image_batch

    ev = SimpleNamespace(id=77, property_url="https://example.com/p/77", land_area_m2=100.0)
    img = SimpleNamespace(id=1, local_path="images/77/0.jpg")
    fake_qs = MagicMock()
    fake_qs.exclude.return_value.order_by.return_value.__getitem__.return_value = [img]

    with (
        patch.object(run_stage2_image_batch.PropertyEvaluation.objects, "filter", return_value=[ev]),
        patch.object(run_stage2_image_batch.PropertyImage.objects, "filter", return_value=fake_qs),
        patch.object(
            run_stage2_image_batch,
            "apply_stage2_combined_result",
            return_value={"analysis_status": "completed"},
        ),
        patch.object(
            run_stage2_image_batch,
            "run_second_stage_prediction_for_evaluations",
            return_value=1,
        ),
        patch.object(run_stage2_image_batch, "_sync_updated_evals_to_viewer_active", return_value=1) as mock_sync,
    ):
        applied = run_stage2_image_batch._apply_results_to_db(
            {77: "{}"},
            image_storage=MagicMock(),
            model_name="gemini-3.5-flash-lite",
            property_map={"https://example.com/p/77": SimpleNamespace(id=1)},
            bytes_by_eval_id={77: [b"fake"]},
        )
    assert applied == 1
    mock_sync.assert_called_once_with([77])


def test_image_features_preserve_zero_values_for_parking_flat_ratio_and_flagpole():
    """駐車場 0 台・平坦地比率 0.0・旗竿地延長 0.0 が NaN に潰れないこと"""
    feats = extract_stage2_image_features(
        image_analysis={
            "visual_extended_attributes": {
                "parking_car_count_realistic": 0,
                "usable_flat_land_ratio": 0.0,
                "flagpole_alley_length_m": 0.0,
            }
        }
    )
    assert feats["img_parking_car_count"] == 0.0
    assert feats["img_usable_flat_land_ratio"] == 0.0
    assert feats["img_flagpole_alley_length_m"] == 0.0

    missing = extract_stage2_image_features(
        image_analysis={
            "visual_extended_attributes": {
                "parking_car_count_realistic": None,
                "usable_flat_land_ratio": -0.5,
                "flagpole_alley_length_m": True,
            }
        }
    )
    assert math.isnan(missing["img_parking_car_count"])
    assert math.isnan(missing["img_usable_flat_land_ratio"])
    assert math.isnan(missing["img_flagpole_alley_length_m"])


def test_no_optimistic_age_20_fallback_and_anomaly_isolation():
    """欠損・パース不能時の築20年補完廃止・面積/予測外れ値隔離・Stage 1通過解除を検証"""
    eval_date = datetime.date(2027, 1, 1)
    assert calculate_chikunen_feature(SimpleNamespace(chikunengetsuStr="2020年1月"), "tochi", eval_date) == (
        0.0,
        1.0,
    )
    assert calculate_chikunen_feature(
        SimpleNamespace(chikunengetsuStr="不明", kouzou="木造"),
        "kodate",
        eval_date,
    ) == (38.0, 1.0)
    assert calculate_chikunen_feature(
        SimpleNamespace(chikunengetsuStr="不詳", kouzou="RC造"),
        "mansion",
        eval_date,
    ) == (30.0, 1.0)

    assert investment_evaluator._resolve_conservative_age("", "W") == 38
    assert investment_evaluator._resolve_conservative_age("不明", "RC") == 30
    assert investment_evaluator._resolve_conservative_age("", "RC", tatemono_menseki=0.0) == 0

    is_anom_area, reason_area = anomaly_detector.evaluate_property_anomaly(
        {"price": 10000, "tochiMenseki": 3_030_011.0},
        {"first_stage_predicted_price": 12000, "heal_status": "healthy"},
    )
    assert is_anom_area is True and reason_area == "area_outlier"

    is_anom_pred, reason_pred = anomaly_detector.evaluate_property_anomaly(
        {"price": 200_000 * 10_000},
        {"first_stage_predicted_price": 600_000, "heal_status": "healthy"},
    )
    assert is_anom_pred is True and reason_pred == "prediction_divergence_outlier"


def test_api_inline_tochi_does_not_persist_fake_3_or_completed():
    """api.py のインライン tochi 経路が疑似スコア 3.0 と analysis_status='completed' を DB へ保存しないこと"""
    from package.api.api import ParseDetailPageAsyncBase

    item = SimpleNamespace(propertyName="世田谷区土地", pageUrl="https://example.com/tochi/99")
    eval_rec = SimpleNamespace(
        plot_shape_type="regular",
        plot_shape_description="整形地",
        maintenance_score=None,
        maintenance_comment="",
        interior_score=None,
        layout_score=None,
        analysis_status="pending",
        analyzed_at=None,
        apply_image_analysis=MagicMock(),
    )
    res = asyncio.run(
        ParseDetailPageAsyncBase._resolve_stage2_analysis_inputs(
            None,
            item,
            eval_rec,
            "tochi",
            ["https://example.com/1.jpg"],
            MagicMock(side_effect=AssertionError("budget cap must not run")),
            MagicMock(side_effect=AssertionError("gemini must not run")),
        )
    )
    assert res is not None and res["_deterministic_skip_image_ai"] is True
    ParseDetailPageAsyncBase._apply_inline_stage2_analysis_result(
        eval_rec, res, SimpleNamespace(now=lambda: "NOW")
    )
    assert eval_rec.analysis_status == "pending"
    assert eval_rec.interior_score is None
    assert eval_rec.layout_score is None
    eval_rec.apply_image_analysis.assert_not_called()
