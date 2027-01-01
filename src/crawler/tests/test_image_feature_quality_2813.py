"""
Issue #2813 テスト:
- OpenCV の実土地面積 (land_area_m2) スケール換算 & 画像不在時のダミー 3.5 廃止
- image_handler.py の楽観デフォルト廃止 (None/unknown) & 拡張14視覚属性パース & ai_label バランス選抜
- PropertyEvaluation.visual_extended_attributes & Stage 2 特徴量エンコード（Stage 1 非混入）
"""

import json

from PIL import Image, ImageDraw
import pytest

from package.ml.features.feature_sets import FEATURE_SETS
from package.ml.features.image_features import (
    STAGE2_IMAGE_FULL_FEATURES,
    extract_stage2_image_features,
)
from package.models.evaluation import PropertyEvaluation
from package.utils.image_handler import (
    _default_image_analysis_result,
    _parse_gemini_analysis_response,
    select_balanced_images_for_analysis,
)
from package.utils.opencv_image_analyzer import (
    _extract_primary_lot_vertices,
    _pil_to_rgb_array,
    analyze_pil_images_with_opencv,
)


def _make_flagpole_plot_image() -> Image.Image:
    img = Image.new("RGB", (300, 300), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    # 矩形の宅地
    draw.rectangle([60, 60, 240, 240], fill=(220, 230, 240), outline=(0, 0, 0), width=4)
    return img


def test_opencv_real_land_area_scaling_and_no_dummy_35():
    empty_res = analyze_pil_images_with_opencv([])
    assert empty_res["interior_score"] is None
    assert empty_res["layout_score"] is None
    assert empty_res["maintenance_score"] is None

    img = _make_flagpole_plot_image()
    rgb = _pil_to_rgb_array(img)
    verts_100 = _extract_primary_lot_vertices(rgb, land_area_m2=100.0)
    verts_400 = _extract_primary_lot_vertices(rgb, land_area_m2=400.0)
    assert verts_100 is not None and verts_400 is not None
    # 面積が4倍なら線寸法は2倍にスケールされること
    span_100 = max(p[0] for p in verts_100) - min(p[0] for p in verts_100)
    span_400 = max(p[0] for p in verts_400) - min(p[0] for p in verts_400)
    assert span_400 / span_100 == pytest.approx(2.0, rel=0.05)


def test_image_handler_no_optimistic_defaults_and_parses_extended_14_attrs():
    default = _default_image_analysis_result()
    assert default["interior_score"] is None
    assert default["layout_score"] is None
    assert default["maintenance_score"] is None
    assert default["demolition_difficulty"] == "unknown"
    assert default["renovation_budget_tier"] == "unknown"

    payload = json.dumps(
        {
            "interior_score": 2.0,
            "layout_score": None,
            "maintenance_score": 2.5,
            "ground_elevation_diff_m": -1.5,
            "retaining_wall_risk": "two_tier_illegal",
            "flagpole_alley_length_m": 18.0,
            "parking_car_count_realistic": 0,
            "has_setback_or_private_road_note": True,
            "usable_flat_land_ratio": 0.65,
            "is_terraced_or_shared_wall_visual": True,
            "elevation_access_type": "below_road",
            "adjacent_nuisance_visible": ["cemetery", "cliff_behind"],
            "common_area_management_grade": 1.5,
            "has_3point_unit_bath": True,
            "has_windowless_bedroom": True,
            "has_legacy_plumbing_fixture": True,
            "view_blockage_severity": "wall_adjacent",
            "has_clutter_or_mold_or_tilt": True,
            "visual_text_contradiction_flags": ["claimed_flat_but_retaining_wall"],
        }
    )
    parsed = _parse_gemini_analysis_response(payload, default)
    assert parsed["interior_score"] == pytest.approx(2.0)
    assert parsed["layout_score"] is None
    assert parsed["ground_elevation_diff_m"] == pytest.approx(-1.5)
    ext = parsed["visual_extended_attributes"]
    assert ext["flagpole_alley_length_m"] == pytest.approx(18.0)
    assert ext["is_terraced_or_shared_wall_visual"] is True
    assert ext["elevation_access_type"] == "below_road"
    assert ext["adjacent_nuisance_visible"] == ["cemetery", "cliff_behind"]
    assert ext["has_3point_unit_bath"] is True
    assert ext["view_blockage_severity"] == "wall_adjacent"

    # Stage 2 特徴量エンコード確認 & Stage 1 非混入確認
    feats = extract_stage2_image_features(image_analysis=parsed)
    assert feats["img_ground_elevation_diff_m"] == pytest.approx(-1.5)
    assert feats["img_flagpole_alley_length_m"] == pytest.approx(18.0)
    assert feats["img_is_terraced_visual"] == pytest.approx(1.0)
    assert feats["img_is_below_road"] == pytest.approx(1.0)
    assert feats["img_adjacent_nuisance_count"] == pytest.approx(2.0)
    assert feats["img_has_3point_unit_bath"] == pytest.approx(1.0)
    assert feats["img_view_blockage_level"] == pytest.approx(2.0)
    assert feats["img_contradiction_count"] == pytest.approx(1.0)
    assert "img_is_terraced_visual" not in FEATURE_SETS["kodate"]["first"]
    assert "img_is_terraced_visual" in FEATURE_SETS["kodate"]["second"]
    assert len(STAGE2_IMAGE_FULL_FEATURES) == 28


def test_select_balanced_images_excludes_noise_and_balances_ai_labels():
    images = [
        {"url": "https://a/noise1.jpg", "ai_label": "noise_or_surroundings", "category": "interior"},
        {"url": "https://a/liv1.jpg", "ai_label": "interior_living", "category": "interior"},
        {"url": "https://a/liv2.jpg", "ai_label": "interior_living", "category": "interior"},
        {"url": "https://a/road.jpg", "ai_label": "front_road_and_access", "category": "exterior"},
        {"url": "https://a/plot.jpg", "ai_label": "plot_plan", "category": "plot_plan"},
        {"url": "https://a/wall.jpg", "ai_label": "retaining_wall_or_slope", "category": "exterior"},
        {"url": "https://a/floor.jpg", "ai_label": "floor_plan", "category": "layout"},
    ]
    picked = select_balanced_images_for_analysis(images, max_images=4)
    urls = [p["url"] for p in picked]
    assert "https://a/noise1.jpg" not in urls
    assert urls == [
        "https://a/plot.jpg",
        "https://a/floor.jpg",
        "https://a/road.jpg",
        "https://a/wall.jpg",
    ]


def test_property_evaluation_has_visual_extended_attributes_field():
    field_names = {f.name for f in PropertyEvaluation._meta.get_fields()}
    assert "visual_extended_attributes" in field_names
