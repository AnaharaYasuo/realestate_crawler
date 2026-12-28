"""Reference master detail browsing service for Viewer API (Issue #2603).

Provides safe, whitelisted Django ORM querying (keyword search + pagination)
for all 11 external reference masters surfaced on /settings/valuation.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from django.db.models import Q

MAX_DETAIL_LIMIT = 200
DEFAULT_DETAIL_LIMIT = 50
MAX_QUERY_LENGTH = 100

_ALIGN_LEFT = "left"
_ALIGN_RIGHT = "right"
_FMT_INT = "int"
_FMT_FLOAT = "float"
_FMT_PCT = "pct"
_FMT_YEN = "yen"
_FMT_DATETIME = "datetime"
_FMT_BOOL = "bool"


@dataclass(frozen=True)
class MasterColumnSpec:
    key: str
    label: str
    align: str = _ALIGN_LEFT
    fmt: str = "text"

    def to_dict(self) -> dict[str, str]:
        return {
            "key": self.key,
            "label": self.label,
            "align": self.align,
            "format": self.fmt,
        }


@dataclass(frozen=True)
class MasterDetailSpec:
    key: str
    model_module: str
    model_name: str
    columns: tuple[MasterColumnSpec, ...]
    search_fields: tuple[str, ...]
    order_by: tuple[str, ...]
    search_hint: str


_MOD_EVAL = "package.models.evaluation"
_MOD_BLDG = "package.models.building_master"
_HINT_PREF_CITY = "都道府県・市区町村で検索"

REFERENCE_MASTER_DETAIL_SPECS: dict[str, MasterDetailSpec] = {
    "rent_market_potential": MasterDetailSpec(
        key="rent_market_potential",
        model_module=_MOD_EVAL,
        model_name="RentMarketPotential",
        columns=(
            MasterColumnSpec("prefecture", "都道府県"),
            MasterColumnSpec("city", "市区町村"),
            MasterColumnSpec("station_name", "駅名"),
            MasterColumnSpec("town_name", "町名"),
            MasterColumnSpec("building_type", "種別"),
            MasterColumnSpec("layout_type", "間取り"),
            MasterColumnSpec("age_band", "築年帯"),
            MasterColumnSpec("monthly_rent_yen", "月額賃料", _ALIGN_RIGHT, _FMT_YEN),
            MasterColumnSpec("standard_area_sqm", "基準面積(㎡)", _ALIGN_RIGHT, _FMT_FLOAT),
            MasterColumnSpec("rent_per_sqm", "㎡単価(円/㎡)", _ALIGN_RIGHT, _FMT_YEN),
            MasterColumnSpec("sample_count", "サンプル数", _ALIGN_RIGHT, _FMT_INT),
            MasterColumnSpec("source", "ソース"),
            MasterColumnSpec("updated_at", "更新日時", _ALIGN_RIGHT, _FMT_DATETIME),
        ),
        search_fields=("prefecture", "city", "station_name", "town_name", "building_type", "layout_type", "source"),
        order_by=("-updated_at", "-id"),
        search_hint="都道府県・市区町村・駅名・町名・間取り・ソースで検索",
    ),
    "cap_rate_benchmark_potential": MasterDetailSpec(
        key="cap_rate_benchmark_potential",
        model_module=_MOD_EVAL,
        model_name="CapRateBenchmarkPotential",
        columns=(
            MasterColumnSpec("prefecture", "都道府県"),
            MasterColumnSpec("city", "市区町村"),
            MasterColumnSpec("station_name", "駅名"),
            MasterColumnSpec("asset_type", "アセット種別"),
            MasterColumnSpec("expected_gross_yield", "期待表面利回り", _ALIGN_RIGHT, _FMT_PCT),
            MasterColumnSpec("expected_net_cap_rate", "期待純利回り(Cap)", _ALIGN_RIGHT, _FMT_PCT),
            MasterColumnSpec("standard_opex_ratio", "標準運営費率", _ALIGN_RIGHT, _FMT_PCT),
            MasterColumnSpec("rental_vacancy_rate", "空室率", _ALIGN_RIGHT, _FMT_PCT),
            MasterColumnSpec("sample_count", "サンプル数", _ALIGN_RIGHT, _FMT_INT),
            MasterColumnSpec("survey_period", "調査期"),
            MasterColumnSpec("source", "ソース"),
            MasterColumnSpec("updated_at", "更新日時", _ALIGN_RIGHT, _FMT_DATETIME),
        ),
        search_fields=("prefecture", "city", "station_name", "asset_type", "survey_period", "source"),
        order_by=("-updated_at", "-id"),
        search_hint="都道府県・市区町村・駅名・アセット種別・ソースで検索",
    ),
    "land_price_potential": MasterDetailSpec(
        key="land_price_potential",
        model_module=_MOD_EVAL,
        model_name="LandPricePotential",
        columns=(
            MasterColumnSpec("prefecture", "都道府県"),
            MasterColumnSpec("city", "市区町村"),
            MasterColumnSpec("land_use", "用途区分"),
            MasterColumnSpec("average_land_price", "平均地価(円/㎡)", _ALIGN_RIGHT, _FMT_YEN),
            MasterColumnSpec("estimated_rosenka_price", "推計路線価(円/㎡)", _ALIGN_RIGHT, _FMT_YEN),
            MasterColumnSpec("estimated_fixed_asset_price", "推計固定資産評価(円/㎡)", _ALIGN_RIGHT, _FMT_YEN),
            MasterColumnSpec("land_price_growth_rate", "前年比変動率", _ALIGN_RIGHT, _FMT_PCT),
        ),
        search_fields=("prefecture", "city", "land_use"),
        order_by=("-average_land_price", "-id"),
        search_hint="都道府県・市区町村・用途区分で検索",
    ),
    "land_price_point_potential": MasterDetailSpec(
        key="land_price_point_potential",
        model_module=_MOD_EVAL,
        model_name="LandPricePointPotential",
        columns=(
            MasterColumnSpec("point_code", "標準地コード"),
            MasterColumnSpec("survey_type", "調査種別"),
            MasterColumnSpec("prefecture", "都道府県"),
            MasterColumnSpec("city", "市区町村"),
            MasterColumnSpec("chome_key", "町丁目"),
            MasterColumnSpec("land_price", "地価(円/㎡)", _ALIGN_RIGHT, _FMT_YEN),
            MasterColumnSpec("growth_rate", "変動率", _ALIGN_RIGHT, _FMT_PCT),
            MasterColumnSpec("land_use", "用途"),
            MasterColumnSpec("zone_name", "用途地域"),
            MasterColumnSpec("station_name", "最寄駅"),
            MasterColumnSpec("station_distance_m", "駅距離(m)", _ALIGN_RIGHT, _FMT_INT),
            MasterColumnSpec("updated_at", "更新日時", _ALIGN_RIGHT, _FMT_DATETIME),
        ),
        search_fields=("point_code", "prefecture", "city", "chome_key", "zone_name", "station_name"),
        order_by=("-land_price", "-id"),
        search_hint="標準地コード・都道府県・市区町村・町丁目・最寄駅で検索",
    ),
    "hazard_map_potential": MasterDetailSpec(
        key="hazard_map_potential",
        model_module=_MOD_EVAL,
        model_name="HazardMapPotential",
        columns=(
            MasterColumnSpec("prefecture", "都道府県"),
            MasterColumnSpec("city", "市区町村"),
            MasterColumnSpec("flood_risk_level", "洪水リスク(0-4)", _ALIGN_RIGHT, _FMT_INT),
            MasterColumnSpec("landslide_risk_level", "土砂リスク(0-2)", _ALIGN_RIGHT, _FMT_INT),
            MasterColumnSpec("tsunami_risk_level", "津波リスク", _ALIGN_RIGHT, _FMT_INT),
            MasterColumnSpec("red_zone_landslide_flag", "土砂レッドゾーン", _ALIGN_RIGHT, _FMT_BOOL),
            MasterColumnSpec("liquefaction_risk_level", "液状化リスク", _ALIGN_RIGHT, _FMT_INT),
        ),
        search_fields=("prefecture", "city"),
        order_by=("prefecture", "city", "id"),
        search_hint=_HINT_PREF_CITY,
    ),
    "urban_planning_zone_potential": MasterDetailSpec(
        key="urban_planning_zone_potential",
        model_module=_MOD_EVAL,
        model_name="UrbanPlanningZonePotential",
        columns=(
            MasterColumnSpec("zone_name", "用途地域名"),
            MasterColumnSpec("max_kenpei", "上限建ぺい率", _ALIGN_RIGHT, _FMT_PCT),
            MasterColumnSpec("max_youseki", "上限容積率", _ALIGN_RIGHT, _FMT_PCT),
        ),
        search_fields=("zone_name",),
        order_by=("id",),
        search_hint="用途地域名で検索（例: 商業、住居）",
    ),
    "station_potential": MasterDetailSpec(
        key="station_potential",
        model_module=_MOD_EVAL,
        model_name="StationPotential",
        columns=(
            MasterColumnSpec("station_name", "駅名"),
            MasterColumnSpec("railway_line", "路線名"),
            MasterColumnSpec("passenger_volume", "1日乗降客数(人)", _ALIGN_RIGHT, _FMT_INT),
        ),
        search_fields=("station_name", "railway_line"),
        order_by=("-passenger_volume", "id"),
        search_hint="駅名・路線名で検索",
    ),
    "municipal_potential": MasterDetailSpec(
        key="municipal_potential",
        model_module=_MOD_EVAL,
        model_name="MunicipalPotential",
        columns=(
            MasterColumnSpec("prefecture", "都道府県"),
            MasterColumnSpec("city", "市区町村"),
            MasterColumnSpec("total_population", "総人口(人)", _ALIGN_RIGHT, _FMT_INT),
            MasterColumnSpec("population_growth_rate", "人口増減率", _ALIGN_RIGHT, _FMT_PCT),
            MasterColumnSpec("average_income", "平均課税所得(万円)", _ALIGN_RIGHT, _FMT_FLOAT),
            MasterColumnSpec("income_growth_rate", "所得増減率", _ALIGN_RIGHT, _FMT_PCT),
            MasterColumnSpec("population_density", "人口密度(人/km²)", _ALIGN_RIGHT, _FMT_FLOAT),
        ),
        search_fields=("prefecture", "city"),
        order_by=("-total_population", "id"),
        search_hint=_HINT_PREF_CITY,
    ),
    "future_population_potential": MasterDetailSpec(
        key="future_population_potential",
        model_module=_MOD_EVAL,
        model_name="MunicipalFuturePotential",
        columns=(
            MasterColumnSpec("prefecture", "都道府県"),
            MasterColumnSpec("city", "市区町村"),
            MasterColumnSpec("target_year", "推計対象年", _ALIGN_RIGHT, _FMT_INT),
            MasterColumnSpec("projected_population", "推計人口(人)", _ALIGN_RIGHT, _FMT_INT),
            MasterColumnSpec("pop_change_rate_from_2020", "2020年比増減率", _ALIGN_RIGHT, _FMT_PCT),
            MasterColumnSpec("working_age_ratio", "生産年齢比率", _ALIGN_RIGHT, _FMT_PCT),
            MasterColumnSpec("elderly_ratio", "高齢化率", _ALIGN_RIGHT, _FMT_PCT),
            MasterColumnSpec("projected_households", "推計世帯数", _ALIGN_RIGHT, _FMT_INT),
            MasterColumnSpec("single_household_ratio", "単独世帯比率", _ALIGN_RIGHT, _FMT_PCT),
        ),
        search_fields=("prefecture", "city"),
        order_by=("-target_year", "-projected_population", "id"),
        search_hint=_HINT_PREF_CITY,
    ),
    "macro_economic_index": MasterDetailSpec(
        key="macro_economic_index",
        model_module=_MOD_EVAL,
        model_name="MacroEconomicIndex",
        columns=(
            MasterColumnSpec("year_month", "年月"),
            MasterColumnSpec("repi_mansion", "REPI マンション", _ALIGN_RIGHT, _FMT_FLOAT),
            MasterColumnSpec("repi_kodate", "REPI 戸建", _ALIGN_RIGHT, _FMT_FLOAT),
            MasterColumnSpec("repi_tochi", "REPI 土地", _ALIGN_RIGHT, _FMT_FLOAT),
            MasterColumnSpec("jgb_10y_yield", "10年国債利回り", _ALIGN_RIGHT, _FMT_PCT),
            MasterColumnSpec("mortgage_fixed_rate", "固定住宅ローン金利", _ALIGN_RIGHT, _FMT_PCT),
            MasterColumnSpec("nikkei_225", "日経平均", _ALIGN_RIGHT, _FMT_FLOAT),
            MasterColumnSpec("tse_reit_index", "東証REIT指数", _ALIGN_RIGHT, _FMT_FLOAT),
            MasterColumnSpec("construction_cost_index", "建設物価指数", _ALIGN_RIGHT, _FMT_FLOAT),
            MasterColumnSpec("cpi_core", "コアCPI", _ALIGN_RIGHT, _FMT_FLOAT),
        ),
        search_fields=("year_month",),
        order_by=("-year_month", "-id"),
        search_hint="年月で検索（例: 2026-12）",
    ),
    "building_master": MasterDetailSpec(
        key="building_master",
        model_module=_MOD_BLDG,
        model_name="BuildingMaster",
        columns=(
            MasterColumnSpec("normalized_name", "マンション名"),
            MasterColumnSpec("normalized_address", "所在地"),
            MasterColumnSpec("structure_type", "構造"),
            MasterColumnSpec("total_units", "総戸数", _ALIGN_RIGHT, _FMT_INT),
            MasterColumnSpec("total_floors", "総階数", _ALIGN_RIGHT, _FMT_INT),
            MasterColumnSpec("built_year", "築年", _ALIGN_RIGHT, _FMT_INT),
            MasterColumnSpec("developer_brand", "デベロッパー"),
            MasterColumnSpec("management_company", "管理会社"),
            MasterColumnSpec("updated_at", "更新日時", _ALIGN_RIGHT, _FMT_DATETIME),
        ),
        search_fields=("normalized_name", "normalized_address", "developer_brand", "management_company", "structure_type"),
        order_by=("-updated_at", "-id"),
        search_hint="マンション名・所在地・デベロッパー・管理会社・構造で検索",
    ),
}


def _resolve_model_class(spec: MasterDetailSpec) -> Any:
    import importlib

    module = importlib.import_module(spec.model_module)
    return getattr(module, spec.model_name)


def _serialize_cell(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, (datetime.datetime, datetime.date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    return value


def parse_detail_pagination(raw_limit: str | None, raw_offset: str | None) -> tuple[int, int]:
    """Clamp limit and offset query parameters safely."""
    try:
        limit = int(raw_limit) if raw_limit not in (None, "") else DEFAULT_DETAIL_LIMIT
    except (TypeError, ValueError):
        limit = DEFAULT_DETAIL_LIMIT
    try:
        offset = int(raw_offset) if raw_offset not in (None, "") else 0
    except (TypeError, ValueError):
        offset = 0
    limit = max(1, min(MAX_DETAIL_LIMIT, limit))
    offset = max(0, offset)
    return limit, offset


def build_reference_master_detail_payload(
    master_key: str,
    meta_by_key: dict[str, dict[str, Any]],
    *,
    q: str = "",
    limit: int = DEFAULT_DETAIL_LIMIT,
    offset: int = 0,
) -> dict[str, Any] | None:
    """Query a whitelisted reference master table with optional keyword search and pagination."""
    spec = REFERENCE_MASTER_DETAIL_SPECS.get(master_key)
    meta = meta_by_key.get(master_key)
    if spec is None or meta is None:
        return None

    clean_q = (q or "").strip()[:MAX_QUERY_LENGTH]
    model_cls = _resolve_model_class(spec)
    base_qs = model_cls.objects.all()
    total_count = int(base_qs.count())

    filtered_qs = base_qs
    if clean_q and spec.search_fields:
        query = Q()
        for field_name in spec.search_fields:
            query |= Q(**{f"{field_name}__icontains": clean_q})
        filtered_qs = base_qs.filter(query)
        filtered_count = int(filtered_qs.count())
    else:
        filtered_count = total_count

    col_keys = [c.key for c in spec.columns]
    raw_rows = list(filtered_qs.order_by(*spec.order_by).values(*col_keys)[offset : offset + limit])
    rows = [
        {col: _serialize_cell(row.get(col)) for col in col_keys}
        for row in raw_rows
    ]

    return {
        "master": meta,
        "columns": [c.to_dict() for c in spec.columns],
        "search_hint": spec.search_hint,
        "total_count": total_count,
        "filtered_count": filtered_count,
        "limit": limit,
        "offset": offset,
        "q": clean_q,
        "rows": rows,
    }
