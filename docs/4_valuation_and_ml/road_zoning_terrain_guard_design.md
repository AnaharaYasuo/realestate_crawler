# 位置指定なし・市街化調整区域・崖地擁壁高低差エリアの誤割安推薦対策 設計書 (Issue #2352)

## 1. 課題と背景
現行のML価格推定およびお宝物件推薦パイプラインにおいて、以下の3類型の物件が「割安」として過剰推薦される課題が発生している。

1. **位置指定なし（非道路・法外道路）**:
   - `parse_road_type_features` において `"位置指定" in t` が「位置指定なし」「位置指定無」にも部分一致し、位置指定道路あり（高スコア 0.95）と誤評価されていた。
   - 再建築不可判定（`legal_furuya.py` / `text_risk_analyzer.py` / `send_recommendations.py`）に「位置指定なし」「法外道路」「協定通路」等が含まれていなかった。
2. **市街化調整区域**:
   - `send_recommendations.py` のベース除外条件および候補評価に `is_urbanization_control_area` の除外が含まれていなかった。
   - `record_builder.py` の `populate_text_risks` が `toshiKeikaku` / `kuiki` / `youtoChiiki` / `setsudou` / `chisei` 等の専用カラムを走査しておらず、備考外に記載された調整区域や接道リスクが `PropertyEvaluation` に保存されていなかった。
3. **崖地・擁壁・高低差のある丘陵地帯（例: 上大岡・横浜市港南区など）**:
   - 国土地理院 DEM（`gsi_dem_terrain.py`）は敷地中心の局所3×3傾斜角のみを算出しており、造成済み平坦宅地の周囲にある崖・擁壁や、駅（谷底）〜物件（丘上）間の高低差（急坂・階段アプローチ）を捉えられていなかった。
   - `_dem_terrain_multiplier` が傾斜角による直接減価を行っておらず、主要駅（上大岡駅等）の平坦地相場がそのまま丘上・崖地物件に適用されていた。
   - 土砂災害警戒区域（イエロー／レッドゾーン）や都市計画線引きの座標ベース機械判定が未整備だった。

---

## 2. 3層防御アーキテクチャ

### 第1層：バグ修正＆推薦ゲートの即時強化
- **`package/ml/features/parsers.py`**:
  - `parse_road_type_features` にて否定語（`位置指定なし`, `位置指定無`, `未指定`, `法外道路`, `非道路`, `42条非該当`, `建築基準法上の道路ではない`, `協定通路` 等）を最優先で判定し、`road_type_score=0.45`, `is_non_designated_road=1.0` を返す。
- **`package/ml/features/legal_furuya.py`**:
  - `unbuildable_keywords` に非道路・位置指定なし表現を追加し、ML特徴量およびアンカー価格で確実に再建築不可相当の減価を適用する。
- **`package/utils/text_risk_analyzer.py` & `package/ml/evaluation/record_builder.py`**:
  - `_extract_legal_risks` の `is_unbuildable` に位置指定なし・非道路表現を追加、`is_urbanization_control_area` に否定表現ガードを追加。
  - `populate_text_risks` の走査対象に `kuiki`, `urbanPlanning`, `cityPlanning`, `toshiKeikaku`, `youtoChiiki`, `setsudou`, `roadStructure`, `roadType`, `douro`, `chisei`, `chimokuChisei`, `chiikiChiku`, `kenchikuJoken`, `hourei`, `saikenchiku`, `notes`, `remarks`, `other`, `comment` を追加。
- **`scripts/ops/send_recommendations.py`**:
  - `_build_base_qs().exclude(...)` に `Q(is_urbanization_control_area=True)` を追加。
  - `_NON_REBUILDABLE_RE` に位置指定なし・法外道路・非道路・協定通路を追加。
  - `is_urbanization_control_area_property(prop, eval_rec=None)` を追加（テキスト・評価レコード・GIS座標判定の3重チェック、否定表現除外）。
  - `is_severe_cliff_or_hazard_property(prop, eval_rec=None)` を追加（GISレッドゾーン、テキストの特別警戒区域・階段のみ・車両進入不可、および非マンションにおける DEM 周辺30m高低差 ≥ 8.0m かつ傾斜 ≥ 15.0° をハード除外）。
  - `_RETAINING_WALL_RE` に `がけ上`, `がけ下`, `崖上`, `崖下`, `急傾斜`, `法面`, `のり面` を追加。

### 第2層：GSI DEM による高低差・崖地・擁壁のML特徴量強化
- **`package/utils/gsi_dem_terrain.py`**:
  - `DemTerrainFeatures` に以下を追加（既存4要素キャッシュとの完全後方互換を維持）：
    - `dem_local_relief_30m`: 半径約30m圏内の最大高低差 `max(z) - min(z)` [m]
    - `dem_max_slope_30m`: 半径約30m圏内の局所最大傾斜角 [deg]
  - `compute_station_elevation_diff(...)`: 物件標高と最寄り駅標高の差分（`station_to_prop_elev_diff_m`）を算出。
- **`package/ml/features/land_valuation_extras.py` & `feature_sets.py` & `builder.py`**:
  - `slope_adjusted_walk_min = walk_min + station_to_prop_elev_diff_m * 0.15`（標高差10m≒徒歩+1.5分相当）を算出。
  - `has_stair_or_car_inaccessible`（階段アプローチ・車両進入不可・軽自動車のみ等）をテキストから抽出。
  - `_dem_terrain_multiplier` に急傾斜・周辺30m高低差・駅間標高差・GIS土砂災害リスク・車両進入不可による直接減価を統合（下限 0.60）。
  - `_extract_elevation_diff_m` が `dem_local_relief_30m >= 3.0` や `dem_max_slope_30m >= 15.0` でも高低差を推定し、擁壁コスト（`_estimate_retaining_wall_cost`）へ自動連動させる。

### 第3層：国土数値情報・GSIハザードタイルによる座標ベース機械判定
- **`package/utils/mlit_gis_zones.py`（新設）**:
  - `GisZoneAssessment(is_urbanization_control_area, landslide_hazard_level, is_red_zone_landslide, is_yellow_zone_landslide, source)` を座標 `(lat, lon)` から解決。
  - 解決優先順：
    1. ローカル／GCS 同期 JSON キャッシュ（`mlit_gis_zones_cache.json`）
    2. ローカル GeoJSON ポリゴン（国土数値情報 A09 都市計画区域・A33 土砂災害警戒区域）に対する Pure-Python Ray-Casting 判定
    3. 国土地理院 ハザードマップポータル無料PNGタイル（急傾斜地・土石流・地すべり）のオンデマンドRGBA復号判定（`ALLOW_ONDEMAND_OPEN_GEO` 制御、テスト時はオフライン安全）
- **`scripts/data_import/import_hazard_and_urban_zones.py`**:
  - `_MOUNTAIN_KEYWORDS` に横浜市の主要丘陵区（港南・磯子・保土ヶ谷・南・旭・栄・金沢等）を補強。

---

## 3. 検証計画 (TDD)
- 位置指定なしバグ修正・再建築不可判定のユニットテスト
- 市街化調整区域・非道路・急傾斜崖地・レッドゾーンの推薦除外テスト
- GSI DEM 周辺30m高低差・最大傾斜角・駅間標高差・坂道補正徒歩分数・アンカー減価のテスト
- `mlit_gis_zones.py` の GeoJSON ポリゴン判定・ハザードPNGタイルRGBA復号・キャッシュ同期テスト
- 既存ML/推薦ユニットテストおよび `test_architecture_harness.py` の全件通過確認
