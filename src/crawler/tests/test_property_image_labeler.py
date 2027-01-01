"""
Round 4-B Phase 1 テスト (Issue #2799):
- PropertyImage モデルの新規 AI ラベルフィールド確認
- image_handler.clean_images で前面道路・擁壁写真が誤除外されないこと
- image_labeler (1物件1AIリクエスト, 10カテゴリ検証, ダミー値なし, 内訳集計)
"""

import io
import json
from types import SimpleNamespace

from PIL import Image

from package.models.evaluation import IMAGE_AI_LABEL_CHOICES, PropertyImage
from package.utils.image_handler import clean_images
from package.utils.image_labeler import (
    DEFAULT_IMAGE_LABEL_MODEL,
    VALID_IMAGE_AI_LABELS,
    label_property_images_with_flash_lite,
    parse_image_label_response,
    prepare_thumbnail_image,
    summarize_image_label_breakdown,
)


def _make_png_bytes(width: int = 800, height: int = 600, color: tuple[int, int, int] = (120, 150, 180)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buf, format="PNG")
    return buf.getvalue()


def test_property_image_model_has_ai_label_fields():
    field_names = {f.name for f in PropertyImage._meta.get_fields()}
    for expected in ("ai_label", "ai_label_confidence", "ai_labeled_at", "ai_label_model"):
        assert expected in field_names
    choice_keys = {k for k, _ in IMAGE_AI_LABEL_CHOICES}
    assert choice_keys == set(VALID_IMAGE_AI_LABELS)


def test_clean_images_keeps_front_road_and_retaining_wall_while_rejecting_map():
    raw = [
        {"url": "https://example.com/road.jpg", "label": "前面道路含む現地写真"},
        {"url": "https://example.com/wall.jpg", "label": "擁壁・接道状況"},
        {"url": "https://example.com/map.jpg", "label": "現地案内図"},
        {"url": "https://example.com/logo.png", "label": "会社ロゴ"},
    ]
    cleaned = clean_images(raw)
    urls = [c["url"] for c in cleaned]
    assert "https://example.com/road.jpg" in urls
    assert "https://example.com/wall.jpg" in urls
    assert "https://example.com/map.jpg" not in urls
    assert "https://example.com/logo.png" not in urls
    assert all(c["category"] == "exterior" for c in cleaned)


def test_prepare_thumbnail_image_resizes_and_handles_invalid_bytes():
    raw = _make_png_bytes(1600, 1200)
    thumb = prepare_thumbnail_image(raw, max_side=512)
    assert thumb is not None
    assert max(thumb.size) <= 512
    assert prepare_thumbnail_image(b"not-an-image") is None
    assert prepare_thumbnail_image(b"") is None


def test_parse_image_label_response_validates_and_avoids_dummy_labels():
    payload = json.dumps(
        [
            {"index": 0, "label": "plot_plan", "confidence": 0.96},
            {"index": 1, "label": "invalid_unknown_label", "confidence": 0.8},
            {"index": 2, "label": "retaining_wall_or_slope", "confidence": 1.5},
            {"index": 99, "label": "floor_plan", "confidence": 0.9},
        ]
    )
    fenced = f"```json\n{payload}\n```"
    parsed = parse_image_label_response(fenced, expected_count=3)
    assert parsed[0] == {"index": 0, "label": "plot_plan", "confidence": 0.96}
    # 不正ラベルはダミー値補完せず空文字・None のまま
    assert parsed[1] == {"index": 1, "label": "", "confidence": None}
    assert parsed[2] == {"index": 2, "label": "retaining_wall_or_slope", "confidence": 1.0}


def test_label_property_images_single_call_for_multiple_images():
    calls = []

    class _DummyModels:
        def generate_content(self, **kwargs):
            calls.append(kwargs)
            resp_json = json.dumps(
                [
                    {"index": 0, "label": "plot_plan", "confidence": 0.92},
                    {"index": 1, "label": "front_road_and_access", "confidence": 0.88},
                ]
            )
            return SimpleNamespace(text=resp_json)

    dummy_client = SimpleNamespace(models=_DummyModels())
    img1 = _make_png_bytes(600, 400, (10, 20, 30))
    img2 = _make_png_bytes(600, 400, (40, 50, 60))

    # 途中に壊れたバイト列が混ざっても元のインデックスを維持し、API コールは 1 回のみ
    results, used_model = label_property_images_with_flash_lite(
        [img1, b"broken", img2],
        client=dummy_client,
    )
    assert len(calls) == 1
    assert used_model == DEFAULT_IMAGE_LABEL_MODEL
    assert calls[0]["model"] == DEFAULT_IMAGE_LABEL_MODEL
    assert results[0]["label"] == "plot_plan"
    assert results[1]["label"] == ""
    assert results[1]["confidence"] is None
    assert results[2]["label"] == "front_road_and_access"


def test_summarize_image_label_breakdown():
    rows = [
        {"ai_label": "plot_plan", "category": "plot_plan", "property_type": "tochi"},
        {"ai_label": "front_road_and_access", "category": "interior", "property_type": "kodate"},
        {"ai_label": "noise_or_surroundings", "category": "interior", "property_type": "kodate"},
        {"ai_label": "", "category": "exterior", "property_type": "mansion"},
    ]
    summary = summarize_image_label_breakdown(rows)
    assert summary["total_images"] == 4
    assert summary["labeled_images"] == 3
    assert summary["unlabeled_images"] == 1
    assert summary["overall_counts"]["plot_plan"] == 1
    assert summary["overall_pct"]["plot_plan"] == 25.0
    assert summary["by_property_type"]["kodate"]["front_road_and_access"] == 1
    assert summary["legacy_category_vs_ai_label"]["interior"]["front_road_and_access"] == 1
