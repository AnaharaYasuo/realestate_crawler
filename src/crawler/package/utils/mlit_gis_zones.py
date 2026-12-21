"""国土数値情報（都市計画区域A09・土砂災害警戒区域A33）＆国土地理院ハザードタイル座標判定モジュール (Issue #2352)

テキスト未記載の「市街化調整区域」および「土砂災害警戒区域（イエロー/レッドゾーン）」を
緯度経度から API キー不要・課金ゼロで機械判定する。

解決優先順:
1. ローカル/GCS JSON キャッシュ (`mlit_gis_zones_cache.json`)
2. ローカル GeoJSON ポリゴン (`src/crawler/data/gis/*.geojson`, Ray-Casting 判定)
3. 国土地理院ハザードマップポータル無料 PNG タイル（急傾斜地・土石流・地すべり）のオンデマンド RGBA 復号
"""

from __future__ import annotations

import io
import json
import logging
import math
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests
from package.utils.open_data_cache_sync import (
    allow_ondemand_open_geo,
    ensure_local_cache_from_storage,
)
from PIL import Image

logger = logging.getLogger(__name__)

MLIT_GIS_ZONES_CACHE_FILENAME = "mlit_gis_zones_cache.json"
_DEFAULT_CACHE_PATH = Path(__file__).resolve().parents[2] / "data" / MLIT_GIS_ZONES_CACHE_FILENAME
_DEFAULT_GIS_DIR = Path(__file__).resolve().parents[2] / "data" / "gis"

# 国土地理院 ハザードマップポータル 無料PNGタイル（土砂災害警戒区域・特別警戒区域）
GSI_HAZARD_TILE_URLS: tuple[tuple[str, str], ...] = (
    ("steep_slope", "https://disaportaldata.gsi.go.jp/raster/05_kyukeishakeikaikuiki/{z}/{x}/{y}.png"),
    ("debris_flow", "https://disaportaldata.gsi.go.jp/raster/05_dosekiryukeikaikuiki/{z}/{x}/{y}.png"),
    ("landslide", "https://disaportaldata.gsi.go.jp/raster/05_jisuberikeikaikuiki/{z}/{x}/{y}.png"),
)
_HAZARD_TILE_ZOOM = 15

_CACHE_LOCK = threading.Lock()
_ZONE_CACHE: dict[str, tuple[bool, int, str]] = {}
_HAZARD_TILE_CACHE: dict[tuple[str, int, int, int], Image.Image | None] = {}
_POLYGON_LAYERS: dict[str, list[dict[str, Any]]] = {}
_DISK_LOADED = False
_POLYGONS_LOADED = False


@dataclass(slots=True, frozen=True)
class GisZoneAssessment:
    """座標ベース GIS 都市計画・土砂災害ハザード判定結果"""

    is_urbanization_control_area: bool = False
    landslide_hazard_level: int = 0  # 0: なし, 1: 警戒区域(イエロー), 2: 特別警戒区域(レッド)
    source: str = "none"

    @property
    def is_yellow_zone_landslide(self) -> bool:
        return self.landslide_hazard_level >= 1

    @property
    def is_red_zone_landslide(self) -> bool:
        return self.landslide_hazard_level >= 2


DEFAULT_GIS_ASSESSMENT = GisZoneAssessment()


def coord_zone_key(lat: float, lon: float) -> str:
    """約11mメッシュ相当（小数第4位）の正規化座標キーを返す。"""
    return f"{round(float(lat), 4):.4f},{round(float(lon), 4):.4f}"


def _latlon_to_tile_pixel(lat: float, lon: float, zoom: int) -> tuple[int, int, int, int]:
    n = float(1 << zoom)
    xtile_f = (float(lon) + 180.0) / 360.0 * n
    lat_rad = math.radians(max(-85.05, min(85.05, float(lat))))
    ytile_f = (1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n
    xtile = int(xtile_f)
    ytile = int(ytile_f)
    px = min(255, max(0, int((xtile_f - xtile) * 256.0)))
    py = min(255, max(0, int((ytile_f - ytile) * 256.0)))
    return xtile, ytile, px, py


def _point_in_ring(lon: float, lat: float, ring: list[list[float]]) -> bool:
    """Pure-Python Ray-Casting による単一リング内判定。"""
    n = len(ring)
    if n < 3:
        return False
    inside = False
    j = n - 1
    for i in range(n):
        xi, yi = float(ring[i][0]), float(ring[i][1])
        xj, yj = float(ring[j][0]), float(ring[j][1])
        if ((yi > lat) != (yj > lat)) and (lon < (xj - xi) * (lat - yi) / ((yj - yi) or 1e-12) + xi):
            inside = not inside
        j = i
    return inside


def _point_in_polygon_coords(lon: float, lat: float, poly_coords: list[list[list[float]]]) -> bool:
    """外周リング内かつ穴リング外かを判定する。"""
    if not poly_coords or not _point_in_ring(lon, lat, poly_coords[0]):
        return False
    return not any(_point_in_ring(lon, lat, hole) for hole in poly_coords[1:])


def point_in_geojson_geometry(lat: float, lon: float, geometry: dict[str, Any]) -> bool:
    """GeoJSON Polygon / MultiPolygon の座標内判定。"""
    gtype = geometry.get("type")
    coords = geometry.get("coordinates")
    if not coords:
        return False
    if gtype == "Polygon":
        return _point_in_polygon_coords(lon, lat, coords)
    if gtype == "MultiPolygon":
        return any(_point_in_polygon_coords(lon, lat, poly) for poly in coords)
    return False


def _compute_geometry_bbox(geometry: dict[str, Any]) -> tuple[float, float, float, float] | None:
    gtype = geometry.get("type")
    coords = geometry.get("coordinates")
    if not coords:
        return None
    pts: list[list[float]] = []
    if gtype == "Polygon":
        pts = coords[0] if coords else []
    elif gtype == "MultiPolygon":
        for poly in coords:
            if poly and poly[0]:
                pts.extend(poly[0])
    if not pts:
        return None
    lons = [float(p[0]) for p in pts]
    lats = [float(p[1]) for p in pts]
    return (min(lats), max(lats), min(lons), max(lons))


def _classify_feature_properties(props: dict[str, Any], filename_hint: str) -> tuple[bool, int]:
    """GeoJSON Feature の属性から (is_urbanization_control, landslide_level) を抽出する。"""
    joined = " ".join(str(v) for v in props.values() if v is not None)
    hint = f"{filename_hint} {joined}"

    # 国土数値情報 A09 (都市計画区域): A09_003 / layer_no 等または文字列「市街化調整区域」
    is_chousei = (
        "市街化調整" in joined
        or str(props.get("zone_type", "")) == "urbanization_control"
        or str(props.get("A09_003", "")).strip() in ("2", "02", "市街化調整区域")
    )

    hazard_level = 0
    # 国土数値情報 A33 (土砂災害警戒区域): A33_002 (1:急傾斜警戒, 2:急傾斜特別警戒, 3:土石流警戒, 4:土石流特別警戒, 5:地すべり警戒, 6:地すべり特別警戒)
    a33_code = str(props.get("A33_002", "")).strip()
    if a33_code in ("2", "4", "6") or "特別警戒" in joined or "レッド" in joined or str(props.get("hazard_level", "")) == "2":
        hazard_level = 2
    elif a33_code in ("1", "3", "5") or "警戒区域" in joined or "イエロー" in joined or str(props.get("hazard_level", "")) == "1":
        hazard_level = 1
    elif "a33" in hint.lower() or "landslide" in hint.lower():
        hazard_level = max(hazard_level, 1)

    return is_chousei, hazard_level


def load_geojson_polygons(gis_dir: Path | None = None) -> int:
    """`src/crawler/data/gis/*.geojson` からポリゴンインデックスをロードする。"""
    global _POLYGONS_LOADED
    target_dir = gis_dir or _DEFAULT_GIS_DIR
    loaded_count = 0
    entries: list[dict[str, Any]] = []
    if target_dir.exists():
        for path in sorted(target_dir.glob("*.geojson")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                for feat in data.get("features", []):
                    geom = feat.get("geometry")
                    if not isinstance(geom, dict):
                        continue
                    bbox = _compute_geometry_bbox(geom)
                    if bbox is None:
                        continue
                    is_chousei, h_level = _classify_feature_properties(feat.get("properties") or {}, path.name)
                    if not is_chousei and h_level == 0:
                        continue
                    entries.append(
                        {
                            "bbox": bbox,
                            "geometry": geom,
                            "is_chousei": is_chousei,
                            "hazard_level": h_level,
                        }
                    )
                    loaded_count += 1
            except Exception as e:  # noqa: BLE001
                logger.warning("Failed to load GIS GeoJSON %s: %s", path, e)

    with _CACHE_LOCK:
        _POLYGON_LAYERS[str(target_dir)] = entries
        _POLYGONS_LOADED = True
    return loaded_count


def evaluate_polygons(lat: float, lon: float, gis_dir: Path | None = None) -> GisZoneAssessment | None:
    """ロード済み GeoJSON ポリゴンに対する高速 BBox + Ray-Casting 判定。"""
    target_dir = gis_dir or _DEFAULT_GIS_DIR
    key = str(target_dir)
    if key not in _POLYGON_LAYERS:
        load_geojson_polygons(target_dir)
    entries = _POLYGON_LAYERS.get(key) or []
    if not entries:
        return None

    is_chousei = False
    max_hazard = 0
    matched = False
    for entry in entries:
        min_lat, max_lat, min_lon, max_lon = entry["bbox"]
        if not (min_lat <= lat <= max_lat and min_lon <= lon <= max_lon):
            continue
        if point_in_geojson_geometry(lat, lon, entry["geometry"]):
            matched = True
            is_chousei = is_chousei or bool(entry["is_chousei"])
            max_hazard = max(max_hazard, int(entry["hazard_level"]))
    if not matched:
        return None
    return GisZoneAssessment(
        is_urbanization_control_area=is_chousei,
        landslide_hazard_level=max_hazard,
        source="polygon",
    )


def classify_gsi_hazard_rgba(r: int, g: int, b: int, a: int) -> int:
    """国土地理院ハザードPNGタイルの1ピクセル RGBA から土砂災害レベル (0/1/2) を判定する。

    - 透明 (a < 20): 0 (範囲外)
    - 赤・紫・濃ピンク系 (特別警戒区域 / レッドゾーン): 2
    - 黄・橙系 (警戒区域 / イエローゾーン): 1
    """
    if a < 20:
        return 0
    if r >= 150 and (r - g) >= 55:
        return 2
    if b >= 140 and r >= 120 and g <= 110:
        return 2
    return 1


def _fetch_hazard_tile(layer: str, url_tmpl: str, xt: int, yt: int, timeout: float = 4.0) -> Image.Image | None:
    ck = (layer, _HAZARD_TILE_ZOOM, xt, yt)
    with _CACHE_LOCK:
        if ck in _HAZARD_TILE_CACHE:
            return _HAZARD_TILE_CACHE[ck]

    img: Image.Image | None = None
    try:
        resp = requests.get(url_tmpl.format(z=_HAZARD_TILE_ZOOM, x=xt, y=yt), timeout=timeout)
        if resp.status_code == 200 and resp.content:
            img = Image.open(io.BytesIO(resp.content)).convert("RGBA")
    except Exception as e:  # noqa: BLE001
        logger.debug("GSI hazard tile fetch failed (%s): %s", layer, e)

    with _CACHE_LOCK:
        if len(_HAZARD_TILE_CACHE) > 1024:
            _HAZARD_TILE_CACHE.clear()
        _HAZARD_TILE_CACHE[ck] = img
    return img


def fetch_gsi_hazard_tile_level(lat: float, lon: float, timeout: float = 4.0) -> int:
    """国土地理院ハザードタイル3層（急傾斜・土石流・地すべり）から最大土砂災害レベル (0/1/2) を取得する。"""
    xt, yt, px, py = _latlon_to_tile_pixel(lat, lon, _HAZARD_TILE_ZOOM)
    max_level = 0
    for layer, url_tmpl in GSI_HAZARD_TILE_URLS:
        img = _fetch_hazard_tile(layer, url_tmpl, xt, yt, timeout=timeout)
        if img is None:
            continue
        r, g, b, a = img.getpixel((px, py))
        level = classify_gsi_hazard_rgba(int(r), int(g), int(b), int(a))
        max_level = max(max_level, level)
        if max_level >= 2:
            break
    return max_level


def _ensure_disk_cache_loaded(cache_path: Path) -> None:
    global _DISK_LOADED
    if _DISK_LOADED:
        return
    with _CACHE_LOCK:
        if _DISK_LOADED:
            return
        ensure_local_cache_from_storage(cache_path, MLIT_GIS_ZONES_CACHE_FILENAME)
        if cache_path.exists():
            try:
                raw = json.loads(cache_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    for k, v in raw.items():
                        if isinstance(v, list) and len(v) >= 2:
                            _ZONE_CACHE[str(k)] = (bool(v[0]), int(v[1]), str(v[2]) if len(v) >= 3 else "cache")
            except Exception as e:  # noqa: BLE001
                logger.warning("Failed to load MLIT GIS zones cache from %s: %s", cache_path, e)
        _DISK_LOADED = True


def lookup_gis_zone_assessment(
    lat: float | None,
    lon: float | None,
    *,
    cache_path: Path | None = None,
    gis_dir: Path | None = None,
    allow_ondemand: bool | None = None,
) -> GisZoneAssessment:
    """緯度経度から市街化調整区域・土砂災害警戒区域(イエロー/レッド)を解決する。"""
    if lat is None or lon is None:
        return DEFAULT_GIS_ASSESSMENT
    lat_f, lon_f = float(lat), float(lon)
    if not (20.0 <= lat_f <= 46.5 and 122.0 <= lon_f <= 154.5):
        return DEFAULT_GIS_ASSESSMENT

    target_cache = cache_path or _DEFAULT_CACHE_PATH
    _ensure_disk_cache_loaded(target_cache)
    key = coord_zone_key(lat_f, lon_f)

    with _CACHE_LOCK:
        hit = _ZONE_CACHE.get(key)
    if hit is not None:
        return GisZoneAssessment(is_urbanization_control_area=hit[0], landslide_hazard_level=hit[1], source=hit[2])

    poly_res = evaluate_polygons(lat_f, lon_f, gis_dir=gis_dir)
    if poly_res is not None:
        with _CACHE_LOCK:
            _ZONE_CACHE[key] = (poly_res.is_urbanization_control_area, poly_res.landslide_hazard_level, poly_res.source)
        return poly_res

    use_ondemand = allow_ondemand_open_geo() if allow_ondemand is None else allow_ondemand
    if use_ondemand:
        h_level = fetch_gsi_hazard_tile_level(lat_f, lon_f)
        res = GisZoneAssessment(
            is_urbanization_control_area=False,
            landslide_hazard_level=h_level,
            source="gsi_hazard_tile",
        )
        with _CACHE_LOCK:
            _ZONE_CACHE[key] = (res.is_urbanization_control_area, res.landslide_hazard_level, res.source)
        return res

    return DEFAULT_GIS_ASSESSMENT


def seed_gis_zone_cache_entry(
    lat: float,
    lon: float,
    assessment: GisZoneAssessment,
    *,
    cache_path: Path | None = None,
) -> None:
    """テスト用: 指定座標の GIS 判定結果をキャッシュへ直接登録する。"""
    target_cache = cache_path or _DEFAULT_CACHE_PATH
    _ensure_disk_cache_loaded(target_cache)
    with _CACHE_LOCK:
        _ZONE_CACHE[coord_zone_key(lat, lon)] = (
            assessment.is_urbanization_control_area,
            assessment.landslide_hazard_level,
            assessment.source or "cache",
        )


def reset_gis_zone_cache() -> None:
    """テスト用: GIS キャッシュおよびポリゴンインデックスをリセットする。"""
    global _DISK_LOADED, _POLYGONS_LOADED
    with _CACHE_LOCK:
        _ZONE_CACHE.clear()
        _HAZARD_TILE_CACHE.clear()
        _POLYGON_LAYERS.clear()
        _DISK_LOADED = False
        _POLYGONS_LOADED = False
