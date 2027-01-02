"""
Issue #2940: 意味的ズレベクトル (TreeSHAP 12意味軸 × Gemini 差分埋め込み) による
継続評価・フィードバックループ、Gem 指示文 v2・スキル刷新、および Sheets 自動同期の TDD テスト。
"""

from __future__ import annotations

import datetime
import math
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np
import pandas as pd
import pytest

from package.ml import teacher_residual_vector as trv
from package.ml.teacher_feedback import GoogleSheetsClient
from package.ml.training import artifacts, daily_feedback, ensemble, pipeline
from scripts.ops import run_ml_pipeline, sync_teacher_residual_vectors as sync_cli

REPO_ROOT = Path(__file__).resolve().parents[4]


def test_axis_mapping_shap_aggregation_and_clean_weight():
    assert trv.map_feature_to_semantic_axis("kanrihi") == "fixed_cost_hoa"
    assert trv.map_feature_to_semantic_axis("img_water_leak_risk") == "visual_condition"
    assert trv.map_feature_to_semantic_axis("is_leasehold") == "legal_rights"
    assert trv.map_feature_to_semantic_axis("walk_min") == "station_access"
    assert trv.map_feature_to_semantic_axis("total_units") == "structure_units"
    assert trv.map_feature_to_semantic_axis("pop_growth") == "macro_demand"

    vec = trv.aggregate_shap_to_axis_vector(
        ["kanrihi", "syuzen", "walk_min", "img_water_leak_risk"],
        [10.0, 5.0, -3.0, 2.0],
    )
    assert vec.shape == (len(trv.SEMANTIC_RESIDUAL_AXES),)
    assert vec[trv.SEMANTIC_RESIDUAL_AXES.index("fixed_cost_hoa")] == pytest.approx(15.0)
    assert vec[trv.SEMANTIC_RESIDUAL_AXES.index("station_access")] == pytest.approx(-3.0)
    assert vec[trv.SEMANTIC_RESIDUAL_AXES.index("visual_condition")] == pytest.approx(2.0)

    parser_shares = trv.compute_teacher_reason_axis_weights(
        ["data_parse_error", "bus_access"],
        failure_layer="PARSER",
        teacher_summary="バス便の誤パース",
    )
    clean_shares = trv.compute_teacher_reason_axis_weights(
        ["high_fixed_cost", "low_units"],
        failure_layer="ML_OVERESTIMATE",
        teacher_summary="管理費が高く総戸数も少ない",
    )
    w_parser = trv.compute_clean_ml_weight(
        parser_shares, failure_layer="PARSER", reason_tags=["data_parse_error"]
    )
    w_clean = trv.compute_clean_ml_weight(
        clean_shares, failure_layer="ML_OVERESTIMATE", reason_tags=["high_fixed_cost", "low_units"]
    )
    assert 0.05 <= w_parser <= 0.30
    assert w_clean == pytest.approx(1.0)
    assert w_parser < w_clean

    vis_shares = trv.compute_teacher_reason_axis_weights(["visual_deterioration"], failure_layer="QUALITATIVE_RISK")
    w_s1 = trv.compute_clean_ml_weight(vis_shares, reason_tags=["visual_deterioration"], is_stage2_completed=False)
    w_s2 = trv.compute_clean_ml_weight(vis_shares, reason_tags=["visual_deterioration"], is_stage2_completed=True)
    assert w_s1 < w_s2


def test_semantic_residual_record_uses_latest_pred_and_sign():
    rec = {
        "evaluation_id": 583554,
        "property_type": "kodate",
        "property_url": "https://example.com/583554",
        "asking_price_man": 3380,
        "ml_predicted_price_man": 9977,
        "latest_ml_predicted_price_man": 3634,
        "latest_eval_stage": "stage2",
        "teacher_fair_price_man": 3300,
        "teacher_verdict": "REJECT",
        "failure_layer": "ML_OVERESTIMATE",
        "reason_tags": ["weak_area", "high_fixed_cost"],
        "teacher_summary": "郊外で管理費が重い",
    }
    res = trv.compute_semantic_residual_record(rec)
    assert res["log_residual"] == pytest.approx(math.log(3634 / 3300), abs=1e-3)
    assert res["gap_vs_teacher_pct"] == pytest.approx(10.1, abs=0.2)
    assert res["axis_vector"].shape == (12,)
    assert "macro_demand" in res["top_axes_text"]
    assert res["clean_ml_weight"] == pytest.approx(1.0)


def test_semantic_diff_embeddings_manual_l2_cache_and_fallback():
    calls: list[list[str]] = []

    class _FakeModels:
        def embed_content(self, model, contents, config):
            assert model == "gemini-embedding-001"
            assert config.output_dimensionality == 768
            calls.append(list(contents))
            embs = []
            for text in contents:
                arr = np.zeros(768, dtype=np.float64)
                arr[0] = 3.0 if "model_view" in text else 0.0
                arr[1] = 4.0 if "teacher_view" in text else 1.0
                embs.append(SimpleNamespace(values=arr.tolist()))
            return SimpleNamespace(embeddings=embs)

    fake_client = SimpleNamespace(models=_FakeModels())
    with patch("google.genai.Client", return_value=fake_client):
        mat1, cache1 = trv.compute_semantic_diff_embeddings(
            ["model_view A"],
            ["teacher_view A"],
            [0.5],
            api_key="dummy-key",
            cache_keys=["k1"],
        )
        assert mat1 is not None and mat1.shape == (1, 768)
        assert float(np.linalg.norm(mat1[0])) == pytest.approx(0.5, abs=1e-4)
        assert len(calls) == 2

        # 2 回目はキャッシュヒットし API 再呼び出しゼロ
        mat2, _cache2 = trv.compute_semantic_diff_embeddings(
            ["model_view A"],
            ["teacher_view A"],
            [1.0],
            api_key="dummy-key",
            cache_keys=["k1"],
            existing_unit_diff_cache=cache1,
        )
        assert len(calls) == 2
        assert mat2 is not None
        assert float(np.linalg.norm(mat2[0])) == pytest.approx(1.0, abs=1e-4)

    # API キー未設定時は安全に None フォールバック
    mat_none, _ = trv.compute_semantic_diff_embeddings(
        ["model_view B"], ["teacher_view B"], [0.4], api_key=""
    )
    assert mat_none is None


def test_cluster_compare_and_knn_neighbors(tmp_path):
    items = [
        {"evaluation_id": 1, "log_residual": 0.6, "gap_vs_teacher_pct": 82.0, "clean_ml_weight": 1.0, "teacher_view_text": "固定費重い"},
        {"evaluation_id": 2, "log_residual": 0.5, "gap_vs_teacher_pct": 65.0, "clean_ml_weight": 1.0, "teacher_view_text": "管理費高い"},
        {"evaluation_id": 3, "log_residual": 0.4, "gap_vs_teacher_pct": 49.0, "clean_ml_weight": 0.2, "teacher_view_text": "誤パース"},
    ]
    a_vecs = np.zeros((3, 12), dtype=np.float64)
    idx_hoa = trv.SEMANTIC_RESIDUAL_AXES.index("fixed_cost_hoa")
    idx_int = trv.SEMANTIC_RESIDUAL_AXES.index("input_integrity")
    a_vecs[0, idx_hoa] = 0.6
    a_vecs[1, idx_hoa] = 0.5
    a_vecs[2, idx_int] = 0.4

    clusters, eval_to_lbl = trv.cluster_semantic_residuals(items, a_vecs)
    assert len(clusters) == 2
    assert clusters[0]["dominant_axis"] == "fixed_cost_hoa"
    assert clusters[0]["count"] == 2
    assert clusters[0]["residual_energy"] == pytest.approx(1.1, abs=1e-3)
    assert eval_to_lbl[1] == eval_to_lbl[2]
    assert eval_to_lbl[3] != eval_to_lbl[1]

    prev_summary = trv.summarize_axis_residuals(a_vecs)
    curr_vecs = a_vecs.copy()
    curr_vecs[0, idx_hoa] = 0.2
    curr_vecs[2, idx_int] = 0.9
    curr_summary = trv.summarize_axis_residuals(curr_vecs)
    diff_rows = trv.compare_axis_snapshots(prev_summary, curr_summary, delta_threshold=0.05)
    by_axis = {r["axis"]: r for r in diff_rows}
    assert by_axis["fixed_cost_hoa"]["status"] == "IMPROVED"
    assert by_axis["input_integrity"]["status"] == "REGRESSED"

    q_vec = np.zeros(12, dtype=np.float64)
    q_vec[idx_hoa] = 0.3
    hits = trv.query_similar_residual_neighbors(q_vec, a_vecs, items, top_k=2, min_similarity=0.8)
    assert [h["evaluation_id"] for h in hits] == [1, 2]

    saved_path = trv.save_residual_vector_artifact(str(tmp_path), {"axis_summary": curr_summary})
    assert saved_path.endswith("teacher_residual_vectors.joblib")
    loaded = trv.load_residual_vector_artifact(str(tmp_path))
    assert loaded["axis_summary"]["fixed_cost_hoa"]["energy"] == pytest.approx(0.7, abs=1e-3)
    assert "teacher_residual_vectors.joblib" in artifacts.DAILY_FEEDBACK_METADATA_FILES


def test_non_oscillating_raw_oof_time_decay_and_clean_weight_feedback():
    today = datetime.date(2027, 1, 2)
    records = [
        # 最近・クリーン: ratio = 0.6
        *[
            {
                "property_type": "mansion",
                "exported_date": "2027-01-01",
                "ml_predicted_price_man": 99999,  # 古い値でも raw_oof を優先
                "raw_oof_predicted_price_man": 10000,
                "teacher_fair_price_man": 6000,
                "failure_layer": "ML_OVERESTIMATE",
                "reason_tags": ["high_fixed_cost"],
            }
            for _ in range(5)
        ],
        # 180日前・PARSER ノイズ: ratio = 0.2 -> 減衰され中央値を引きずらない
        *[
            {
                "property_type": "mansion",
                "exported_date": "2026-06-01",
                "ml_predicted_price_man": 10000,
                "teacher_fair_price_man": 2000,
                "failure_layer": "PARSER",
                "reason_tags": ["data_parse_error"],
            }
            for _ in range(5)
        ],
    ]
    tbl = daily_feedback.compute_teacher_price_bias_table(
        records,
        min_samples=5,
        shrinkage=1.0,
        use_time_decay=True,
        half_life_days=90.0,
        reference_date=today,
        use_clean_ml_weight=True,
    )
    # クリーン新データの ratio=0.6 側が重み付き中央値を支配する
    assert tbl["mansion"]["raw_median_ratio"] == pytest.approx(0.6, abs=0.05)

    # build_teacher_hard_negative_error_map: 最新予測を優先し、PARSER ノイズは減衰
    hn_records = [
        {
            "property_url": "https://example.com/fixed",
            "ml_predicted_price_man": 9977,
            "latest_ml_predicted_price_man": 3500,  # 訂正後は誤差 ~5.7%
            "teacher_fair_price_man": 3300,
            "failure_layer": "ML_OVERESTIMATE",
            "reason_tags": ["ml_too_high"],
        },
        {
            "property_url": "https://example.com/parser",
            "ml_predicted_price_man": 10000,
            "latest_ml_predicted_price_man": 10000,
            "teacher_fair_price_man": 5000,  # rel_err=0.50 だが PARSER 重み 0.25 -> 0.125 < 0.20
            "failure_layer": "PARSER",
            "reason_tags": ["data_parse_error"],
        },
        {
            "property_url": "https://example.com/still_bad",
            "ml_predicted_price_man": 10000,
            "latest_ml_predicted_price_man": 10000,
            "teacher_fair_price_man": 6000,
            "failure_layer": "ML_OVERESTIMATE",
            "reason_tags": ["high_fixed_cost"],
        },
    ]
    hn_map = daily_feedback.build_teacher_hard_negative_error_map(hn_records)
    assert "https://example.com/fixed" not in hn_map
    assert "https://example.com/parser" not in hn_map
    assert hn_map["https://example.com/still_bad"] == pytest.approx(0.4, abs=1e-3)

    # pipeline._update_teacher_bias_from_oof が oof_pred_prices を照合・解放する
    df = pd.DataFrame({"pageUrl": [f"https://example.com/p/{i}" for i in range(6)]})
    t_recs = [
        {
            "property_type": "mansion",
            "property_url": f"https://example.com/p/{i}",
            "ml_predicted_price_man": 99999,
            "teacher_fair_price_man": 7000,
            "exported_date": "2027-01-01",
            "failure_layer": "ML_OVERESTIMATE",
        }
        for i in range(6)
    ]
    ens = ensemble.TrainedEnsemble({}, oof_pred_prices=np.full(6, 10000.0))
    all_bias: dict = {}
    matched = pipeline._update_teacher_bias_from_oof(df, ens, t_recs, all_bias)
    assert matched == 6
    assert ens.oof_pred_prices is None
    assert all_bias["mansion"]["raw_median_ratio"] == pytest.approx(0.7, abs=0.02)


def test_sheets_client_sync_protects_teacher_cols_and_repairs_bugs():
    client = GoogleSheetsClient("sheet-id-test")
    req_log: list[tuple[str, str, dict | None]] = []

    def _fake_req(method, url, body=None):
        req_log.append((method, url, body))
        if method == "GET":
            if "summary_kpi" in url:
                return {"values": [["header"]] * 21}
            return {
                "sheets": [
                    {"properties": {"sheetId": 0, "title": "review_queue", "gridProperties": {"rowCount": 1234, "columnCount": 27}}}
                ]
            }
        if ":batchUpdate" in url and body and "requests" in body:
            return {"replies": [{"addSheet": {"properties": {"sheetId": 999}}}]}
        return {"totalUpdatedCells": 10}

    with patch.object(client, "_request_json", side_effect=_fake_req):
        client.ensure_sheet_tab("review_queue", min_rows=1200, min_cols=34)
        client.ensure_sheet_tab("residual_clusters", min_rows=200, min_cols=12)
        res = client.batch_update_ranges([("review_queue!AB1:AG1", [sync_cli.SYNC_HEADERS_AB_AG])])

    assert res["totalUpdatedCells"] == 10
    assert any(body and "requests" in body and "updateSheetProperties" in body["requests"][0] for _, _, body in req_log)
    assert any(body and "requests" in body and "addSheet" in body["requests"][0] for _, _, body in req_log)

    # AB〜AG 更新と修復レンジが R〜AA 列を一切含まないこと
    records = [
        {
            "evaluation_id": 764351,
            "sheet_row_number": 846,
            "asking_price_man": 6000,
            "ml_predicted_price_man": 0,
            "p10_discount_pct": None,
        },
        {
            "evaluation_id": 102052,
            "sheet_row_number": 101,
            "asking_price_man": 9680,
            "ml_predicted_price_man": 14595,
            "p10_discount_pct": 7.6,
        },
    ]
    snaps = {
        764351: {
            "pe_price_man": 6000,
            "latest_ml_pred_man": 8013,
            "latest_eval_stage": "stage2",
            "latest_p10_discount_pct": 8.52,
            "analyzed_at": datetime.datetime(2027, 1, 2, 11, 0),
            "latest_price_changed_at": None,
        },
        102052: {
            "pe_price_man": 9680,
            "latest_ml_pred_man": 14595,
            "latest_eval_stage": "stage1",
            "latest_p10_discount_pct": 16.44,
            "analyzed_at": datetime.datetime(2026, 11, 15, 0, 0),
            "latest_price_changed_at": datetime.datetime(2026, 12, 31, 0, 0),
        },
    }
    repair_updates, n_pred, n_disc = sync_cli._build_bug_repair_updates(records, snaps)
    assert n_pred == 1 and n_disc == 1
    ranges = [rng for rng, _ in repair_updates]
    assert "review_queue!J846:K846" in ranges
    assert "review_queue!K101" in ranges
    for rng in ranges:
        assert not any(f"!{col}" in rng for col in ("R", "S", "T", "U", "V", "W", "X", "Y", "Z", "AA"))

    ab_ag = sync_cli._build_ab_ag_updates(
        [
            {
                "evaluation_id": 764351,
                "latest_eval_stage": "stage2",
                "latest_ml_predicted_price_man": 8013,
                "latest_p10_discount_pct": 8.52,
                "gap_vs_teacher_pct": 78.1,
                "top_axes_text": "location_anchor(+0.58)",
                "clean_ml_weight": 1.0,
            }
        ],
        {764351: 846},
        {764351: "C01:location_anchor_over"},
    )
    assert ab_ag[0][0] == "review_queue!AB1:AG1"
    assert ab_ag[1][0] == "review_queue!AB846:AG846"


def test_pipeline_step55_spec_and_skill_v2_wiring(monkeypatch):
    monkeypatch.setenv("TEACHER_FEEDBACK_SHEET_ID", "sheet-xyz")
    args = SimpleNamespace(skip_teacher_import=False)
    failed: list[str] = []
    with patch.object(run_ml_pipeline, "_run_resilient_step", return_value=True) as mock_step:
        assert run_ml_pipeline._maybe_run_teacher_residual_vector_sync(args, "/ops", failed) is True
        cmd = mock_step.call_args.args[0]
        assert "sync_teacher_residual_vectors.py" in cmd[1]
        assert "--sync-sheet" in cmd and "--upload-gcs" in cmd

    spec = (REPO_ROOT / "docs/4_valuation_and_ml/pickup_teacher_feedback_loop_spec.md").read_text(encoding="utf-8")
    assert "v2: 意味的ズレベクトル・3 レーン対応" in spec
    assert "## 25. 意味的ズレベクトル" in spec
    assert "Z〜AG列" in spec

    skill = (REPO_ROOT / ".agents/skills/pickup-teacher-loop/SKILL.md").read_text(encoding="utf-8")
    assert "residual_clusters" in skill
    assert "sync_teacher_residual_vectors.py" in skill


def test_train_property_type_param_limit_and_feedback_context():
    import inspect

    params = inspect.signature(pipeline.train_property_type).parameters
    assert len(params) <= 13
    assert "feedback_context" in params
    ctx = pipeline.DailyFeedbackContext(error_feedback_map={"u": 0.5}, teacher_records=[], all_teacher_bias={})
    assert ctx.error_feedback_map == {"u": 0.5}


def test_sheets_client_retries_transient_503():
    import io
    import json
    import urllib.error

    client = GoogleSheetsClient("sheet-retry-test")
    calls = {"n": 0}

    class _FakeResp:
        def __enter__(self):
            return io.BytesIO(json.dumps({"values": [["ok"]]}).encode("utf-8"))

        def __exit__(self, *args):
            return False

    def _fake_urlopen(req, timeout=30):
        calls["n"] += 1
        if calls["n"] == 1:
            raise urllib.error.HTTPError(req.full_url, 503, "Service Unavailable", hdrs=None, fp=None)
        return _FakeResp()

    with (
        patch.object(client, "_get_access_token", return_value="tok"),
        patch("urllib.request.urlopen", side_effect=_fake_urlopen),
        patch("package.ml.teacher_feedback.time.sleep") as mock_sleep,
    ):
        res = client.read_values("summary_kpi!A1:A1")

    assert res == [["ok"]]
    assert calls["n"] == 2
    mock_sleep.assert_called_once_with(1.0)


def test_summary_kpi_median_uses_isnumber_guard():
    client = GoogleSheetsClient("sheet-kpi-test")
    with patch.object(client, "read_values", return_value=[["header"]] * 21):
        updates = sync_cli._build_summary_kpi_repair_updates(client)
    flat_values = [cell for _, grid in updates for row in grid for cell in row]
    assert any("ISNUMBER(review_queue!AE2:AE)" in str(v) for v in flat_values)


def test_compute_lgbm_shap_axis_map_resolves_by_property_url():
    import pandas as pd

    fake_eval = SimpleNamespace(
        id=101,
        property_url="https://example.com/m/101",
        interior_score=0.8,
        layout_score=0.7,
    )
    fake_prop = SimpleNamespace(url="https://example.com/m/101")
    fake_lgb = MagicMock()
    fake_lgb.base_estimator = None
    fake_lgb.predict.return_value = np.array([[0.35, -0.10, 0.0]])
    fake_reg = MagicMock()
    fake_reg.models.return_value = {"lgb": fake_lgb}
    fake_reg.market_master.return_value = {}
    fake_reg.location_encoder.return_value = None

    mock_pe = MagicMock()
    mock_pe.objects.filter.return_value = [fake_eval]
    mock_feats = [{"area": 65.0, "img_kitchen_modernity": 0.9}]
    fake_df = pd.DataFrame([{"area": 65.0, "img_kitchen_modernity": 0.9}])

    with (
        patch("package.models.evaluation.PropertyEvaluation", mock_pe),
        patch("scripts.ops.send_recommendations.batch_resolve_properties", return_value={fake_eval.property_url: fake_prop}),
        patch("package.ml.inference.model_registry.ModelRegistry", return_value=fake_reg),
        patch("package.ml.features.FEATURE_SETS", {"mansion": {"second": ["area", "img_kitchen_modernity"]}}),
        patch("package.ml.features.build_features_batch", return_value=mock_feats),
        patch("package.ml.inference.predictor.attach_image_scores") as mock_attach,
        patch("package.ml.inference.predictor._enrich_inference_df_with_location_encoder", return_value=fake_df),
        patch("package.ml.inference.predictor.prepare_df_features", return_value=fake_df),
        patch("package.ml.inference.ensemble.align_features", return_value=fake_df) as mock_align,
    ):
        shap_map = sync_cli._compute_lgbm_shap_axis_map(
            [{"evaluation_id": 101, "property_type": "mansion", "property_url": fake_eval.property_url, "latest_eval_stage": "stage2"}],
            model_dir="/tmp/models",
        )

    assert 101 in shap_map
    assert shap_map[101].shape == (len(trv.SEMANTIC_RESIDUAL_AXES),)
    assert np.linalg.norm(shap_map[101]) > 0
    mock_attach.assert_called_once()
    mock_align.assert_called_once()
    assert fake_lgb.predict.call_args.kwargs.get("pred_contrib") is True


def test_compute_lgbm_shap_unwraps_anchor_residual_and_restores_geo_env(monkeypatch):
    import pandas as pd

    monkeypatch.setenv("ALLOW_ONDEMAND_OPEN_GEO", "1")
    observed_geo_env: list[str | None] = []

    fake_base = MagicMock()
    fake_base.predict.return_value = np.array([[0.25, -0.15, 0.0]])

    class _WrappedNoPredContrib:
        def __init__(self, base_estimator):
            self.base_estimator = base_estimator

        def predict(self, _x):
            raise AssertionError("wrapper predict must not be called for pred_contrib")

    fake_wrapped = _WrappedNoPredContrib(fake_base)
    fake_reg = MagicMock()
    fake_reg.models.return_value = {"lgb": fake_wrapped}
    fake_reg.market_master.return_value = {}
    fake_reg.location_encoder.return_value = None

    fake_eval = SimpleNamespace(id=202, property_url="https://example.com/k/202", interior_score=None, layout_score=None)
    mock_pe = MagicMock()
    mock_pe.objects.filter.return_value = [fake_eval]
    fake_df = pd.DataFrame([{"area": 80.0, "walk_min": 5.0}])

    def _fake_build(*_args, **_kwargs):
        import os

        observed_geo_env.append(os.environ.get("ALLOW_ONDEMAND_OPEN_GEO"))
        return [{"area": 80.0, "walk_min": 5.0}]

    with (
        patch("package.models.evaluation.PropertyEvaluation", mock_pe),
        patch("scripts.ops.send_recommendations.batch_resolve_properties", return_value={fake_eval.property_url: SimpleNamespace()}),
        patch("package.ml.inference.model_registry.ModelRegistry", return_value=fake_reg),
        patch("package.ml.features.FEATURE_SETS", {"kodate": {"first": ["area", "walk_min"]}}),
        patch("package.ml.features.build_features_batch", side_effect=_fake_build),
        patch("package.ml.inference.predictor._enrich_inference_df_with_location_encoder", return_value=fake_df),
        patch("package.ml.inference.predictor.prepare_df_features", return_value=fake_df),
        patch("package.ml.inference.ensemble.align_features", return_value=fake_df),
    ):
        shap_map = sync_cli._compute_lgbm_shap_axis_map(
            [{"evaluation_id": 202, "property_type": "kodate", "property_url": fake_eval.property_url, "latest_eval_stage": "stage1"}],
            model_dir="/tmp/models",
        )

    assert observed_geo_env == ["0"]
    import os

    assert os.environ.get("ALLOW_ONDEMAND_OPEN_GEO") == "1"
    assert 202 in shap_map
    assert fake_base.predict.call_args.kwargs.get("pred_contrib") is True


def test_parse_retry_delay_and_partial_cache_priority():
    assert trv._parse_retry_delay_sec("{'retryDelay': '21s'}") == pytest.approx(22.5)
    assert trv._parse_retry_delay_sec("Please retry in 21.6383s.") == pytest.approx(23.1383)
    assert trv._parse_retry_delay_sec("generic 503 error") is None

    call_no = {"n": 0}
    seen_order: list[str] = []

    class _FakeModels:
        def embed_content(self, model, contents, config):
            call_no["n"] += 1
            if contents and contents[0].startswith("m"):
                seen_order.extend(contents)
            if call_no["n"] >= 3:
                raise RuntimeError("429 RESOURCE_EXHAUSTED retryDelay: '21s'")
            arr = np.zeros(768, dtype=np.float64)
            arr[0] = 1.0
            embs = [SimpleNamespace(values=(arr if "m" in t else -arr).tolist()) for t in contents]
            return SimpleNamespace(embeddings=embs)

    # 3 items: idx 2 has largest |residual|=1.5, idx 0 has 0.1, idx 1 has 0.8
    with (
        patch("google.genai.Client", return_value=SimpleNamespace(models=_FakeModels())),
        patch("package.ml.teacher_residual_vector.time.sleep") as mock_sleep,
    ):
        mat, cache = trv.compute_semantic_diff_embeddings(
            ["m0", "m1", "m2"],
            ["t0", "t1", "t2"],
            [0.1, 0.8, -1.5],
            api_key="dummy-key",
            batch_size=1,
            cache_keys=["k0", "k1", "k2"],
            batch_interval_sec=0.0,
        )

    assert mock_sleep.call_args.args[0] == pytest.approx(22.5)

    assert seen_order[:2] == ["m2", "m1"]
    assert "k2" in cache and "k0" not in cache
    assert mat is not None and mat.shape == (3, 768)
    assert float(np.linalg.norm(mat[2])) == pytest.approx(1.5, abs=1e-4)
    assert float(np.linalg.norm(mat[0])) == pytest.approx(0.0)


def test_summary_kpi_repairs_shifted_al_formula_and_ensures_cols_first():
    client = GoogleSheetsClient("sheet-kpi-shift")
    shifted_rows = [
        ["header"],
        *([["row"]] * 20),
        ["stage1", "=1", "=0", "=0"],
        ["stage1_near_miss", "=0", "=0", "=0"],
        ["random_sample", "=0", "=0", "=0"],
        [],
        ["最新モデル残差サマリー (AB〜AG同期)", "値", "備考"],
        ["最新乖離率 中央値 (%)", '=IFERROR(MEDIAN(ARRAYFORMULA(IF(ISNUMBER(review_queue!AL2:AL),ABS(review_queue!AL2:AL),""))),0)', ""],
        ["最新過大予測件数 (>+20%)", '=COUNTIF(review_queue!AL2:AL,">20")', ""],
    ]
    with patch.object(client, "read_values", return_value=shifted_rows) as mock_read:
        updates = sync_cli._build_summary_kpi_repair_updates(client)

    assert mock_read.call_args.kwargs.get("value_render_option") == "FORMULA"
    assert len(updates) == 1
    assert updates[0][0] == "summary_kpi!B27:B28"
    assert "review_queue!AE2:AE" in updates[0][1][0][0]
    assert "review_queue!AE2:AE" in updates[0][1][1][0]

    call_order: list[str] = []
    args = SimpleNamespace(sync_sheet=True, repair_sheet_bugs=True)
    with (
        patch.object(client, "ensure_sheet_tab", side_effect=lambda name, **kw: call_order.append(f"ensure:{name}") or 0),
        patch.object(sync_cli, "_build_bug_repair_updates", return_value=([], 0, 0)),
        patch.object(sync_cli, "_build_summary_kpi_repair_updates", side_effect=lambda _c: call_order.append("kpi_read") or []),
        patch.object(client, "batch_update_ranges", return_value={"totalUpdatedCells": 0}),
    ):
        sync_cli._apply_sheet_updates(client, [], {}, [], {}, [], [], args)

    assert call_order.index("ensure:review_queue") < call_order.index("kpi_read")


