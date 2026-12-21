"""
Issue #2352: 位置指定なし・市街化調整区域・崖地擁壁高低差エリアの3層防御ユニットテスト
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from package.ml.evaluation.record_builder import populate_text_risks
from package.ml.features.land_valuation_extras import LandValuationContext, extract_land_valuation_extras
from package.ml.features.legal_furuya import extract_legal_and_furuya_features
from package.ml.features.parsers import parse_road_type_features
from package.utils.gsi_dem_terrain import (
    DemTerrainFeatures,
    compute_station_elevation_diff,
    compute_terrain_from_grid,
    reset_dem_cache,
    seed_dem_cache_entry,
    seed_station_elevation_cache,
)
from package.utils.mlit_gis_zones import (
    GisZoneAssessment,
    classify_gsi_hazard_rgba,
    lookup_gis_zone_assessment,
    reset_gis_zone_cache,
    seed_gis_zone_cache_entry,
)
from package.utils.text_risk_analyzer import analyze_text_risks
from scripts.ops.send_recommendations import (
    _evaluate_candidate,
    _get_saved_ai_exclusion_reason,
    is_non_rebuildable_property,
    is_retaining_wall_property,
    is_severe_cliff_or_hazard_property,
    is_urbanization_control_area_property,
)


@pytest.fixture(autouse=True)
def _clean_caches():
    reset_dem_cache()
    reset_gis_zone_cache()
    yield
    reset_dem_cache()
    reset_gis_zone_cache()


# ---------------------------------------------------------------------------
# Layer 1: 位置指定なしバグ修正・市街化調整区域・推薦除外ゲート
# ---------------------------------------------------------------------------


class TestLayer1RoadAndZoningFixes:
    def test_parse_road_type_non_designated_road_bug_fixed(self):
        res = parse_road_type_features("私道（位置指定なし）")
        assert res["road_type_score"] == 0.45
        assert res["is_non_designated_road"] == 1.0
        assert res["is_private_road"] == 1.0
        assert res["is_public_road"] == 0.0

    def test_parse_road_type_designated_road_remains_high(self):
        res = parse_road_type_features("私道（位置指定あり）")
        assert res["road_type_score"] == 0.95
        assert res["is_non_designated_road"] == 0.0

    def test_parse_road_type_negated_non_designated_not_penalized(self):
        res = parse_road_type_features("私道（位置指定なしではない・位置指定済）")
        assert res["is_non_designated_road"] == 0.0
        assert res["road_type_score"] == 0.95

    @pytest.mark.parametrize("phrase", ["位置指定なし", "位置指定無", "法外道路", "42条非該当", "協定通路"])
    def test_legal_furuya_detects_non_designated_as_unbuildable(self, phrase: str):
        res = extract_legal_and_furuya_features(
            property_type="kodate",
            combined_text=f"接道: 南側 2.5m {phrase}",
            chikunen=25.0,
            tochi_area=100.0,
            tatemono_area=85.0,
            average_land_price=200_000.0,
            scale_discount=1.0,
            cost_approach_value=2500.0,
            income_approach_value=2400.0,
            residual_land_value=2000.0,
        )
        assert res["is_saikenchiku_fuka"] == 1.0

    def test_text_risk_analyzer_and_populate_text_risks_capture_structured_columns(self):
        risks = analyze_text_risks("私道（位置指定なし） 市街化調整区域")
        assert risks["is_unbuildable"] is True
        assert risks["is_urbanization_control_area"] is True

        neg_risks = analyze_text_risks("市街化調整区域外 位置指定なしではない")
        assert neg_risks["is_unbuildable"] is False
        assert neg_risks["is_urbanization_control_area"] is False

        # record_builder.populate_text_risks が toshiKeikaku / setsudou カラムを走査すること
        item = SimpleNamespace(
            propertyName="テスト戸建",
            address="横浜市港南区上大岡西",
            traffic="京急本線 上大岡駅 徒歩10分",
            biko="",
            tochikenri="所有権",
            toshiKeikaku="市街化調整区域",
            setsudou="私道 位置指定なし 幅員2.2m",
        )
        eval_rec = SimpleNamespace()
        populate_text_risks(eval_rec, item)
        assert eval_rec.is_urbanization_control_area is True
        assert eval_rec.is_unbuildable is True

    def test_send_recommendations_guards(self):
        prop_non_desig = SimpleNamespace(setsudou="南側 私道 位置指定なし")
        assert is_non_rebuildable_property(prop_non_desig) is True

        prop_chousei = SimpleNamespace(toshiKeikaku="市街化調整区域")
        assert is_urbanization_control_area_property(prop_chousei) is True

        prop_chousei_neg = SimpleNamespace(biko="市街化調整区域外のため建築可")
        assert is_urbanization_control_area_property(prop_chousei_neg) is False

        prop_cliff_text = SimpleNamespace(chisei="がけ上・急傾斜")
        assert is_retaining_wall_property(prop_cliff_text) is True

        prop_stair_only = SimpleNamespace(biko="前面階段のみ・車両進入不可")
        assert is_severe_cliff_or_hazard_property(prop_stair_only) is True

        eval_saved = SimpleNamespace(ai_evaluation_summary="本物件は市街化調整区域かつ位置指定なしのため注意")
        reason = _get_saved_ai_exclusion_reason(eval_saved)
        assert reason is not None

    def test_evaluate_candidate_rejects_urbanization_control_and_non_designated(self):
        eval_rec = SimpleNamespace(
            property_type="kodate",
            is_urbanization_control_area=True,
            first_stage_predicted_price=4000,
            second_stage_predicted_price=None,
            ai_evaluation_summary="",
            investment_rating="",
        )
        prop = SimpleNamespace(
            pageUrl="https://example.com/1",
            price=20000000,
            setsudou="公道 4.5m",
            station1="上大岡",
            railwayWalkMinute1=8,
        )
        ok, _, _ = _evaluate_candidate(eval_rec, prop)
        assert ok is False


# ---------------------------------------------------------------------------
# Layer 2: GSI DEM 周辺30m高低差・駅間標高差・坂道補正・アンカー減価
# ---------------------------------------------------------------------------


class TestLayer2DemSlopeAndElevation:
    def test_compute_terrain_from_grid_detects_30m_cliff_around_flat_lot(self):
        # 敷地中心 (px=128, py=128) は平坦だが、20m先に6mの崖（擁壁段差）があるグリッド
        grid = np.full((256, 256), 40.0, dtype=np.float64)
        grid[:, 133:] = 34.0  # 6m の急段差
        feat = compute_terrain_from_grid(grid, px=128, py=128, lat=35.408, zoom=15, step_px=2)
        assert feat is not None
        assert feat.dem_elevation_m == 40.0
        assert feat.dem_slope_deg == 0.0  # 中心3x3自体は平坦
        assert feat.dem_local_relief_30m == 6.0  # 30m圏内で6m段差を検出！
        assert feat.dem_max_slope_30m > 45.0

    def test_station_elevation_diff_and_kamiooka_hillside_discount(self):
        # 上大岡駅（谷底: 6m）をシード
        seed_station_elevation_cache("上大岡", 6.0, prefecture="神奈川県", city="横浜市港南区")
        assert compute_station_elevation_diff(46.0, "上大岡", "神奈川県", "横浜市港南区") == 40.0

        # 平坦な駅近座標 vs 上大岡の崖上・急傾斜・階段アプローチ座標
        flat_lat, flat_lon = 35.4085, 139.5960
        hill_lat, hill_lon = 35.4120, 139.5900
        seed_dem_cache_entry(
            flat_lat,
            flat_lon,
            DemTerrainFeatures(
                dem_elevation_m=7.0,
                dem_slope_deg=1.0,
                dem_south_aspect_score=0.0,
                dem_depression_depth_m=0.0,
                dem_local_relief_30m=0.5,
                dem_max_slope_30m=2.0,
            ),
        )
        seed_dem_cache_entry(
            hill_lat,
            hill_lon,
            DemTerrainFeatures(
                dem_elevation_m=46.0,
                dem_slope_deg=14.0,
                dem_south_aspect_score=0.0,
                dem_depression_depth_m=0.0,
                dem_local_relief_30m=7.5,
                dem_max_slope_30m=32.0,
            ),
        )

        def _make_ctx(lat: float, lon: float, text: str) -> LandValuationContext:
            return LandValuationContext(
                property_obj=SimpleNamespace(),
                property_type="tochi",
                combined_text=text,
                gross_area=120.0,
                effective_tochi_area=120.0,
                tatemono_area=0.0,
                chikunen=0.0,
                micro_land_price=300_000,
                average_land_price=280_000,
                chome_infra_score=0.95,
                maguchi_val=8.0,
                road_width_val=4.5,
                scale_discount=1.0,
                road_condition_factor=1.0,
                frontage_penalty_factor=1.0,
                plot_shape_penalty=1.0,
                rights_ratio=1.0,
                is_saikenchiku_fuka=0.0,
                is_shigaika_chousei=0.0,
                furuya_demolition_cost=0.0,
                cost_approach_value=3600.0,
                income_approach_value=0.0,
                mkt_comparison_master=None,
                address1="神奈川県",
                address2="横浜市港南区",
                latitude=lat,
                longitude=lon,
                station_name="上大岡",
                walk_min=10.0,
            )

        flat_feats = extract_land_valuation_extras(_make_ctx(flat_lat, flat_lon, "公道4.5m 平坦"))
        hill_feats = extract_land_valuation_extras(_make_ctx(hill_lat, hill_lon, "公道4.5m 階段アプローチ"))

        assert flat_feats["station_to_prop_elev_diff_m"] == 1.0
        assert hill_feats["station_to_prop_elev_diff_m"] == 40.0
        assert hill_feats["slope_adjusted_walk_min"] == pytest.approx(16.0)
        assert hill_feats["has_stair_or_car_inaccessible"] == 1.0
        assert hill_feats["retaining_wall_cost_man"] > flat_feats["retaining_wall_cost_man"]
        assert hill_feats["net_land_component_man"] < flat_feats["net_land_component_man"] * 0.75
        assert hill_feats["anchor_log_unit_price"] < flat_feats["anchor_log_unit_price"]


# ---------------------------------------------------------------------------
# Layer 3: 国土数値情報 GeoJSON ポリゴン & GSIハザードタイル判定
# ---------------------------------------------------------------------------


class TestLayer3MlitGisZones:
    def test_classify_gsi_hazard_rgba(self):
        assert classify_gsi_hazard_rgba(0, 0, 0, 0) == 0  # 透明 = 範囲外
        assert classify_gsi_hazard_rgba(255, 230, 0, 200) == 1  # 黄 = 警戒区域（イエロー）
        assert classify_gsi_hazard_rgba(220, 40, 40, 220) == 2  # 赤 = 特別警戒区域（レッド）

    def test_geojson_polygon_lookup_a09_and_a33(self, tmp_path: Path):
        geojson = {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "properties": {"A09_003": "市街化調整区域"},
                    "geometry": {
                        "type": "Polygon",
                        "coordinates": [
                            [
                                [139.50, 35.40],
                                [139.52, 35.40],
                                [139.52, 35.42],
                                [139.50, 35.42],
                                [139.50, 35.40],
                            ]
                        ],
                    },
                },
                {
                    "type": "Feature",
                    "properties": {"A33_002": "2"},  # 急傾斜地特別警戒区域（レッド）
                    "geometry": {
                        "type": "Polygon",
                        "coordinates": [
                            [
                                [139.58, 35.40],
                                [139.60, 35.40],
                                [139.60, 35.42],
                                [139.58, 35.42],
                                [139.58, 35.40],
                            ]
                        ],
                    },
                },
            ],
        }
        (tmp_path / "test_zones.geojson").write_text(json.dumps(geojson), encoding="utf-8")

        res_chousei = lookup_gis_zone_assessment(35.41, 139.51, gis_dir=tmp_path, allow_ondemand=False)
        assert res_chousei.is_urbanization_control_area is True
        assert res_chousei.landslide_hazard_level == 0

        res_red = lookup_gis_zone_assessment(35.41, 139.59, gis_dir=tmp_path, allow_ondemand=False)
        assert res_red.is_red_zone_landslide is True
        assert res_red.landslide_hazard_level == 2

        res_outside = lookup_gis_zone_assessment(35.50, 139.70, gis_dir=tmp_path, allow_ondemand=False)
        assert res_outside.is_urbanization_control_area is False
        assert res_outside.landslide_hazard_level == 0

    def test_gis_red_zone_and_dem_cliff_trigger_recommendation_exclusion(self):
        lat_red, lon_red = 35.4111, 139.5911
        seed_gis_zone_cache_entry(
            lat_red,
            lon_red,
            GisZoneAssessment(is_urbanization_control_area=False, landslide_hazard_level=2, source="cache"),
        )
        prop_red = SimpleNamespace(latitude=lat_red, longitude=lon_red, biko="良好な立地")
        assert is_severe_cliff_or_hazard_property(prop_red, property_type="kodate") is True

        # DEM極端崖地（30m高低差 >= 8m かつ 傾斜 >= 15°）は戸建てで除外・マンションは除外しない
        lat_cliff, lon_cliff = 35.4150, 139.5950
        seed_dem_cache_entry(
            lat_cliff,
            lon_cliff,
            DemTerrainFeatures(
                dem_elevation_m=55.0,
                dem_slope_deg=18.0,
                dem_local_relief_30m=10.5,
                dem_max_slope_30m=35.0,
            ),
        )
        prop_cliff = SimpleNamespace(latitude=lat_cliff, longitude=lon_cliff, biko="")
        assert is_severe_cliff_or_hazard_property(prop_cliff, property_type="kodate") is True
        assert is_severe_cliff_or_hazard_property(prop_cliff, property_type="mansion") is False
