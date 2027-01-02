"""
Issue #2812: 無料枠優先＋Gemini Batch API (50% OFF) 統一 Stage 2 画像パイプライン・
サイトスコープ分離・配信可能状態ゲート・教師シート 200 件出力の TDD テスト。
"""

from __future__ import annotations

import io
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from package.utils.batch_image_pipeline import (
    BATCH_STATE_GCS_KEY,
    DEFAULT_BATCH_MODEL,
    DEFAULT_FREE_TIER_FALLBACK_MODEL,
    DEFAULT_FREE_TIER_MODEL,
    DELIVERABLE_ANALYSIS_STATUS,
    apply_stage2_combined_result,
    build_batch_request_entry,
    build_combined_stage2_prompt,
    build_gcs_uri,
    is_deliverable_stage2_evaluation,
    is_quota_exhausted_error,
    parse_batch_output_jsonl,
    parse_combined_stage2_response,
    run_free_tier_stage2_analysis,
    submit_gemini_batch_job,
    write_batch_jsonl,
)
from package.utils.crawl_jobs import LOCAL_IMAGE_FETCH_COMPANIES, is_local_image_fetch_company
from scripts.ops.export_pickups_to_sheet import parse_args as parse_export_args
from scripts.ops.fetch_stage2_property_images import (
    compress_image_to_jpeg,
    matches_site_scope,
)


def _make_png_bytes(width: int = 800, height: int = 600) -> bytes:
    img = Image.new("RGB", (width, height), (240, 240, 240))
    px = img.load()
    assert px is not None
    for y in range(height):
        for x in range(width):
            px[x, y] = ((x * 255) // width, (y * 255) // height, ((x + y) * 127) // (width + height))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_site_scope_ssot_separates_local_and_cloud_companies():
    for local_co in ("kenbiya", "athome", "homes", "smtrc", "keikyu", "reguide", "ietan", "haseko", "adcast", "toho"):
        assert local_co in LOCAL_IMAGE_FETCH_COMPANIES
        assert is_local_image_fetch_company(local_co) is True
        assert matches_site_scope(local_co, "local") is True
        assert matches_site_scope(local_co, "cloud") is False
        assert matches_site_scope(local_co, "all") is True

    for cloud_co in ("mitsui", "sumifu", "tokyu", "nomura", "misawa", "mizuho", "sekisui"):
        assert is_local_image_fetch_company(cloud_co) is False
        assert matches_site_scope(cloud_co, "cloud") is True
        assert matches_site_scope(cloud_co, "local") is False
        assert matches_site_scope(cloud_co, "all") is True


def test_compress_image_to_jpeg_resizes_to_512px():
    raw = _make_png_bytes(1024, 768)
    compressed = compress_image_to_jpeg(raw, max_side=512, quality=80)
    assert compressed is not None
    with Image.open(io.BytesIO(compressed)) as out_img:
        assert out_img.format == "JPEG"
        assert max(out_img.size) <= 512


def test_combined_prompt_and_response_parser_strict_zero_dummy():
    prompt = build_combined_stage2_prompt(3)
    assert "image_labels" in prompt
    assert "plot_plan" in prompt
    assert "flagpole_alley_length_m" in prompt

    payload = {
        "image_labels": [
            {"index": 0, "label": "plot_plan", "confidence": 0.96},
            {"index": 1, "label": "invalid_category_xyz", "confidence": 0.9},
            {"index": 2, "label": "retaining_wall_or_slope", "confidence": 0.88},
        ],
        "maintenance_score": 2.5,
        "retaining_wall_risk": "stone_masonry",
        "ground_elevation_diff_m": 2.4,
        "flagpole_alley_length_m": 14.5,
        "parking_car_count_realistic": 1,
        "has_3point_unit_bath": True,
        "visual_text_contradiction_flags": ["stairs_not_mentioned"],
    }
    labels, analysis = parse_combined_stage2_response(json.dumps(payload, ensure_ascii=False), 3)
    assert labels[0] == {"index": 0, "label": "plot_plan", "confidence": 0.96}
    assert labels[1] == {"index": 1, "label": "", "confidence": None}
    assert labels[2] == {"index": 2, "label": "retaining_wall_or_slope", "confidence": 0.88}
    assert analysis["maintenance_score"] == pytest.approx(2.5)
    assert analysis["retaining_wall_risk"] == "stone_masonry"
    assert analysis["interior_score"] is None
    assert analysis["visual_extended_attributes"]["flagpole_alley_length_m"] == pytest.approx(14.5)
    assert analysis["visual_extended_attributes"]["has_3point_unit_bath"] is True


def test_batch_jsonl_build_write_and_parse_roundtrip(tmp_path: Path):
    uri = build_gcs_uri("realestate-property-images-sumifu-prod", "properties/mitsui/eval_42/00_abc.jpg")
    assert uri == "gs://realestate-property-images-sumifu-prod/properties/mitsui/eval_42/00_abc.jpg"

    entry = build_batch_request_entry(42, [uri])
    assert entry["key"] == "eval-42"
    parts = entry["request"]["contents"][0]["parts"]
    assert parts[1]["fileData"]["fileUri"] == uri

    out_file = tmp_path / "batch_in.jsonl"
    assert write_batch_jsonl([entry], out_file) == 1
    assert out_file.read_text(encoding="utf-8").strip().startswith("{")

    batch_out_line = json.dumps(
        {
            "key": "eval-42",
            "response": {
                "candidates": [
                    {"content": {"parts": [{"text": '{"maintenance_score": 4.0, "image_labels": []}'}]}}
                ]
            },
        }
    )
    parsed = parse_batch_output_jsonl([batch_out_line, "", "not-json"])
    assert 42 in parsed
    assert '"maintenance_score": 4.0' in parsed[42]


def test_free_tier_stops_on_quota_exhausted_and_spills_remaining_to_batch():
    assert is_quota_exhausted_error(RuntimeError("429 RESOURCE_EXHAUSTED: quota exceeded")) is True
    assert is_quota_exhausted_error(ValueError("unrelated error")) is False

    img_bytes = _make_png_bytes(400, 300)
    items = [
        {"evaluation_id": 101, "image_bytes_list": [img_bytes]},
        {"evaluation_id": 102, "image_bytes_list": [img_bytes]},
        {"evaluation_id": 103, "image_bytes_list": [img_bytes]},
    ]

    class _FakeModels:
        def __init__(self) -> None:
            self.calls = 0

        def generate_content(self, *, model: str, contents: list):
            self.calls += 1
            if self.calls == 2:
                raise RuntimeError("429 RESOURCE_EXHAUSTED: free tier RPD limit")
            return SimpleNamespace(text='{"maintenance_score": 3.0, "image_labels": [{"index": 0, "label": "exterior_building", "confidence": 0.9}]}')

    fake_client = SimpleNamespace(models=_FakeModels())
    completed, remaining, reason = run_free_tier_stage2_analysis(
        items,
        client=fake_client,
        daily_limit=10,
        min_interval_sec=0.0,
    )
    assert reason == "quota_exhausted"
    assert list(completed.keys()) == [101]
    assert [r["evaluation_id"] for r in remaining] == [102, 103]


def test_apply_stage2_combined_result_marks_deliverable_and_updates_labels():
    class _FakeImage:
        def __init__(self) -> None:
            self.ai_label = ""
            self.ai_label_confidence = None
            self.ai_labeled_at = None
            self.ai_label_model = ""
            self.saved_fields = None

        def save(self, update_fields=None):
            self.saved_fields = update_fields

    class _FakeEval:
        def __init__(self) -> None:
            self.id = 555
            self.analysis_status = "pending"
            self.applied_payload: dict | None = None
            self.saved = False

        def apply_image_analysis(self, payload: dict) -> None:
            self.applied_payload = payload

        def save(self) -> None:
            self.saved = True

    ev = _FakeEval()
    assert is_deliverable_stage2_evaluation(ev) is False

    img0, img1 = _FakeImage(), _FakeImage()
    resp_json = json.dumps(
        {
            "image_labels": [
                {"index": 0, "label": "plot_plan", "confidence": 0.92},
                {"index": 1, "label": "exterior_building", "confidence": 0.85},
            ],
            "maintenance_score": 4.2,
            "retaining_wall_risk": "none",
            "parking_car_count_realistic": 2,
        }
    )
    summary = apply_stage2_combined_result(
        ev,
        [img0, img1],
        resp_json,
        image_bytes_list=[_make_png_bytes(400, 300), _make_png_bytes(400, 300)],
        land_area_m2=150.0,
        model_name="gemini-2.5-flash-lite",
    )
    assert summary["labeled_images"] == 2
    assert img0.ai_label == "plot_plan"
    assert img1.ai_label == "exterior_building"
    assert ev.analysis_status == DELIVERABLE_ANALYSIS_STATUS
    assert is_deliverable_stage2_evaluation(ev) is True
    assert ev.saved is True
    assert ev.applied_payload is not None
    assert 2.5 <= ev.applied_payload["maintenance_score"] <= 4.5
    assert ev.applied_payload["visual_extended_attributes"]["parking_car_count_realistic"] == 2


def test_submit_gemini_batch_job_uploads_jsonl_and_state():
    assert DEFAULT_FREE_TIER_MODEL == "gemini-3.5-flash-lite"
    assert DEFAULT_BATCH_MODEL == "gemini-3.5-flash-lite"

    uploaded: dict[str, bytes] = {}
    captured: dict[str, object] = {}

    class _FakeStorage:
        bucket_name = "realestate-artifacts-sumifu-prod"

        def upload_bytes(self, data: bytes, key: str, content_type: str = "") -> bool:
            uploaded[key] = data
            return True

    class _FakeFiles:
        def upload(self, *, file: str, config: dict):
            captured["uploaded_file_exists"] = Path(file).exists()
            captured["upload_config"] = config
            return SimpleNamespace(name="files/stage2-batch-001")

    class _FakeBatches:
        def create(self, *, model: str, src: str, config: dict):
            captured["batch_model"] = model
            captured["batch_src"] = src
            return SimpleNamespace(name="batches/stage2-test-001")

    fake_client = SimpleNamespace(vertexai=False, files=_FakeFiles(), batches=_FakeBatches())
    raw_img = _make_png_bytes(400, 300)
    entry = build_batch_request_entry(99, image_bytes_list=[raw_img])
    parts = entry["request"]["contents"][0]["parts"]
    assert "inlineData" in parts[1]
    assert parts[1]["inlineData"]["mimeType"] == "image/jpeg"
    assert len(parts[1]["inlineData"]["data"]) > 20

    res = submit_gemini_batch_job([entry], storage_manager=_FakeStorage(), client=fake_client, run_tag="20270101T000000Z")
    assert res["submitted"] is True
    assert res["job_name"] == "batches/stage2-test-001"
    assert res["input_file_name"] == "files/stage2-batch-001"
    assert captured["uploaded_file_exists"] is True
    assert captured["batch_src"] == "files/stage2-batch-001"
    assert captured["batch_model"] == "gemini-3.5-flash-lite"
    assert BATCH_STATE_GCS_KEY in uploaded
    state = json.loads(uploaded[BATCH_STATE_GCS_KEY].decode("utf-8"))
    assert state["request_count"] == 1
    assert state["input_file_name"] == "files/stage2-batch-001"
    assert state["status"] == "SUBMITTED"


def test_free_tier_404_model_falls_back_to_31_flash_lite():
    img_bytes = _make_png_bytes(400, 300)
    items = [{"evaluation_id": 201, "image_bytes_list": [img_bytes]}]
    seen_models: list[str] = []

    class _FakeModels:
        def generate_content(self, *, model: str, contents: list):
            seen_models.append(model)
            if model == DEFAULT_FREE_TIER_MODEL:
                raise RuntimeError("404 NOT_FOUND: model not found on v1")
            return SimpleNamespace(text='{"maintenance_score": 3.5, "image_labels": []}')

    fake_client = SimpleNamespace(models=_FakeModels())
    completed, remaining, reason = run_free_tier_stage2_analysis(
        items,
        client=fake_client,
        daily_limit=5,
        min_interval_sec=0.0,
    )
    assert seen_models == [DEFAULT_FREE_TIER_MODEL, DEFAULT_FREE_TIER_FALLBACK_MODEL]
    assert 201 in completed
    assert remaining == []
    assert reason == "completed_all"


def test_export_pickups_to_sheet_defaults_to_200_total():
    args = parse_export_args([])
    assert args.slack_limit + args.site_limit + args.near_miss_limit + args.random_limit == 200
