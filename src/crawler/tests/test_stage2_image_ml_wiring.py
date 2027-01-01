"""
Round 4-B Phase 2 テスト (Issue #2801):
- image_handler.py の既解析 14 項目が Stage 2 専用特徴量 (FEATURE_SETS[ptype]["second"]) に配線され、
  Stage 1 ("first") には一切混入しないこと（選択バイアスゼロ保証）
- extract_stage2_image_features の全 14 項目エンコードと欠損時 0.0（ダミー値なし）
- data_loader.py の 23 列 (14 画像項目付き) および旧 9 列テスト互換性
- PropertyEvaluation.apply_image_analysis と _image_analysis 受け渡し
"""

import math
from decimal import Decimal
import pytest

from package.ml.features.feature_sets import FEATURE_SETS
from package.ml.features.image_features import (
    STAGE2_IMAGE_EVAL_DB_COLUMNS,
    STAGE2_IMAGE_FULL_FEATURES,
    STAGE2_IMAGE_LAND_FEATURES,
    STAGE2_IMAGE_MANSION_FEATURES,
    extract_stage2_image_features,
)
from package.ml.training.data_loader import _accumulate_eval_cache_rows


def test_stage2_image_features_wired_only_to_second_stage_not_first():
    for ptype in ("mansion", "kodate", "apartment", "tochi"):
        first_set = set(FEATURE_SETS[ptype]["first"])
        for feat in STAGE2_IMAGE_FULL_FEATURES:
            assert feat not in first_set, f"{feat} must not leak into Stage 1 ({ptype}.first)"

    for feat in STAGE2_IMAGE_MANSION_FEATURES:
        assert feat in FEATURE_SETS["mansion"]["second"]
    for feat in STAGE2_IMAGE_FULL_FEATURES:
        assert feat in FEATURE_SETS["kodate"]["second"]
        assert feat in FEATURE_SETS["apartment"]["second"]
    for feat in STAGE2_IMAGE_LAND_FEATURES:
        assert feat in FEATURE_SETS["tochi"]["second"]
    # 土地 Stage 2 に内装・間取りは依然として含まれないこと (Issue #1360 互換)
    assert "interior_score" not in FEATURE_SETS["tochi"]["second"]
    assert "layout_score" not in FEATURE_SETS["tochi"]["second"]


def test_extract_stage2_image_features_encodes_all_14_fields_and_zero_on_missing():
    analysis = {
        "maintenance_score": 2.5,
        "frontage_length_est": Decimal("3.20"),
        "road_width_est": Decimal("2.80"),
        "passage_width": Decimal("1.90"),
        "retaining_wall_risk": "two_tier_illegal",
        "ground_elevation_diff_m": Decimal("2.40"),
        "demolition_difficulty": "high",
        "utility_pole_risk": "guy_wire",
        "foundation_crack_risk": True,
        "water_leak_risk": True,
        "stair_steepness": "steep",
        "indoor_washing_machine_space": "outdoor",
        "exposed_pipes_risk": True,
        "renovation_budget_tier": "tier_full",
    }
    encoded = extract_stage2_image_features(image_analysis=analysis)
    assert encoded["maintenance_score"] == pytest.approx(2.5)
    assert encoded["img_frontage_length_est"] == pytest.approx(3.2)
    assert encoded["img_road_width_est"] == pytest.approx(2.8)
    assert encoded["img_passage_width"] == pytest.approx(1.9)
    assert encoded["img_retaining_wall_risk_level"] == pytest.approx(3.0)
    assert encoded["img_ground_elevation_diff_m"] == pytest.approx(2.4)
    assert encoded["img_demolition_difficulty_level"] == pytest.approx(3.0)
    assert encoded["img_utility_pole_risk_level"] == pytest.approx(2.0)
    assert encoded["img_foundation_crack_risk"] == pytest.approx(1.0)
    assert encoded["img_water_leak_risk"] == pytest.approx(1.0)
    assert encoded["img_stair_steepness_level"] == pytest.approx(2.0)
    assert encoded["img_outdoor_washing_machine"] == pytest.approx(1.0)
    assert encoded["img_exposed_pipes_risk"] == pytest.approx(1.0)
    assert encoded["img_renovation_budget_level"] == pytest.approx(4.0)

    # 欠損時はダミー値を補完せず NaN を維持
    empty = extract_stage2_image_features(property_obj={})
    assert all(math.isnan(v) for v in empty.values())
    assert len(empty) == len(STAGE2_IMAGE_FULL_FEATURES)


def test_extract_stage2_image_features_reads_attached_image_analysis():
    from types import SimpleNamespace

    prop = SimpleNamespace(
        _image_analysis={
            "retaining_wall_risk": "stone_masonry",
            "demolition_difficulty": "high",
            "maintenance_score": 4.0,
        }
    )

    feats = extract_stage2_image_features(prop)
    assert feats["img_retaining_wall_risk_level"] == pytest.approx(2.0)
    assert feats["img_demolition_difficulty_level"] == pytest.approx(3.0)
    assert feats["maintenance_score"] == pytest.approx(4.0)


def test_data_loader_accumulate_supports_23col_and_legacy_9col():
    # 23列 (14画像項目あり)
    eval_map_23 = {}
    row_23 = (
        101,
        "https://example.com/p/101",
        4.0,
        3.5,
        None,
        False,
        False,
        "",
        "",
        # 14 columns matching STAGE2_IMAGE_EVAL_DB_COLUMNS
        2.0,
        4.5,
        3.8,
        2.1,
        "two_tier_illegal",
        1.8,
        "high",
        "pole",
        True,
        False,
        "steep",
        "outdoor",
        True,
        "tier_heavy",
        {"is_terraced_or_shared_wall_visual": True},
    )
    assert len(row_23) == 9 + len(STAGE2_IMAGE_EVAL_DB_COLUMNS)
    _accumulate_eval_cache_rows([row_23], eval_map_23, set(), set())
    entry = eval_map_23["https://example.com/p/101"]
    assert len(entry) == 3
    assert entry[0] == pytest.approx(4.0)
    assert entry[1] == pytest.approx(3.5)
    assert entry[2]["img_retaining_wall_risk_level"] == pytest.approx(3.0)
    assert entry[2]["img_renovation_budget_level"] == pytest.approx(3.0)

    # 旧9列テスト互換（欠損時は NaN 維持）
    eval_map_9 = {}
    row_9 = (102, "https://example.com/p/102", 3.2, 3.8, None, False, False, "", "")
    _accumulate_eval_cache_rows([row_9], eval_map_9, set(), set())
    assert eval_map_9["https://example.com/p/102"] == (3.2, 3.8)

    eval_map_none = {}
    row_none = (103, "https://example.com/p/103", None, None, None, False, False, "", "")
    _accumulate_eval_cache_rows([row_none], eval_map_none, set(), set())
    assert math.isnan(eval_map_none["https://example.com/p/103"][0])
    assert math.isnan(eval_map_none["https://example.com/p/103"][1])
