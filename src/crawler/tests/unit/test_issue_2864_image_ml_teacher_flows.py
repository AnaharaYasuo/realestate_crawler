"""
Issue #2864: Flow 1（画像取得・保存・解析・Stage 2 ML）および
Flow 2（教師データDB保存・スプレッドシート出力・MLバイアス補正・スケジュール連携）の回帰防止単体テスト。
"""

from __future__ import annotations

import datetime
import io
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import joblib
import numpy as np
import pytest
from PIL import Image

from package.ml.evaluation.stage2_inference import build_image_analysis_dict_from_eval
from package.ml.features.image_features import (
    STAGE2_IMAGE_EVAL_DB_COLUMNS,
    STAGE2_IMAGE_FULL_FEATURES,
)
from package.ml.teacher_feedback import TeacherFeedbackRecord, select_pickup_rows_for_export
from package.ml.training.data_loader import _accumulate_eval_cache_rows
from package.models.evaluation import PropertyEvaluation
from package.utils import batch_image_pipeline as bip
from package.utils import gemini_rate_limiter as grl
from package.utils import image_labeler
from scripts.ops import export_pickups_to_sheet, fetch_stage2_property_images, import_teacher_feedback
from scripts.ops import run_stage2_image_batch as batch_mod
from scripts.ops import send_recommendations

REPO_ROOT = Path(__file__).resolve().parents[4]


def _make_png_bytes(w: int = 64, h: int = 64) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (120, 140, 160)).save(buf, format="PNG")
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Group 1: Gemini v1 model SSOT & image_labeler fallback
# ---------------------------------------------------------------------------
def test_group1_gemini_v1_model_ssot_and_image_labeler_fallback():
    assert grl.DEFAULT_GEMINI_PRIMARY_MODEL == "gemini-3.5-flash-lite"
    assert "gemini-flash-lite-latest" in grl.DEPRECATED_GEMINI_MODELS
    assert "gemini-flash-latest" in grl.DEPRECATED_GEMINI_MODELS
    assert "gemini-flash-lite-latest" not in grl.DEFAULT_GEMINI_FALLBACK_MODELS
    assert "gemini-flash-latest" not in grl.DEFAULT_GEMINI_FALLBACK_MODELS
    assert image_labeler.DEFAULT_IMAGE_LABEL_MODEL == "gemini-3.5-flash-lite"

    chain = grl.resolve_gemini_model_chain("gemini-flash-lite-latest")
    assert chain == ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-3.8-flash"]

    called_models: list[str] = []

    class _FakeModels:
        def generate_content(self, *, model, contents, **kwargs):
            called_models.append(model)
            if model == "gemini-3.5-flash-lite":
                raise RuntimeError("404 NOT_FOUND")
            return SimpleNamespace(
                text='[{"index": 0, "label": "exterior_building", "confidence": 0.9}]'
            )

    fake_client = SimpleNamespace(models=_FakeModels())
    labels, used_model = image_labeler.label_property_images_with_flash_lite(
        [_make_png_bytes()],
        client=fake_client,
    )
    assert used_model == "gemini-3.1-flash-lite"
    assert labels[0]["label"] == "exterior_building"
    assert called_models == ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]


# ---------------------------------------------------------------------------
# Group 2: PropertyEvaluation.update_from_gemini hardening
# ---------------------------------------------------------------------------
def test_group2_update_from_gemini_null_coercion_clamping_and_ext_merge():
    ev = PropertyEvaluation(
        company="mitsui",
        property_type="kodate",
        property_id=1,
        property_url="https://example.com/kodate/2864",
        visual_extended_attributes={"image_fetch_status": "ok", "existing_flag": True},
    )
    ev.update_from_gemini(
        {
            "plot_shape_type": None,
            "plot_shape_description": None,
            "maintenance_comment": None,
            "retaining_wall_risk": None,
            "demolition_difficulty": None,
            "utility_pole_risk": None,
            "stair_steepness": None,
            "indoor_washing_machine_space": None,
            "renovation_budget_tier": None,
            "road_width_est": 250.5,
            "frontage_length_est": 2500.0,
            "passage_width": -3.0,
            "ground_elevation_diff_m": -150.0,
            "water_leak_risk": None,
            "visual_extended_attributes": {"parking_car_count_realistic": 2},
        }
    )
    assert ev.plot_shape_type == "unknown"
    assert ev.plot_shape_description == ""
    assert ev.maintenance_comment == ""
    assert ev.retaining_wall_risk == "none"
    assert ev.demolition_difficulty == "medium"
    assert ev.utility_pole_risk == "none"
    assert ev.stair_steepness == "unknown"
    assert ev.indoor_washing_machine_space == "unknown"
    assert ev.renovation_budget_tier == "unknown"
    assert ev.water_leak_risk is None
    assert float(ev.road_width_est) == pytest.approx(99.99)
    assert float(ev.frontage_length_est) == pytest.approx(999.99)
    assert float(ev.passage_width) == pytest.approx(0.0)
    assert float(ev.ground_elevation_diff_m) == pytest.approx(-99.99)
    assert ev.visual_extended_attributes == {
        "image_fetch_status": "ok",
        "existing_flag": True,
        "parking_car_count_realistic": 2,
    }


# ---------------------------------------------------------------------------
# Group 3: apply_stage2_combined_result & mark_evaluation_no_images_completed
# ---------------------------------------------------------------------------
def test_group3_apply_stage2_sets_analyzed_at_and_rejects_unparseable_json():
    class _FakeEval:
        def __init__(self) -> None:
            self.id = 700
            self.analysis_status = "pending"
            self.analyzed_at = None
            self.visual_extended_attributes = {}
            self.saved = False

        def apply_image_analysis(self, payload: dict) -> None:
            self.payload = payload

        def save(self, update_fields=None) -> None:
            self.saved = True
            self.saved_fields = update_fields

    now = datetime.datetime(2027, 1, 2, 1, 0, tzinfo=datetime.UTC)
    ev_bad = _FakeEval()
    res_bad = bip.apply_stage2_combined_result(ev_bad, [], "not-json-at-all", now_dt=now)
    assert ev_bad.analysis_status == "pending"
    assert ev_bad.analyzed_at is None
    assert ev_bad.saved is False
    assert res_bad["analysis_status"] == "pending"

    ev_empty = _FakeEval()
    bip.apply_stage2_combined_result(ev_empty, [], "   ", now_dt=now)
    assert ev_empty.analysis_status == "pending"
    assert ev_empty.saved is False

    ev_ok = _FakeEval()
    res_ok = bip.apply_stage2_combined_result(
        ev_ok,
        [],
        json.dumps({"maintenance_score": 4.0}),
        now_dt=now,
    )
    assert ev_ok.analysis_status == "completed"
    assert ev_ok.analyzed_at == now
    assert ev_ok.saved is True
    assert res_ok["analysis_status"] == "completed"

    ev_no_img = _FakeEval()
    fetch_stage2_property_images.mark_evaluation_no_images_completed(ev_no_img)
    assert ev_no_img.analysis_status == "completed"
    assert ev_no_img.analyzed_at is not None
    assert "analyzed_at" in (ev_no_img.saved_fields or [])


# ---------------------------------------------------------------------------
# Group 4: run_stage2_image_batch failure states, inflight dedup, Exists, no double download
# ---------------------------------------------------------------------------
def test_group4_stage2_batch_failed_state_and_inflight_dedup_and_no_double_download():
    class _MemStorage:
        def __init__(self, initial: dict[str, bytes] | None = None) -> None:
            self.data = dict(initial or {})

        def download_bytes(self, key: str) -> bytes | None:
            return self.data.get(key)

        def upload_bytes(self, payload: bytes, key: str, content_type: str = "") -> bool:
            self.data[key] = payload
            return True

    # (a) Terminal failure state transitions GCS state to FAILED
    artifact_st = _MemStorage(
        {
            bip.BATCH_STATE_GCS_KEY: json.dumps(
                {"job_name": "batches/fail-1", "status": "SUBMITTED", "submitted_eval_ids": [1, 2]}
            ).encode("utf-8")
        }
    )
    fake_genai = MagicMock()
    fake_genai.Client.return_value.batches.get.return_value = SimpleNamespace(
        state="JOB_STATE_FAILED", error="boom"
    )
    with (
        patch.dict("os.environ", {"GEMINI_API_KEY": "dummy-key"}),
        patch("google.genai.Client", return_value=fake_genai.Client.return_value),
    ):
        rc = batch_mod.run_collect_step(artifact_storage=artifact_st, image_storage=_MemStorage())
    assert rc == 0
    updated_state = json.loads(artifact_st.data[bip.BATCH_STATE_GCS_KEY].decode("utf-8"))
    assert updated_state["status"] == "FAILED"

    # (b) submit_gemini_batch_job records submitted_eval_ids
    sub_storage = _MemStorage()
    sub_storage.bucket_name = "test-artifacts"
    fake_sub_client = SimpleNamespace(
        vertexai=True,
        batches=SimpleNamespace(create=lambda **kw: SimpleNamespace(name="batches/job-99")),
    )
    bip.submit_gemini_batch_job(
        [{"key": "eval-101", "request": {}}, {"key": "eval-202", "request": {}}],
        storage_manager=sub_storage,
        client=fake_sub_client,
        run_tag="20270102T000000Z",
    )
    saved_state = json.loads(sub_storage.data[bip.BATCH_STATE_GCS_KEY].decode("utf-8"))
    assert saved_state["submitted_eval_ids"] == [101, 202]

    # (c) In-flight SUBMITTED batch skips overwrite and excludes submitted_eval_ids
    args = batch_mod.parse_args(["--mode", "submit", "--batch-limit", "5"])
    ev3 = SimpleNamespace(id=303)
    img3 = SimpleNamespace(id=3003, local_path="properties/a/303.jpg")
    download_calls = {"count": 0}

    class _CountingImageStorage:
        bucket_name = "test-images"

        def download_bytes(self, key: str) -> bytes:
            download_calls["count"] += 1
            return _make_png_bytes()

    inflight_storage = _MemStorage(
        {
            bip.BATCH_STATE_GCS_KEY: json.dumps(
                {"job_name": "batches/active-1", "status": "SUBMITTED", "submitted_eval_ids": [101, 202]}
            ).encode("utf-8")
        }
    )
    with (
        patch.object(batch_mod, "_load_pending_evaluations_with_images", return_value=[(ev3, [img3])]) as mock_load,
        patch.object(batch_mod, "submit_gemini_batch_job") as mock_submit,
    ):
        res = batch_mod.run_free_tier_and_submit_step(
            args, artifact_storage=inflight_storage, image_storage=_CountingImageStorage()
        )
    assert res["batch_submitted"] == 0
    assert mock_load.call_args.kwargs.get("exclude_eval_ids") == {101, 202}
    mock_submit.assert_not_called()

    # (d) Free-tier apply reuses already downloaded bytes (no double GCS download)
    ft_args = batch_mod.parse_args(["--mode", "free-tier", "--free-tier-daily-limit", "1", "--batch-limit", "2"])
    ev1 = SimpleNamespace(id=1, property_url="https://example.com/1")
    ev2 = SimpleNamespace(id=2, property_url="https://example.com/2")
    img1 = SimpleNamespace(id=11, local_path="p/1.jpg")
    img2 = SimpleNamespace(id=22, local_path="p/2.jpg")
    counting_st = _CountingImageStorage()
    with (
        patch.object(
            batch_mod,
            "_load_pending_evaluations_with_images",
            return_value=[(ev1, [img1]), (ev2, [img2])],
        ),
        patch.object(
            batch_mod,
            "run_free_tier_stage2_analysis",
            return_value=({1: '{"maintenance_score": 4.0}'}, [], "completed_all"),
        ),
        patch.object(batch_mod, "_resolve_property_map_for_evals", return_value={}),
        patch.object(batch_mod.PropertyEvaluation.objects, "filter", return_value=[ev1]),
        patch.object(batch_mod.PropertyImage.objects, "filter") as mock_img_filter,
        patch.object(
            batch_mod,
            "apply_stage2_combined_result",
            return_value={"analysis_status": "completed"},
        ),
    ):
        mock_img_filter.return_value.exclude.return_value.order_by.return_value = [img1]
        res_ft = batch_mod.run_free_tier_and_submit_step(
            ft_args, artifact_storage=_MemStorage(), image_storage=counting_st
        )
    # Only 1 download (for ev1, capped at free_tier_daily_limit=1), NOT 2+1 double download!
    assert download_calls["count"] == 1
    assert res_ft["free_tier_applied"] == 1

    # (d2) Pipeline mode preserves overflow items beyond free_tier_daily_limit even if earlier free-tier item fails decode
    pipe_args = batch_mod.parse_args(["--mode", "pipeline", "--free-tier-daily-limit", "1", "--batch-limit", "2"])
    submitted_entries: list[dict] = []

    class _BadDecodeStorage:
        bucket_name = "test-images"

        def download_bytes(self, key: str) -> bytes:
            return b"not-a-valid-image" if key == "p/1.jpg" else _make_png_bytes()

    with (
        patch.object(
            batch_mod,
            "_load_pending_evaluations_with_images",
            return_value=[(ev1, [img1]), (ev2, [img2])],
        ),
        patch.object(
            batch_mod,
            "submit_gemini_batch_job",
            side_effect=lambda entries, **kw: (submitted_entries.extend(entries), {"count": len(entries), "job_name": "j"})[1],
        ),
        patch.dict("os.environ", {"GEMINI_FREE_TIER_API_KEY": "dummy-ft"}),
        patch("package.utils.batch_image_pipeline._build_free_tier_client", return_value=SimpleNamespace(models=SimpleNamespace())),
    ):
        res_pipe = batch_mod.run_free_tier_and_submit_step(
            pipe_args, artifact_storage=_MemStorage(), image_storage=_BadDecodeStorage()
        )
    assert res_pipe["batch_submitted"] == 1
    assert [e["key"] for e in submitted_entries] == ["eval-2"]

    # (e) _load_pending_evaluations_with_images uses Exists(OuterRef("pk"))
    mock_eval_qs = MagicMock()
    mock_eval_qs.annotate.return_value = mock_eval_qs
    mock_eval_qs.filter.return_value = mock_eval_qs
    mock_eval_qs.exclude.return_value = mock_eval_qs
    mock_eval_qs.order_by.return_value = []
    with (
        patch.object(batch_mod.PropertyImage.objects, "filter") as mock_img_f,
        patch.object(batch_mod.PropertyEvaluation.objects, "filter", return_value=mock_eval_qs),
        patch.object(batch_mod, "Exists", side_effect=lambda q: ("EXISTS", q)) as mock_exists,
    ):
        mock_img_f.return_value.exclude.return_value = "SUBQ"
        batch_mod._load_pending_evaluations_with_images(5, exclude_eval_ids={99})
    mock_exists.assert_called_once_with("SUBQ")
    mock_eval_qs.exclude.assert_called_once_with(id__in={99})


# ---------------------------------------------------------------------------
# Group 5: fetch_stage2_property_images Referer & cached 404/410 delist probe
# ---------------------------------------------------------------------------
def test_group5_fetch_stage2_referer_and_cached_404_probes_delist():
    captured_headers: dict[str, str] = {}

    class _Resp:
        status = 200

        def read(self) -> bytes:
            return b"ok"

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def _fake_urlopen(req, timeout=15):
        captured_headers.update({k.lower(): v for k, v in req.header_items()})
        return _Resp()

    with patch.object(fetch_stage2_property_images.urllib.request, "urlopen", side_effect=_fake_urlopen):
        res = fetch_stage2_property_images._http_get_result(
            "https://cdn.example.com/img.jpg",
            referer="https://example.com/detail/1",
        )
    assert res.status_code == 200
    assert captured_headers.get("referer") == "https://example.com/detail/1"

    # Cached URLs all returning 404 should probe property_url and mark delisted when 404
    ev = SimpleNamespace(
        id=10,
        company="mitsui",
        property_type="mansion",
        property_url="https://example.com/detail/gone",
        is_published=True,
        delisted_at=None,
        analysis_status="pending",
        visual_extended_attributes={},
        save=MagicMock(),
    )
    cached = SimpleNamespace(image_urls=[{"url": "https://cdn.example.com/gone1.jpg", "category": "exterior"}])
    fetched_urls: list[str] = []

    def _fake_fetcher(url: str):
        fetched_urls.append(url)
        return fetch_stage2_property_images.FetchResult(data=None, status_code=404, error="http_404")

    with patch.object(fetch_stage2_property_images.PropertyImageSource.objects, "filter") as mock_src:
        mock_src.return_value.first.return_value = cached
        saved = fetch_stage2_property_images.fetch_and_store_images_for_evaluation(
            ev,
            image_storage=SimpleNamespace(),
            http_fetcher=_fake_fetcher,
        )
    assert saved == 0
    assert fetched_urls == ["https://cdn.example.com/gone1.jpg", "https://example.com/detail/gone"]
    assert ev.is_published is False
    assert ev.visual_extended_attributes["image_fetch_status"] == "delisted"


# ---------------------------------------------------------------------------
# Group 6: Stage 2 NaN preservation for unanalyzed / no_images rows
# ---------------------------------------------------------------------------
def test_group6_stage2_nan_preservation_in_data_loader_and_inference():
    n_img = len(STAGE2_IMAGE_EVAL_DB_COLUMNS)
    base_img = [None] * n_img
    # Populate DB NOT NULL defaults as MySQL does for unanalyzed rows
    col_idx = {c: i for i, c in enumerate(STAGE2_IMAGE_EVAL_DB_COLUMNS)}
    base_img[col_idx["retaining_wall_risk"]] = "none"
    base_img[col_idx["demolition_difficulty"]] = "medium"
    base_img[col_idx["utility_pole_risk"]] = "none"
    base_img[col_idx["renovation_budget_tier"]] = "tier_medium"
    base_img[col_idx["visual_extended_attributes"]] = {}

    eval_map: dict = {}
    row_pending = (1, "https://x/pending", None, None, None, False, False, "", "", *base_img, "pending")
    row_no_img = (
        2,
        "https://x/noimg",
        None,
        None,
        None,
        False,
        False,
        "",
        "",
        *[
            {"image_fetch_status": "no_images"} if c == "visual_extended_attributes" else base_img[col_idx[c]]
            for c in STAGE2_IMAGE_EVAL_DB_COLUMNS
        ],
        "completed",
    )
    row_done = (3, "https://x/done", 4.0, 3.5, None, False, False, "", "", *base_img, "completed")
    _accumulate_eval_cache_rows([row_pending, row_no_img, row_done], eval_map, set(), set())

    assert all(np.isnan(v) for v in eval_map["https://x/pending"][2].values())
    assert len(eval_map["https://x/pending"][2]) == len(STAGE2_IMAGE_FULL_FEATURES)
    assert all(np.isnan(v) for v in eval_map["https://x/noimg"][2].values())
    assert eval_map["https://x/done"][2]["img_retaining_wall_risk_level"] == pytest.approx(0.0)
    assert eval_map["https://x/done"][2]["img_renovation_budget_level"] == pytest.approx(2.0)

    ev_pending = SimpleNamespace(
        analysis_status="pending",
        retaining_wall_risk="none",
        demolition_difficulty="medium",
        visual_extended_attributes={},
    )
    ev_no_img = SimpleNamespace(
        analysis_status="completed",
        retaining_wall_risk="none",
        visual_extended_attributes={"image_fetch_status": "no_images"},
    )
    ev_done = SimpleNamespace(
        analysis_status="completed",
        retaining_wall_risk="rc_legal",
        visual_extended_attributes={},
    )
    assert build_image_analysis_dict_from_eval(ev_pending) == {}
    assert build_image_analysis_dict_from_eval(ev_no_img) == {}
    assert build_image_analysis_dict_from_eval(ev_done)["retaining_wall_risk"] == "rc_legal"


# ---------------------------------------------------------------------------
# Group 7: send_recommendations bounded fallback & price drop subquery
# ---------------------------------------------------------------------------
def test_group7_send_recommendations_bounded_fallback_and_price_drop():
    src = Path(send_recommendations.__file__).read_text(encoding="utf-8")
    assert "exclude(id__in=seen_ids)" not in src
    assert "exclude(property_type__in=all_types)" in src
    assert 'drop_filters["recorded_at__gte"] = lookback_cutoff' in src


# ---------------------------------------------------------------------------
# Group 8: export_pickups_to_sheet bounded query & teacher_feedback priority
# ---------------------------------------------------------------------------
def test_group8_export_pickups_bounded_and_stage2_priority():
    src = Path(export_pickups_to_sheet.__file__).read_text(encoding="utf-8")
    assert "Q(evaluation_id__in=stage1_eval_ids)" not in src

    rows = [
        SimpleNamespace(
            evaluation_id=1,
            is_slack_notified=False,
            is_site_pickup=True,
            primary_pickup_track="asset_bargain",
            p10_discount_pct=15.0,
            _stage2_completed=False,
        ),
        SimpleNamespace(
            evaluation_id=2,
            is_slack_notified=False,
            is_site_pickup=True,
            primary_pickup_track="asset_bargain",
            p10_discount_pct=10.0,
            _stage2_completed=True,
        ),
        SimpleNamespace(
            evaluation_id=3,
            is_slack_notified=False,
            is_site_pickup=False,
            primary_pickup_track="",
            p10_discount_pct=30.0,
            _stage2_completed=False,
        ),
    ]
    picked = select_pickup_rows_for_export(rows, slack_limit=0, site_limit=3)
    assert [r.evaluation_id for r in picked] == [2, 1, 3]


# ---------------------------------------------------------------------------
# Group 9: Flow 2 DB persistence, daily_feedback & ML calibration wiring
# ---------------------------------------------------------------------------
def test_group9_flow2_db_model_import_save_and_ml_calibration(tmp_path):
    from package.ml.inference.model_registry import ModelRegistry
    from package.ml.inference.predictor import bulk_predict_with_p10, predict_both_stages
    from package.ml.training import artifacts, daily_feedback, pipeline
    from package.models.evaluation import PickupTeacherFeedback

    assert PickupTeacherFeedback._meta.db_table == "pickup_teacher_feedback"
    mig_path = (
        REPO_ROOT / "src" / "crawler" / "package" / "migrations" / "0091_add_pickup_teacher_feedback.py"
    )
    assert mig_path.exists()

    rec = TeacherFeedbackRecord(
        exported_date="2027-01-01",
        evaluation_id=999,
        pickup_source="both",
        primary_track="asset_bargain",
        property_type="invest_apartment",
        property_name="テストAP",
        address="東京都品川区",
        asking_price_man=5000.0,
        ml_predicted_price_man=8000.0,
        p10_discount_pct=20.0,
        property_url="https://example.com/ap/999",
        teacher_verdict="REJECT",
        teacher_score=30,
        teacher_fair_price_man=4500.0,
        failure_layer="ML_OVERESTIMATE",
        reason_tags=["ml_too_high"],
        teacher_summary="過大評価",
        suggested_rule="係数補正",
        sync_status="PATCHED",
    )
    rec_dup = TeacherFeedbackRecord(
        exported_date="2027-01-01",
        evaluation_id=999,
        pickup_source="both",
        primary_track="asset_bargain",
        property_type="invest_apartment",
        property_name="テスト一棟アパート更新",
        address="東京都港区1-1-1",
        asking_price_man=5000.0,
        ml_predicted_price_man=8000.0,
        p10_discount_pct=20.0,
        property_url="https://example.com/ap/999",
        teacher_verdict="REJECT",
        teacher_score=25,
        teacher_fair_price_man=4400.0,
        failure_layer="ML_OVERESTIMATE",
        reason_tags=["ml_too_high"],
        teacher_summary="過大評価(更新)",
        suggested_rule="係数補正",
        sync_status="PATCHED",
    )
    with patch.object(PickupTeacherFeedback.objects, "bulk_create") as mock_bc:
        saved = import_teacher_feedback.save_teacher_feedback_records_to_db([rec, rec_dup], batch_size=200)
    assert saved == 1
    mock_bc.assert_called_once()
    created_objs = mock_bc.call_args.args[0]
    assert len(created_objs) == 1
    assert created_objs[0].evaluation_id == 999
    assert created_objs[0].teacher_score == 25
    assert mock_bc.call_args.kwargs["update_conflicts"] is True
    assert mock_bc.call_args.kwargs["batch_size"] == 200
    assert "teacher_fair_price_man" in mock_bc.call_args.kwargs["update_fields"]

    # normalize_ml_property_type & compute_teacher_price_bias_table(..., normalize_ptype=True)
    assert daily_feedback.normalize_ml_property_type("invest_apartment") == "apartment"
    assert daily_feedback.normalize_ml_property_type("invest_kodate") == "kodate"
    teacher_rows = [
        {
            "property_type": "invest_apartment",
            "ml_predicted_price_man": 10000.0,
            "teacher_fair_price_man": 6000.0,
            "property_url": "https://example.com/ap/999",
            "failure_layer": "ML_OVERESTIMATE",
        }
        for _ in range(10)
    ]
    bias_tbl = daily_feedback.compute_teacher_price_bias_table(
        teacher_rows, min_samples=5, shrinkage=10.0, normalize_ptype=True
    )
    assert "apartment" in bias_tbl
    assert bias_tbl["apartment"]["global"] == pytest.approx(0.8, abs=0.01)

    hn_map = daily_feedback.build_teacher_hard_negative_error_map(teacher_rows)
    assert hn_map["https://example.com/ap/999"] == pytest.approx(0.4, abs=0.01)

    # load_previous_evaluation_feedback prefers ViewerActiveProperty PK-chunked paging
    from package.models.viewer import ViewerActiveProperty

    vap_chunks = [
        [(10, "https://example.com/m/1", 5000, 5500, "東京都", "港区")],
        [(20, "https://example.com/m/2", 4000, 4400, "東京都", "渋谷区")],
    ]
    vap_calls: list[int] = []

    def _fake_vap_filter(**kwargs):
        vap_calls.append(kwargs["evaluation_id__gt"])
        idx = len(vap_calls) - 1
        chunk = vap_chunks[idx] if idx < len(vap_chunks) else []
        mock_vqs = MagicMock()
        mock_vqs.order_by.return_value.values_list.return_value.__getitem__.return_value = chunk
        return mock_vqs

    orig_load_vap = daily_feedback._load_feedback_from_viewer_active
    with (
        patch.object(ViewerActiveProperty.objects, "filter", side_effect=_fake_vap_filter),
        patch.object(PropertyEvaluation.objects, "filter") as mock_pe_filter,
        patch.object(
            daily_feedback,
            "_load_feedback_from_viewer_active",
            side_effect=lambda aliases: orig_load_vap(aliases, chunk_size=1),
        ),
    ):
        err_map, records = daily_feedback.load_previous_evaluation_feedback("mansion")
    assert vap_calls == [0, 10, 20]
    mock_pe_filter.assert_not_called()
    assert len(records) == 2
    assert records[0]["area_key"] == "東京都_港区"
    assert err_map["https://example.com/m/1"] == pytest.approx(0.1, abs=0.01)
    assert err_map["https://example.com/m/2"] == pytest.approx(0.1, abs=0.01)

    # Fallback: when ViewerActiveProperty returns empty, use bounded 2-step PropertyEvaluation PK chunks
    mock_id_qs = MagicMock()
    mock_id_qs.order_by.return_value.values_list.return_value.__getitem__.return_value = [101, 102]
    mock_chunk_qs = MagicMock()
    mock_chunk_qs.values_list.return_value = [
        ("https://example.com/m/fb", 5000, 6000, 5500, "神奈川県", "横浜市")
    ]
    pe_filter_calls: list[dict] = []

    def _fake_pe_filter(**kwargs):
        pe_filter_calls.append(kwargs)
        return mock_id_qs if "analyzed_at__gte" in kwargs else mock_chunk_qs

    with (
        patch.object(daily_feedback, "_load_feedback_from_viewer_active", return_value=({}, [])),
        patch.object(PropertyEvaluation.objects, "filter", side_effect=_fake_pe_filter),
    ):
        fb_err_map, fb_records = daily_feedback.load_previous_evaluation_feedback("mansion")
    assert "analyzed_at__gte" in pe_filter_calls[0]
    assert pe_filter_calls[1]["id__in"] == [101, 102]
    assert pe_filter_calls[1]["price_man__gt"] == 0
    assert pe_filter_calls[1]["duplicate_of__isnull"] is True
    assert "updated_at__gte" not in pe_filter_calls[0]
    assert "actual_price__gt" not in pe_filter_calls[1]
    assert fb_records[0]["area_key"] == "神奈川県_横浜市"
    assert fb_err_map["https://example.com/m/fb"] == pytest.approx(0.1, abs=0.01)

    # apply_teacher_overestimate_dampening only dampens when pred > asking
    assert daily_feedback.apply_teacher_overestimate_dampening(4000.0, 5000.0, 0.7) == pytest.approx(4000.0)
    assert daily_feedback.apply_teacher_overestimate_dampening(10000.0, 5000.0, 0.7) == pytest.approx(8500.0)

    # artifacts persists teacher_price_bias_corrections.joblib
    assert "teacher_price_bias_corrections.joblib" in artifacts.DAILY_FEEDBACK_METADATA_FILES
    artifacts.save_metadata(
        str(tmp_path),
        {"mansion": {"first": {"lgbm": 1.0}}},
        {"mansion": {"first": 1.0}},
        teacher_price_bias_corrections={"mansion": {"global": 0.85, "areas": {}, "sample_count": 20}},
    )
    loaded_tb = joblib.load(tmp_path / "teacher_price_bias_corrections.joblib")
    assert loaded_tb["mansion"]["global"] == pytest.approx(0.85)

    # predictor applies both residual_bias_factor and teacher dampening (p10 <= pt)
    reg = ModelRegistry(model_dir=str(tmp_path))
    reg._residual_bias_corrections = {"mansion": {"global": 1.0, "areas": {}}}
    reg._teacher_price_bias_corrections = {"mansion": {"global": 0.8, "areas": {}}}
    fake_model = SimpleNamespace(
        predict=lambda df: np.full(len(df), np.log1p(200.0)),
    )
    reg.set_custom_models("mansion", "first", {"lgb": fake_model})
    reg.set_custom_weights({"mansion": {"first": {"lgb": 1.0}}})
    reg.set_custom_smearing_factors({"mansion": {"first": 1.0}})
    reg.set_custom_market_master({})
    reg.set_custom_location_encoders({})
    reg._p10_models[("mansion", "first_stage")] = None
    reg._p10_conformal = {"mansion": {"first": 0.0}}

    props = [{"property_type": "mansion", "price": 5000, "senyuMenseki": 50.0, "menseki": 50.0}]
    # Base prediction = 200 * 50 = 10000; dampening (0.8) => 5000 + (10000 - 5000) * 0.8 = 9000
    pts, p10s = bulk_predict_with_p10(props, stage="first", registry=reg)
    assert pts[0] == pytest.approx(9000, abs=5)
    assert p10s[0] <= pts[0]

    both = predict_both_stages(props, registry=reg)
    assert both[0][0] == pytest.approx(9000, abs=5)

    # pipeline helper merges teacher hard negatives into error feedback
    with (
        patch.object(pipeline, "load_previous_evaluation_feedback", return_value=({"u1": 0.25}, [])),
        patch.object(pipeline, "load_teacher_feedback_records", return_value=teacher_rows),
    ):
        merged_err = pipeline._collect_daily_feedback_for_ptype("apartment", {}, {})
    assert merged_err["u1"] == pytest.approx(0.25)
    assert merged_err["https://example.com/ap/999"] == pytest.approx(0.4, abs=0.01)


# ---------------------------------------------------------------------------
# Group 10: Terraform ignore_changes args & schedule ordering
# ---------------------------------------------------------------------------
def test_group10_terraform_args_ignore_changes_and_schedule_order():
    job_tf = (REPO_ROOT / "terraform" / "cloud_run_job.tf").read_text(encoding="utf-8")
    for res_name in (
        "crawler_pipeline_job",
        "resource_safety_net_job",
        "recrawl_anomalies_job",
        "stage2_image_batch_job",
        "teacher_sheet_export_job",
    ):
        marker = f'resource "google_cloud_run_v2_job" "{res_name}"'
        block = job_tf.split(marker, 1)[1].split('resource "google_cloud_run_v2_job"', 1)[0]
        assert "template[0].template[0].containers[0].args" in block, f"Missing args ignore_changes in {res_name}"

    scheduler_tf = (REPO_ROOT / "terraform" / "scheduler.tf").read_text(encoding="utf-8")
    teacher_sched = scheduler_tf.split('resource "google_cloud_scheduler_job" "teacher_sheet_export_daily_trigger"')[1]
    assert 'schedule         = "30 22 * * *"' in teacher_sched

    vars_tf = (REPO_ROOT / "terraform" / "variables.tf").read_text(encoding="utf-8")
    stage2_var = vars_tf.split('variable "stage2_image_batch_schedule_cron"')[1].split("}", 1)[0]
    assert 'default     = "40 22 * * *"' in stage2_var
