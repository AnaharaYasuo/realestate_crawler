"""
地域・物件状態に基づく期待表面/実質利回り算定 ＆ 周辺賃料ベース10年保有DCF理論価格算出モジュール (Issue #1349)

【制約・設計原則】
1. AI（LLM / Gemini API 等）完全不使用: 100%決定論的・高速なマスタ参照＆数理モデルのみで完結。
2. ターゲットリーク完全遮断: 売出価格 (`price`) および掲載表面利回り (`grossYield`) は一切参照しない。
3. 全物件種別対応: `mansion`, `kodate`, `apartment`, `tochi` および各種投資系サブタイプに対応。
"""

import datetime
import math
from dataclasses import dataclass, replace
from typing import Any

from package.ml.features.appraisal import calculate_tochi_appraisal_factors
from package.ml.features.constants import LIFESPAN, REPLACEMENT_COSTS
from package.ml.features.legal_furuya import (
    extract_combined_text_for_prop,
    resolve_effective_land_price_multiplier,
)
from package.ml.features.parsers import (
    calculate_area_and_setback,
    calculate_chikunen_feature,
    calculate_shin_taishin,
    extract_clean_address,
    extract_group_labels,
    extract_traffic_and_walk_min,
    parse_floor_features,
    parse_kouzou,
    safe_float,
)
from package.ml.features.reference_data import (
    blend_land_prices,
    calculate_effective_walk_min,
    extract_macro_features,
    query_cap_rate_benchmark,
    query_future_population_features,
    query_hazard_features,
    query_micro_land_price_features,
    query_municipal_potential,
    query_rent_market_potential,
    query_station_volume,
    resolve_zone_limits,
)
from package.utils import converter
from package.utils.gsi_geocoder import lookup_cached_coordinates

PTYPE_MANSION = "mansion"
PTYPE_KODATE = "kodate"
PTYPE_APARTMENT = "apartment"
PTYPE_TOCHI = "tochi"
STRUCT_SRC = "SRC"
STRUCT_RC = "RC"
STRUCT_DEFAULT = "default"
TERM_UNBUILDABLE = "再建築不可"

from package.ml.constants import (
    DCF_DEMOLITION_UNIT_COST_MAN as _DEMOLITION_UNIT_COST_MAN,
    DCF_DISCOUNT_ILLIQUIDITY_SPREAD_PCT as _DISCOUNT_ILLIQUIDITY_SPREAD_PCT,
    DCF_HOLDING_YEARS as _HOLDING_YEARS,
    DCF_MIN_DEMOLITION_COST_MAN as _MIN_DEMOLITION_COST_MAN,
    DCF_PHYSICAL_FLOOR_HAIRCUT as _PHYSICAL_FLOOR_HAIRCUT,
    DCF_RENTABLE_RATIO_DEV as _RENTABLE_RATIO_DEV,
    DCF_SELLING_COST_RATIO as _SELLING_COST_RATIO,
    DCF_STRUCT_AGE_DECAY as _STRUCT_AGE_DECAY,
    DCF_STRUCT_CAP_SPREAD as _STRUCT_CAP_SPREAD,
    DCF_STRUCT_RENT_FACTOR as _STRUCT_RENT_FACTOR,
)

_RENO_CAPEX_MAN: dict[str, float] = {
    "tier_none": 0.0,
    "tier_light": 80.0,
    "tier_medium": 220.0,
    "tier_heavy": 480.0,
    "tier_full": 850.0,
}


@dataclass(slots=True, frozen=True)
class DCFValuationResult:
    """AI不使用の期待利回り・想定賃料・10年DCF理論価格算出結果"""

    expected_gross_yield: float
    expected_net_yield: float
    estimated_annual_rent: int
    dcf_theoretical_price: int


@dataclass(slots=True, frozen=True)
class DCFYearlyCashFlow:
    """10年保有DCFの年次キャッシュフロー内訳 (万円, Issue #2599)"""

    year: int
    gross_rent_man: float
    vacancy_rate_pct: float
    effective_rent_man: float
    opex_man: float
    capex_man: float
    land_rent_man: float
    ncf_man: float
    discount_factor: float
    pv_ncf_man: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "year": self.year,
            "gross_rent_man": self.gross_rent_man,
            "vacancy_rate_pct": self.vacancy_rate_pct,
            "effective_rent_man": self.effective_rent_man,
            "opex_man": self.opex_man,
            "capex_man": self.capex_man,
            "land_rent_man": self.land_rent_man,
            "ncf_man": self.ncf_man,
            "discount_factor": self.discount_factor,
            "pv_ncf_man": self.pv_ncf_man,
        }


@dataclass(slots=True, frozen=True)
class DCFLandResidualBasis:
    """10年後土地売却価格（残存価値）の算出根拠 (万円, Issue #2625)"""

    valuation_mode: str  # "mansion_land_share" | "direct_land_appraisal"
    area_m2: float
    area_is_estimated: bool
    mansion_land_share_ratio: float
    effective_land_area_m2: float
    avg_land_price_yen_m2: int
    land_unit_price_man_per_m2: float
    scale_discount: float
    road_frontage_mult: float
    rights_label: str
    rights_ratio: float
    unbuildable_discount: float
    effective_land_price_multiplier: float
    land_residual_man: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "valuation_mode": self.valuation_mode,
            "area_m2": self.area_m2,
            "area_is_estimated": self.area_is_estimated,
            "mansion_land_share_ratio": self.mansion_land_share_ratio,
            "effective_land_area_m2": self.effective_land_area_m2,
            "avg_land_price_yen_m2": self.avg_land_price_yen_m2,
            "land_unit_price_man_per_m2": self.land_unit_price_man_per_m2,
            "scale_discount": self.scale_discount,
            "road_frontage_mult": self.road_frontage_mult,
            "rights_label": self.rights_label,
            "rights_ratio": self.rights_ratio,
            "unbuildable_discount": self.unbuildable_discount,
            "effective_land_price_multiplier": self.effective_land_price_multiplier,
            "land_residual_man": self.land_residual_man,
        }


@dataclass(slots=True, frozen=True)
class DCFBuildingResidualBasis:
    """10年後建物売却価格（残存価値または解体費）の算出根拠 (万円, Issue #2625)"""

    valuation_mode: str  # "depreciated_replacement" | "demolition_cost" | "mansion_zero_residual" | "tochi_dev_new_build"
    structure: str
    lifespan_years: int
    current_age_years: float
    age_at_year10_years: float
    remaining_life_y10_years: float
    remaining_ratio_y10: float
    area_m2: float
    area_is_estimated: bool
    replacement_unit_cost_man_per_m2: float
    demolition_unit_cost_man_per_m2: float
    min_demolition_cost_man: float
    min_demolition_floor_applied: bool
    bldg_residual_y10_man: float
    demolition_cost_man: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "valuation_mode": self.valuation_mode,
            "structure": self.structure,
            "lifespan_years": self.lifespan_years,
            "current_age_years": self.current_age_years,
            "age_at_year10_years": self.age_at_year10_years,
            "remaining_life_y10_years": self.remaining_life_y10_years,
            "remaining_ratio_y10": self.remaining_ratio_y10,
            "area_m2": self.area_m2,
            "area_is_estimated": self.area_is_estimated,
            "replacement_unit_cost_man_per_m2": self.replacement_unit_cost_man_per_m2,
            "demolition_unit_cost_man_per_m2": self.demolition_unit_cost_man_per_m2,
            "min_demolition_cost_man": self.min_demolition_cost_man,
            "min_demolition_floor_applied": self.min_demolition_floor_applied,
            "bldg_residual_y10_man": self.bldg_residual_y10_man,
            "demolition_cost_man": self.demolition_cost_man,
        }


@dataclass(slots=True, frozen=True)
class DCFTerminalValueBreakdown:
    """10年後出口価値（ターミナルバリュー）算出内訳 (万円, Issue #2599)"""

    adopted_basis: str  # "income" | "physical_floor"
    adopted_tv_man: float
    discount_factor_y10: float
    pv_terminal_man: float
    year11_gross_rent_man: float
    year11_vacancy_rate_pct: float
    year11_ncf_man: float
    exit_cap_rate_pct: float
    exit_spread_pct: float
    selling_cost_ratio_pct: float
    income_tv_before_cost_man: float
    income_tv_net_man: float
    land_residual_man: float
    bldg_residual_y10_man: float
    demolition_cost_man: float
    physical_floor_tv_net_man: float
    physical_floor_haircut_ratio: float
    physical_floor_haircut_tv_man: float
    land_basis: DCFLandResidualBasis | None = None
    building_basis: DCFBuildingResidualBasis | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "adopted_basis": self.adopted_basis,
            "adopted_tv_man": self.adopted_tv_man,
            "discount_factor_y10": self.discount_factor_y10,
            "pv_terminal_man": self.pv_terminal_man,
            "year11_gross_rent_man": self.year11_gross_rent_man,
            "year11_vacancy_rate_pct": self.year11_vacancy_rate_pct,
            "year11_ncf_man": self.year11_ncf_man,
            "exit_cap_rate_pct": self.exit_cap_rate_pct,
            "exit_spread_pct": self.exit_spread_pct,
            "selling_cost_ratio_pct": self.selling_cost_ratio_pct,
            "income_tv_before_cost_man": self.income_tv_before_cost_man,
            "income_tv_net_man": self.income_tv_net_man,
            "land_residual_man": self.land_residual_man,
            "bldg_residual_y10_man": self.bldg_residual_y10_man,
            "demolition_cost_man": self.demolition_cost_man,
            "physical_floor_tv_net_man": self.physical_floor_tv_net_man,
            "physical_floor_haircut_ratio": self.physical_floor_haircut_ratio,
            "physical_floor_haircut_tv_man": self.physical_floor_haircut_tv_man,
            "land_basis": self.land_basis.to_dict() if self.land_basis is not None else None,
            "building_basis": self.building_basis.to_dict() if self.building_basis is not None else None,
        }


@dataclass(slots=True, frozen=True)
class DCFBreakdown:
    """10年保有DCF理論価格の完全計算内訳 (SSOT, Issue #2599)"""

    dcf_theoretical_price_man: int
    pv_ncf_total_man: float
    pv_terminal_man: float
    initial_capex_man: float
    land_floor_fallback_applied: bool
    unbuildable_tochi_cap_applied: bool
    holding_years: int
    expected_gross_yield_pct: float
    expected_net_yield_pct: float
    discount_rate_pct: float
    discount_illiquidity_spread_pct: float
    rent_decay_rate_pct: float
    initial_vacancy_rate_pct: float
    opex_ratio_pct: float
    capex_ratio_pct: float
    estimated_annual_rent_yen: int
    estimated_annual_rent_man: float
    annual_land_rent_man: float
    terminal_value: DCFTerminalValueBreakdown
    yearly_cash_flows: tuple[DCFYearlyCashFlow, ...]
    property_assumptions: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "dcf_theoretical_price_man": self.dcf_theoretical_price_man,
            "pv_ncf_total_man": self.pv_ncf_total_man,
            "pv_terminal_man": self.pv_terminal_man,
            "initial_capex_man": self.initial_capex_man,
            "land_floor_fallback_applied": self.land_floor_fallback_applied,
            "unbuildable_tochi_cap_applied": self.unbuildable_tochi_cap_applied,
            "holding_years": self.holding_years,
            "expected_gross_yield_pct": self.expected_gross_yield_pct,
            "expected_net_yield_pct": self.expected_net_yield_pct,
            "discount_rate_pct": self.discount_rate_pct,
            "discount_illiquidity_spread_pct": self.discount_illiquidity_spread_pct,
            "rent_decay_rate_pct": self.rent_decay_rate_pct,
            "initial_vacancy_rate_pct": self.initial_vacancy_rate_pct,
            "opex_ratio_pct": self.opex_ratio_pct,
            "capex_ratio_pct": self.capex_ratio_pct,
            "estimated_annual_rent_yen": self.estimated_annual_rent_yen,
            "estimated_annual_rent_man": self.estimated_annual_rent_man,
            "annual_land_rent_man": self.annual_land_rent_man,
            "terminal_value": self.terminal_value.to_dict(),
            "yearly_cash_flows": [row.to_dict() for row in self.yearly_cash_flows],
            "property_assumptions": dict(self.property_assumptions),
        }


@dataclass(slots=True, frozen=True)
class _PropertyContext:
    norm_type: str
    address1: str
    address2: str
    station1: str
    kouzou_cat: str
    chikunen: float
    effective_walk_min: float
    senyu_area: float
    tatemono_area: float
    tochi_area: float
    max_youseki: float
    actual_volume_limit: float
    scale_discount: float
    avg_land_price: float
    income: float
    passenger_volume: float
    pop_density: float
    future_pop_change: float
    flood_risk: int
    landslide_risk: int
    jgb_10y: float
    combined_text: str
    road_frontage_mult: float = 1.0
    effective_land_price_multiplier: float = 1.0
    shigaika_shinshaku_rate: float = 0.0


def _get_val(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(name, default)
    val = getattr(obj, name, default)
    if hasattr(val, "_mock_name") or type(val).__name__ in ("MagicMock", "AsyncMock", "Mock"):
        return default
    return val


def _normalize_ptype(property_type: str, property_obj: Any) -> str:
    raw = (property_type or str(_get_val(property_obj, "propertyType", "")) or "").strip().lower()
    cleaned = raw.replace("_", "")
    if cleaned == PTYPE_TOCHI or "land" in cleaned:
        return PTYPE_TOCHI
    if "kodate" in cleaned:
        return PTYPE_KODATE
    if cleaned == PTYPE_MANSION:
        return PTYPE_MANSION
    if any(k in cleaned for k in (PTYPE_APARTMENT, "invest", "building")):
        return PTYPE_APARTMENT
    return PTYPE_MANSION


def _resolve_chikunen(property_obj: Any, norm_type: str, base_date: datetime.date) -> float:
    if norm_type == PTYPE_TOCHI:
        return 0.0
    explicit_age = _get_val(property_obj, "chikunen", None)
    if explicit_age is not None:
        parsed_age = safe_float(explicit_age, None)
        if parsed_age is not None and parsed_age >= 0.0:
            return float(parsed_age)
    age, _ = calculate_chikunen_feature(property_obj, norm_type, base_date)
    return max(0.0, float(age))


def _resolve_dcf_coords(property_obj: Any, chome_group: str) -> tuple[float | None, float | None]:
    raw_lat = safe_float(_get_val(property_obj, "latitude", None) or _get_val(property_obj, "lat", None), None)
    raw_lon = safe_float(_get_val(property_obj, "longitude", None) or _get_val(property_obj, "lon", None), None)
    if raw_lat is not None and raw_lon is not None:
        return float(raw_lat), float(raw_lon)
    addr_q = str(_get_val(property_obj, "address", "") or chome_group or "")
    return lookup_cached_coordinates(addr_q) or (None, None)


def _build_property_context(property_obj: Any, property_type: str) -> _PropertyContext:
    norm_type = _normalize_ptype(property_type, property_obj)
    base_date = datetime.date.today()
    address1, address2, station1, _ = extract_clean_address(property_obj)
    max_youseki, _, _, _, _ = resolve_zone_limits(property_obj)
    avg_land_price, _, _, _ = blend_land_prices(address1, address2, max_youseki)
    _, chome_group = extract_group_labels(property_obj, address1, address2)
    lat_v, lon_v = _resolve_dcf_coords(property_obj, chome_group)
    avg_land_price, _ = query_micro_land_price_features(
        address1, address2, chome_group, max_youseki, int(avg_land_price),
        station_name=station1, latitude=lat_v, longitude=lon_v,
    )
    _, raw_inc, _, _, pop_density = query_municipal_potential(address1, address2)
    income = float(raw_inc) if raw_inc is not None else 3600.0
    st_vol = query_station_volume(station1)
    passenger_volume = float(st_vol) if st_vol is not None else 8000.0
    walk_min, bus_min, bus_walk, bus_use = extract_traffic_and_walk_min(property_obj)
    eff_walk = calculate_effective_walk_min(walk_min, bus_use, bus_min, bus_walk, pop_density)
    senyu_area, tatemono_area, tochi_area, setback_ratio = calculate_area_and_setback(property_obj, norm_type)

    if norm_type in (PTYPE_APARTMENT, PTYPE_KODATE) and tatemono_area <= 0.0:
        tatemono_area = float(safe_float(_get_val(property_obj, "buildingArea", 0.0), 0.0) or senyu_area)
    if norm_type != PTYPE_MANSION and tochi_area <= 0.0:
        tochi_area = float(safe_float(_get_val(property_obj, "landArea", 0.0), 0.0))

    base_scale = 300.0 if norm_type == PTYPE_APARTMENT else 150.0
    scale_discount = max(0.15, float((base_scale / tochi_area) ** 0.18)) if tochi_area > base_scale else 1.0
    tochi_factors = calculate_tochi_appraisal_factors(
        property_obj, norm_type, tochi_area, max_youseki, float(avg_land_price), setback_ratio, scale_discount
    )
    kouzou_raw = str(_get_val(property_obj, "kouzou", "") or _get_val(property_obj, "structure", "") or "")
    kouzou_cat = parse_kouzou(kouzou_raw)
    if kouzou_cat == STRUCT_DEFAULT:
        kouzou_cat = STRUCT_RC if norm_type in (PTYPE_MANSION, PTYPE_TOCHI) else "W"

    chikunen = _resolve_chikunen(property_obj, norm_type, base_date)
    future_pop_change, _, _, _ = query_future_population_features(address1, address2)
    flood_risk, landslide_risk = query_hazard_features(address1, address2)
    _, jgb_10y, _, _, _ = extract_macro_features(base_date, norm_type)
    combined_text = extract_combined_text_for_prop(property_obj)
    _, shinshaku_rate, eff_land_mult = resolve_effective_land_price_multiplier(
        property_obj=property_obj,
        property_type=norm_type,
        combined_text=combined_text,
        chimoku_str=tochi_factors.chimoku_str,
        road_width_val=float(tochi_factors.road_width_val),
        nearby_standard_price=float(avg_land_price),
    )

    return _PropertyContext(
        norm_type=norm_type,
        address1=address1,
        address2=address2,
        station1=station1,
        kouzou_cat=kouzou_cat,
        chikunen=chikunen,
        effective_walk_min=eff_walk,
        senyu_area=senyu_area,
        tatemono_area=tatemono_area,
        tochi_area=tochi_area,
        max_youseki=max_youseki,
        actual_volume_limit=tochi_factors.actual_volume_limit,
        scale_discount=scale_discount,
        avg_land_price=float(avg_land_price),
        income=income,
        passenger_volume=passenger_volume,
        pop_density=pop_density,
        future_pop_change=future_pop_change,
        flood_risk=flood_risk,
        landslide_risk=landslide_risk,
        jgb_10y=jgb_10y,
        combined_text=combined_text,
        road_frontage_mult=float(tochi_factors.road_condition_factor * tochi_factors.frontage_penalty_factor),
        effective_land_price_multiplier=eff_land_mult,
        shigaika_shinshaku_rate=shinshaku_rate,
    )


def _resolve_layout_bucket(property_obj: Any, unit_area: float) -> str:
    madori = str(_get_val(property_obj, "madori", "") or "").upper().strip()
    for token in ("1LDK", "2LDK", "3LDK", "1DK", "2DK", "3DK", "1R", "1K", "2K", "3K"):
        if token in madori:
            return token
    if "4" in madori or "5" in madori:
        return "4LDK+"
    if unit_area < 28.0:
        return "1K"
    if unit_area < 48.0:
        return "1LDK"
    if unit_area < 68.0:
        return "2LDK"
    return "3LDK"


_MAX_RENT_AREA_MANSION = 500.0
_MAX_RENT_AREA_KODATE = 1_500.0
_MAX_RENT_AREA_BULK = 10_000.0


def _resolve_rent_areas(property_obj: Any, ctx: _PropertyContext) -> tuple[float, float]:
    """(賃貸対象延床面積, 1戸あたり基準専有面積) を算出する"""
    if ctx.norm_type == PTYPE_MANSION:
        area = min(_MAX_RENT_AREA_MANSION, ctx.senyu_area) if ctx.senyu_area > 0.0 else 55.0
        return area, area
    if ctx.norm_type == PTYPE_KODATE:
        area = min(_MAX_RENT_AREA_KODATE, ctx.tatemono_area) if ctx.tatemono_area > 0.0 else 90.0
        return area, area
    if ctx.norm_type == PTYPE_TOCHI:
        land_m2 = min(_MAX_RENT_AREA_BULK, ctx.tochi_area) if ctx.tochi_area > 0.0 else 100.0
        eff_far = max(60.0, min(ctx.max_youseki, ctx.actual_volume_limit))
        rentable_m2 = min(_MAX_RENT_AREA_BULK, land_m2 * (eff_far / 100.0) * _RENTABLE_RATIO_DEV)
        return max(30.0, rentable_m2), 40.0

    total_m2 = min(_MAX_RENT_AREA_BULK, ctx.tatemono_area) if ctx.tatemono_area > 0.0 else 180.0
    soukosu = safe_float(_get_val(property_obj, "soukosu", None), 0.0) or 0.0
    unit_m2 = (total_m2 * 0.88 / soukosu) if soukosu >= 1.0 else min(45.0, max(22.0, total_m2 / 6.0))
    return min(_MAX_RENT_AREA_BULK, total_m2 * 0.90), max(16.0, unit_m2)


def _fallback_regional_rent_per_sqm(ctx: _PropertyContext) -> float:
    land_man = max(2.0, ctx.avg_land_price / 10000.0)
    from_land = 850.0 + 235.0 * math.sqrt(land_man)
    inc_factor = min(1.30, max(0.80, (ctx.income / 3600.0) ** 0.35))
    st_factor = min(1.18, max(0.90, 0.86 + 0.04 * math.log10(max(500.0, ctx.passenger_volume))))
    return min(8500.0, max(950.0, from_land * inc_factor * st_factor))


def _resolve_base_rent_per_sqm(property_obj: Any, ctx: _PropertyContext, unit_area: float) -> float:
    b_type = PTYPE_APARTMENT if ctx.norm_type == PTYPE_TOCHI else ctx.norm_type
    l_type = _resolve_layout_bucket(property_obj, unit_area)
    hit = query_rent_market_potential(
        prefecture=ctx.address1,
        city=ctx.address2,
        station_name=ctx.station1,
        building_type=b_type,
        layout_type=l_type,
    )
    if hit is not None and hit[0] > 0:
        return float(hit[0])
    return _fallback_regional_rent_per_sqm(ctx)


def _calc_walk_rent_factor(effective_walk_min: float) -> float:
    if effective_walk_min <= 5.0:
        return 1.05 - 0.004 * effective_walk_min
    if effective_walk_min <= 15.0:
        return 1.03 - 0.010 * (effective_walk_min - 5.0)
    return max(0.74, 0.93 - 0.013 * (effective_walk_min - 15.0))


def _calc_floor_and_quality_rent_factor(
    property_obj: Any,
    ctx: _PropertyContext,
    interior_score: float,
    layout_score: float,
) -> float:
    factor = 1.0
    if ctx.norm_type == PTYPE_MANSION:
        fl_feats = parse_floor_features(
            _get_val(property_obj, "kaisu", None) or _get_val(property_obj, "shozaikai", None),
            _get_val(property_obj, "chijoKaisu", None) or _get_val(property_obj, "tatemonoKaisu", None),
            ctx.combined_text,
        )
        if fl_feats["is_first_floor"] >= 0.5:
            factor *= 0.96
        else:
            factor *= min(1.08, 1.0 + max(0.0, fl_feats["floor_number"] - 2.0) * 0.006)

    saikou_text = f"{_get_val(property_obj, 'saikou', '') or ''} {_get_val(property_obj, 'kadobeya', '') or ''} {ctx.combined_text}"
    if "南" in saikou_text:
        factor *= 1.02
    if "角部屋" in saikou_text or "角住戸" in saikou_text:
        factor *= 1.02

    clamped_int = min(5.0, max(1.0, float(interior_score)))
    clamped_lay = min(5.0, max(1.0, float(layout_score)))
    quality_delta = ((clamped_int - 3.0) * 0.035) + ((clamped_lay - 3.0) * 0.015)
    return factor * (1.0 + quality_delta)


def estimate_market_rent(
    property_obj: Any,
    property_type: str,
    interior_score: float = 3.0,
    layout_score: float = 3.0,
    _ctx: _PropertyContext | None = None,
) -> int:
    """周辺家賃相場マスタ＋物件スペック味付けから適正年間満室想定賃料（円/年）を決定論的に推計する。"""
    ctx = _ctx or _build_property_context(property_obj, property_type)
    rentable_area, unit_area = _resolve_rent_areas(property_obj, ctx)
    base_sqm_rent = _resolve_base_rent_per_sqm(property_obj, ctx, unit_area)

    area_factor = min(1.24, max(0.78, (50.0 / max(15.0, unit_area)) ** 0.12))
    decay_rate, floor_ratio = _STRUCT_AGE_DECAY.get(ctx.kouzou_cat, _STRUCT_AGE_DECAY[STRUCT_DEFAULT])
    age_factor = 1.0 if ctx.norm_type == PTYPE_TOCHI else max(floor_ratio, 1.0 - decay_rate * ctx.chikunen)
    walk_factor = _calc_walk_rent_factor(ctx.effective_walk_min)
    struct_factor = _STRUCT_RENT_FACTOR.get(ctx.kouzou_cat, _STRUCT_RENT_FACTOR[STRUCT_DEFAULT])
    qual_factor = _calc_floor_and_quality_rent_factor(property_obj, ctx, interior_score, layout_score)

    monthly_rent = rentable_area * base_sqm_rent * area_factor * age_factor * walk_factor * struct_factor * qual_factor
    annual_rent = int(round(max(120_000.0, monthly_rent * 12.0), -3))
    return max(120_000, annual_rent)


def _resolve_benchmark_asset_type(ctx: _PropertyContext) -> str:
    if ctx.norm_type == PTYPE_MANSION:
        return PTYPE_MANSION
    if ctx.norm_type == PTYPE_KODATE:
        return PTYPE_KODATE
    return "apartment_rc" if ctx.kouzou_cat in (STRUCT_RC, STRUCT_SRC) else "apartment_wood"


def _calibrate_base_operating_vacancy(raw_vacancy_pct: float | None, avg_land_price: float) -> float:
    """
    統計上の総住宅空室率（12〜22%: 非流通空き家を含む）を、賃貸経営実務の経済的稼働空室損失率（3.5%〜9.0%）へ変換する。
    すでに経済的空室率スケール（<= 9.5%）の値が渡された場合はそのまま活かす。
    """
    if raw_vacancy_pct is None:
        if avg_land_price >= 500_000:
            return 0.040
        if avg_land_price >= 180_000:
            return 0.050
        return 0.062
    raw = max(0.0, float(raw_vacancy_pct))
    if raw <= 9.5:
        return min(0.090, max(0.032, raw / 100.0))
    calibrated = 0.040 + (raw - 10.0) * 0.0022
    return min(0.090, max(0.038, calibrated))


def _resolve_default_opex_ratio(norm_type: str) -> float:
    if norm_type == PTYPE_TOCHI:
        return 0.13
    if norm_type == PTYPE_MANSION:
        return 0.15
    return 0.17


def _resolve_anchor_net_cap_and_vacancy(ctx: _PropertyContext) -> tuple[float, float, float, str, str]:
    """(基準NCFキャップレート%, 標準OPEX比率0-1, 基準稼働空室率0-1, bench_source, matched_asset_type) を返す"""
    asset_key = _resolve_benchmark_asset_type(ctx)
    bench = query_cap_rate_benchmark(ctx.address1, ctx.address2, ctx.station1, asset_key)
    default_opex = _resolve_default_opex_ratio(ctx.norm_type)
    if bench and bench.standard_opex_ratio:
        std_opex = min(0.22, max(0.12, float(bench.standard_opex_ratio) / 100.0))
    else:
        std_opex = default_opex
    raw_vac = float(bench.rental_vacancy_rate) if (bench and bench.rental_vacancy_rate is not None) else None
    vac_base = _calibrate_base_operating_vacancy(raw_vac, ctx.avg_land_price)
    b_source = bench.source if bench else "land_fallback"
    b_asset = bench.asset_type if bench else asset_key

    if bench and bench.expected_net_cap_rate is not None:
        return float(bench.expected_net_cap_rate), std_opex, vac_base, b_source, b_asset
    if bench and bench.expected_gross_yield is not None:
        implied_net = float(bench.expected_gross_yield) * max(0.65, 1.0 - std_opex - vac_base)
        return max(3.0, implied_net), std_opex, vac_base, b_source, b_asset

    rf = max(0.3, min(2.5, ctx.jgb_10y))
    if ctx.avg_land_price >= 800_000:
        fallback_net = 3.1 + rf * 0.35
    elif ctx.avg_land_price >= 300_000:
        fallback_net = 3.9 + rf * 0.40
    elif ctx.avg_land_price >= 120_000:
        fallback_net = 4.7 + rf * 0.45
    else:
        fallback_net = 5.5 + rf * 0.45
    return fallback_net, std_opex, vac_base, "land_fallback", "all"


def _resolve_incremental_struct_spread(kouzou_cat: str, matched_asset_type: str) -> float:
    """ベンチマークのアセット種別に構造スプレッドが織り込み済みの場合は二重計上を回避する。"""
    if matched_asset_type in (PTYPE_KODATE, "apartment_wood"):
        if kouzou_cat in (STRUCT_RC, STRUCT_SRC):
            return -0.35
        if kouzou_cat == "S":
            return -0.20
        if kouzou_cat == "LS":
            return -0.10
        return 0.0
    if matched_asset_type in (PTYPE_MANSION, "apartment_rc"):
        if kouzou_cat == STRUCT_SRC:
            return -0.08
        if kouzou_cat == STRUCT_RC:
            return 0.0
        return _STRUCT_CAP_SPREAD.get(kouzou_cat, 0.30) * 0.75
    return _STRUCT_CAP_SPREAD.get(kouzou_cat, 0.35)


def _calc_relative_age_and_walk_spread(
    ctx: _PropertyContext,
    bench_source: str,
) -> float:
    is_institutional = bench_source == "jrei_survey"
    base_age = 10.0 if is_institutional else 20.0
    base_walk = 7.0 if is_institutional else 10.0

    if ctx.norm_type == PTYPE_TOCHI:
        age_spread = -0.10
    else:
        lifespan = max(22.0, float(LIFESPAN.get(ctx.kouzou_cat, 30)))
        rel_age = (ctx.chikunen - base_age) / lifespan
        age_spread = min(0.85, max(-0.45, rel_age * 0.55))

    walk_diff = ctx.effective_walk_min - base_walk
    if walk_diff >= 0.0:
        walk_spread = min(0.65, walk_diff * 0.045)
    else:
        walk_spread = max(-0.15, walk_diff * 0.020)
    return age_spread + walk_spread


def _calc_regional_and_condition_spread(
    property_obj: Any,
    ctx: _PropertyContext,
    interior_score: float,
    bench_source: str = "jrei_survey",
    matched_asset_type: str = "all",
) -> float:
    spread = _resolve_incremental_struct_spread(ctx.kouzou_cat, matched_asset_type)
    spread += _calc_relative_age_and_walk_spread(ctx, bench_source)

    if ctx.norm_type != PTYPE_TOCHI and calculate_shin_taishin(property_obj, ctx.chikunen) == 0:
        spread += 0.30
    if ctx.future_pop_change < -8.0:
        spread += min(0.45, abs(ctx.future_pop_change + 8.0) * 0.025)
    elif ctx.future_pop_change > 3.0:
        spread -= min(0.20, (ctx.future_pop_change - 3.0) * 0.025)

    spread += (ctx.flood_risk * 0.05) + (ctx.landslide_risk * 0.07)
    spread -= (min(5.0, max(1.0, float(interior_score))) - 3.0) * 0.10
    return spread


def _calc_legal_and_defect_spread(property_obj: Any, combined_text: str) -> float:
    spread = 0.0
    tochikenri = str(_get_val(property_obj, "tochikenri", "") or "")
    rights_text = f"{tochikenri} {combined_text}"
    if any(k in rights_text for k in ("借地", "地上権", "賃借", "定借")):
        spread += 1.15
    if TERM_UNBUILDABLE in rights_text:
        spread += 2.40
    if "市街化調整" in rights_text or "調整区域" in rights_text:
        spread += 1.20
    if "告知事項" in rights_text or "心理的瑕疵" in rights_text:
        spread += 1.00
    if "私道負担有" in rights_text or "私道負担あり" in rights_text:
        spread += 0.25
    return spread


def _extract_annual_land_rent_yen(property_obj: Any) -> int:
    raw_chidai = _get_val(property_obj, "chidai", None)
    if raw_chidai is None:
        chidai_str = str(_get_val(property_obj, "chidaiStr", "") or "")
        if chidai_str:
            raw_chidai = converter.parse_chidai(chidai_str)
    val = safe_float(raw_chidai, 0.0) or 0.0
    return int(val * 12.0) if val > 0.0 else 0


def _extract_mansion_annual_hoa_yen(property_obj: Any) -> float:
    kanri = safe_float(_get_val(property_obj, "kanrihi", 0), 0.0) or 0.0
    syuzen = safe_float(_get_val(property_obj, "syuzenTsumitate", 0), 0.0) or 0.0
    if kanri > 200_000.0:
        kanri /= 10000.0
    if syuzen > 200_000.0:
        syuzen /= 10000.0
    return (kanri + syuzen) * 12.0


def _resolve_opex_and_vacancy(
    property_obj: Any,
    ctx: _PropertyContext,
    estimated_annual_rent: int,
    std_opex: float,
    vac_base: float,
) -> tuple[float, float, float]:
    """(稼働空室損失率, DCF計算用実額反映OPEX率, 期待表面利回り換算用実効OPEX率) を返す"""
    age_vac_add = 0.0 if ctx.norm_type == PTYPE_TOCHI else min(0.032, ctx.chikunen * 0.0007)
    walk_vac_add = max(0.0, min(0.025, (ctx.effective_walk_min - 10.0) * 0.0018))
    vacancy_rate = min(0.125, max(0.030, vac_base + age_vac_add + walk_vac_add))

    if ctx.norm_type == PTYPE_MANSION and estimated_annual_rent > 0:
        hoa_annual = _extract_mansion_annual_hoa_yen(property_obj)
        if hoa_annual <= 0.0:
            # 管理費・修繕積立金欠損時の 0 円楽観評価を防ぎ、専有面積ベースの保守的 HOA を充当 (Issue #2791)
            area_val = float(getattr(ctx, "senyu_area", 0.0) or getattr(ctx, "tatemono_area", 0.0) or 50.0)
            est_monthly_hoa = max(15_000.0, area_val * 400.0)
            hoa_annual = est_monthly_hoa * 12.0
        hoa_ratio = hoa_annual / float(estimated_annual_rent)
        dcf_opex_ratio = min(0.50, max(0.12, hoa_ratio + 0.05))
        yield_opex_ratio = min(0.28, max(0.13, 0.08 + hoa_ratio * 0.62))
        return vacancy_rate, dcf_opex_ratio, yield_opex_ratio

    age_opex_add = 0.0 if ctx.norm_type == PTYPE_TOCHI else min(0.035, ctx.chikunen * 0.0008)
    opex_ratio = min(0.26, max(0.12, std_opex + age_opex_add))
    return vacancy_rate, opex_ratio, opex_ratio


def calculate_expected_yields(
    property_obj: Any,
    property_type: str,
    estimated_annual_rent: int,
    interior_score: float = 3.0,
    _ctx: _PropertyContext | None = None,
) -> tuple[float, float, float, float]:
    """
    地域・物件状態に基づき (expected_gross_yield%, expected_net_yield%, vacancy_rate, dcf_opex_ratio) を算出する。
    """
    ctx = _ctx or _build_property_context(property_obj, property_type)
    anchor_net, std_opex, vac_base, bench_source, matched_asset = _resolve_anchor_net_cap_and_vacancy(ctx)
    cond_spread = _calc_regional_and_condition_spread(
        property_obj,
        ctx,
        interior_score,
        bench_source=bench_source,
        matched_asset_type=matched_asset,
    )
    legal_spread = _calc_legal_and_defect_spread(property_obj, ctx.combined_text)

    net_yield = min(14.5, max(2.8, anchor_net + cond_spread + legal_spread))
    vacancy_rate, dcf_opex_ratio, yield_opex_ratio = _resolve_opex_and_vacancy(
        property_obj, ctx, estimated_annual_rent, std_opex, vac_base
    )
    land_rent_yen = _extract_annual_land_rent_yen(property_obj)
    land_rent_ratio = (land_rent_yen / float(estimated_annual_rent)) if estimated_annual_rent > 0 else 0.0

    ncf_margin = max(0.56, (1.0 - vacancy_rate) - yield_opex_ratio - min(0.18, land_rent_ratio * 0.75))
    gross_yield = min(22.0, max(net_yield + 0.5, net_yield / ncf_margin))
    return round(gross_yield, 2), round(net_yield, 2), vacancy_rate, dcf_opex_ratio


def _resolve_rights_info(combined_text: str, chikunen: float) -> tuple[str, float]:
    if "底地" in combined_text or "貸地" in combined_text:
        return "底地・貸地", 0.20
    if "定期" in combined_text or "定借" in combined_text:
        rem = max(0.20, (50.0 - chikunen) / 50.0) if chikunen > 0 else 0.50
        return "定期借地", 0.70 * rem
    if any(k in combined_text for k in ("借地", "地上権", "賃借")):
        return "普通借地", 0.65
    return "所有権", 1.0


def _resolve_rights_ratio(combined_text: str, chikunen: float) -> float:
    return _resolve_rights_info(combined_text, chikunen)[1]


def _calc_land_residual_with_basis(ctx: _PropertyContext) -> tuple[float, DCFLandResidualBasis]:
    rights_label, rights_ratio = _resolve_rights_info(ctx.combined_text, ctx.chikunen)
    unbuildable_discount = 0.55 if TERM_UNBUILDABLE in ctx.combined_text else 1.0
    unit_price_man = ctx.avg_land_price / 10000.0
    if ctx.norm_type == PTYPE_MANSION:
        area_is_estimated = ctx.senyu_area <= 0.0
        eff_area = ctx.senyu_area if not area_is_estimated else 55.0
        share_ratio = 0.20
        eff_land_area = eff_area * share_ratio
        land_man = eff_land_area * unit_price_man * rights_ratio * unbuildable_discount
        basis = DCFLandResidualBasis(
            valuation_mode="mansion_land_share",
            area_m2=round(eff_area, 1),
            area_is_estimated=area_is_estimated,
            mansion_land_share_ratio=share_ratio,
            effective_land_area_m2=round(eff_land_area, 2),
            avg_land_price_yen_m2=round(ctx.avg_land_price),
            land_unit_price_man_per_m2=round(unit_price_man, 2),
            scale_discount=1.0,
            road_frontage_mult=1.0,
            rights_label=rights_label,
            rights_ratio=round(rights_ratio, 4),
            unbuildable_discount=round(unbuildable_discount, 4),
            effective_land_price_multiplier=1.0,
            land_residual_man=round(land_man, 1),
        )
        return land_man, basis

    area_is_estimated = ctx.tochi_area <= 0.0
    eff_land = ctx.tochi_area if not area_is_estimated else 100.0
    shigaika_discount = float(ctx.effective_land_price_multiplier)
    land_man = (
        eff_land
        * unit_price_man
        * ctx.scale_discount
        * ctx.road_frontage_mult
        * rights_ratio
        * unbuildable_discount
        * shigaika_discount
    )
    basis = DCFLandResidualBasis(
        valuation_mode="direct_land_appraisal",
        area_m2=round(eff_land, 1),
        area_is_estimated=area_is_estimated,
        mansion_land_share_ratio=1.0,
        effective_land_area_m2=round(eff_land, 1),
        avg_land_price_yen_m2=round(ctx.avg_land_price),
        land_unit_price_man_per_m2=round(unit_price_man, 2),
        scale_discount=round(ctx.scale_discount, 4),
        road_frontage_mult=round(ctx.road_frontage_mult, 4),
        rights_label=rights_label,
        rights_ratio=round(rights_ratio, 4),
        unbuildable_discount=round(unbuildable_discount, 4),
        effective_land_price_multiplier=round(shigaika_discount, 4),
        land_residual_man=round(land_man, 1),
    )
    return land_man, basis


def _calc_land_residual_man(ctx: _PropertyContext) -> float:
    return _calc_land_residual_with_basis(ctx)[0]


def _estimate_tochi_dev_residual_and_capex(
    property_obj: Any,
    ctx: _PropertyContext,
    lifespan: float,
    unit_cost: float,
) -> tuple[float, float, float, float]:
    rentable_area, _ = _resolve_rent_areas(property_obj, ctx)
    gross_build_area = rentable_area / _RENTABLE_RATIO_DEV
    dev_cost_man = gross_build_area * max(22.0, unit_cost * 1.08)
    if "古家" in ctx.combined_text and "更地渡" not in ctx.combined_text:
        dev_cost_man += 180.0
    rem_y10 = max(0.15, (lifespan - 10.0) / max(1.0, lifespan))
    bldg_y10 = gross_build_area * unit_cost * rem_y10
    return bldg_y10, dev_cost_man, gross_build_area, rem_y10


def _estimate_y10_residuals_and_initial_capex_with_basis(
    property_obj: Any,
    ctx: _PropertyContext,
) -> tuple[float, float, float, DCFLandResidualBasis, DCFBuildingResidualBasis]:
    """(10年後土地残存価値[万], 10年後建物残存価値[万], 初期CapEx・開発建築費[万], 土地根拠, 建物根拠)"""
    land_man, land_basis = _calc_land_residual_with_basis(ctx)
    lifespan = float(LIFESPAN.get(ctx.kouzou_cat, 30))
    unit_cost = float(REPLACEMENT_COSTS.get(ctx.kouzou_cat, 20.0))
    demo_unit_cost = float(
        _DEMOLITION_UNIT_COST_MAN.get(ctx.kouzou_cat, _DEMOLITION_UNIT_COST_MAN[STRUCT_DEFAULT])
    )

    if ctx.norm_type == PTYPE_TOCHI:
        bldg_y10, dev_cost_man, gross_build_area, rem_y10 = _estimate_tochi_dev_residual_and_capex(
            property_obj, ctx, lifespan, unit_cost
        )
        bldg_basis = DCFBuildingResidualBasis(
            valuation_mode="tochi_dev_new_build",
            structure=ctx.kouzou_cat,
            lifespan_years=int(lifespan),
            current_age_years=0.0,
            age_at_year10_years=float(_HOLDING_YEARS),
            remaining_life_y10_years=round(max(0.0, lifespan - float(_HOLDING_YEARS)), 1),
            remaining_ratio_y10=round(rem_y10, 4),
            area_m2=round(gross_build_area, 1),
            area_is_estimated=ctx.tochi_area <= 0.0,
            replacement_unit_cost_man_per_m2=round(unit_cost, 2),
            demolition_unit_cost_man_per_m2=round(demo_unit_cost, 2),
            min_demolition_cost_man=float(_MIN_DEMOLITION_COST_MAN),
            min_demolition_floor_applied=False,
            bldg_residual_y10_man=round(bldg_y10, 1),
            demolition_cost_man=0.0,
        )
        return land_man, bldg_y10, dev_cost_man, land_basis, bldg_basis

    raw_bldg = ctx.senyu_area if ctx.norm_type == PTYPE_MANSION else ctx.tatemono_area
    bldg_area_estimated = raw_bldg <= 0.0
    bldg_area = raw_bldg if not bldg_area_estimated else 60.0
    age_y10 = ctx.chikunen + float(_HOLDING_YEARS)
    if age_y10 >= lifespan:
        if ctx.norm_type == PTYPE_MANSION:
            bldg_y10 = 0.0
            bldg_basis = DCFBuildingResidualBasis(
                valuation_mode="mansion_zero_residual",
                structure=ctx.kouzou_cat,
                lifespan_years=int(lifespan),
                current_age_years=round(ctx.chikunen, 1),
                age_at_year10_years=round(age_y10, 1),
                remaining_life_y10_years=0.0,
                remaining_ratio_y10=0.0,
                area_m2=round(bldg_area, 1),
                area_is_estimated=bldg_area_estimated,
                replacement_unit_cost_man_per_m2=round(unit_cost, 2),
                demolition_unit_cost_man_per_m2=round(demo_unit_cost, 2),
                min_demolition_cost_man=float(_MIN_DEMOLITION_COST_MAN),
                min_demolition_floor_applied=False,
                bldg_residual_y10_man=0.0,
                demolition_cost_man=0.0,
            )
        else:
            raw_demo = bldg_area * demo_unit_cost
            demo_cost = max(_MIN_DEMOLITION_COST_MAN, raw_demo)
            bldg_y10 = -demo_cost
            bldg_basis = DCFBuildingResidualBasis(
                valuation_mode="demolition_cost",
                structure=ctx.kouzou_cat,
                lifespan_years=int(lifespan),
                current_age_years=round(ctx.chikunen, 1),
                age_at_year10_years=round(age_y10, 1),
                remaining_life_y10_years=0.0,
                remaining_ratio_y10=0.0,
                area_m2=round(bldg_area, 1),
                area_is_estimated=bldg_area_estimated,
                replacement_unit_cost_man_per_m2=round(unit_cost, 2),
                demolition_unit_cost_man_per_m2=round(demo_unit_cost, 2),
                min_demolition_cost_man=float(_MIN_DEMOLITION_COST_MAN),
                min_demolition_floor_applied=raw_demo < _MIN_DEMOLITION_COST_MAN,
                bldg_residual_y10_man=round(bldg_y10, 1),
                demolition_cost_man=round(demo_cost, 1),
            )
    else:
        rem_life = lifespan - age_y10
        rem_ratio = rem_life / lifespan
        bldg_y10 = bldg_area * unit_cost * rem_ratio
        bldg_basis = DCFBuildingResidualBasis(
            valuation_mode="depreciated_replacement",
            structure=ctx.kouzou_cat,
            lifespan_years=int(lifespan),
            current_age_years=round(ctx.chikunen, 1),
            age_at_year10_years=round(age_y10, 1),
            remaining_life_y10_years=round(rem_life, 1),
            remaining_ratio_y10=round(rem_ratio, 4),
            area_m2=round(bldg_area, 1),
            area_is_estimated=bldg_area_estimated,
            replacement_unit_cost_man_per_m2=round(unit_cost, 2),
            demolition_unit_cost_man_per_m2=round(demo_unit_cost, 2),
            min_demolition_cost_man=float(_MIN_DEMOLITION_COST_MAN),
            min_demolition_floor_applied=False,
            bldg_residual_y10_man=round(bldg_y10, 1),
            demolition_cost_man=0.0,
        )

    reno_tier = str(_get_val(property_obj, "renovation_budget_tier", "") or "")
    init_capex = _RENO_CAPEX_MAN.get(reno_tier, 0.0)
    if init_capex <= 0.0 and ctx.chikunen >= 32.0:
        init_capex = min(350.0, bldg_area * 1.8)
    return land_man, bldg_y10, init_capex, land_basis, bldg_basis


def _estimate_y10_residuals_and_initial_capex(
    property_obj: Any,
    ctx: _PropertyContext,
) -> tuple[float, float, float]:
    """(10年後土地残存価値[万], 10年後建物残存価値[万], 初期CapEx・開発建築費[万])"""
    land_man, bldg_y10, init_capex, _, _ = _estimate_y10_residuals_and_initial_capex_with_basis(
        property_obj, ctx
    )
    return land_man, bldg_y10, init_capex


def calculate_dcf_breakdown(
    estimated_annual_rent: int,
    expected_net_yield: float,
    vacancy_rate: float,
    opex_ratio: float,
    annual_land_rent_yen: int,
    land_residual_man: float,
    bldg_residual_y10_man: float,
    initial_capex_man: float = 0.0,
    rent_decay_rate: float = 0.007,
    capex_ratio: float = 0.04,
    exit_spread_pct: float = 0.65,
    expected_gross_yield: float = 0.0,
    property_assumptions: dict[str, Any] | None = None,
) -> DCFBreakdown:
    """10年保有DCF法の完全計算内訳を単一ソース（SSOT）で算出する (Issue #2599)。"""
    g0_man = max(0.0, float(estimated_annual_rent) / 10000.0)
    land_rent_man = max(0.0, float(annual_land_rent_yen) / 10000.0)
    discount_rate_pct = expected_net_yield + _DISCOUNT_ILLIQUIDITY_SPREAD_PCT
    exit_cap_rate_pct = expected_net_yield + exit_spread_pct

    if estimated_annual_rent <= 0 or expected_net_yield <= 0.0:
        empty_tv = DCFTerminalValueBreakdown(
            adopted_basis="income",
            adopted_tv_man=0.0,
            discount_factor_y10=0.0,
            pv_terminal_man=0.0,
            year11_gross_rent_man=0.0,
            year11_vacancy_rate_pct=round(vacancy_rate * 100.0, 2),
            year11_ncf_man=0.0,
            exit_cap_rate_pct=round(exit_cap_rate_pct, 2),
            exit_spread_pct=round(exit_spread_pct, 2),
            selling_cost_ratio_pct=round(_SELLING_COST_RATIO * 100.0, 2),
            income_tv_before_cost_man=0.0,
            income_tv_net_man=0.0,
            land_residual_man=round(land_residual_man, 1),
            bldg_residual_y10_man=round(bldg_residual_y10_man, 1),
            demolition_cost_man=round(max(0.0, -bldg_residual_y10_man), 1),
            physical_floor_tv_net_man=0.0,
            physical_floor_haircut_ratio=_PHYSICAL_FLOOR_HAIRCUT,
            physical_floor_haircut_tv_man=0.0,
        )
        return DCFBreakdown(
            dcf_theoretical_price_man=0,
            pv_ncf_total_man=0.0,
            pv_terminal_man=0.0,
            initial_capex_man=round(initial_capex_man, 1),
            land_floor_fallback_applied=False,
            unbuildable_tochi_cap_applied=False,
            holding_years=_HOLDING_YEARS,
            expected_gross_yield_pct=round(expected_gross_yield, 2),
            expected_net_yield_pct=round(expected_net_yield, 2),
            discount_rate_pct=round(discount_rate_pct, 2),
            discount_illiquidity_spread_pct=round(_DISCOUNT_ILLIQUIDITY_SPREAD_PCT, 2),
            rent_decay_rate_pct=round(rent_decay_rate * 100.0, 2),
            initial_vacancy_rate_pct=round(vacancy_rate * 100.0, 2),
            opex_ratio_pct=round(opex_ratio * 100.0, 2),
            capex_ratio_pct=round(capex_ratio * 100.0, 2),
            estimated_annual_rent_yen=max(0, int(estimated_annual_rent)),
            estimated_annual_rent_man=round(g0_man, 1),
            annual_land_rent_man=round(land_rent_man, 1),
            terminal_value=empty_tv,
            yearly_cash_flows=(),
            property_assumptions=dict(property_assumptions or {}),
        )

    discount_rate = discount_rate_pct / 100.0
    exit_cap_rate = exit_cap_rate_pct / 100.0

    pv_ncf_sum = 0.0
    yearly_rows: list[DCFYearlyCashFlow] = []
    for t in range(1, _HOLDING_YEARS + 1):
        gt = g0_man * ((1.0 - rent_decay_rate) ** (t - 1))
        vt = min(0.28, vacancy_rate + 0.0025 * (t - 1))
        eff_rent = gt * (1.0 - vt)
        opex_t = gt * opex_ratio
        capex_t = gt * capex_ratio
        ncf_t = gt * (1.0 - vt - opex_ratio - capex_ratio) - land_rent_man
        df_t = 1.0 / ((1.0 + discount_rate) ** t)
        pv_t = ncf_t * df_t
        pv_ncf_sum += pv_t
        yearly_rows.append(
            DCFYearlyCashFlow(
                year=t,
                gross_rent_man=round(gt, 1),
                vacancy_rate_pct=round(vt * 100.0, 2),
                effective_rent_man=round(eff_rent, 1),
                opex_man=round(opex_t, 1),
                capex_man=round(capex_t, 1),
                land_rent_man=round(land_rent_man, 1),
                ncf_man=round(ncf_t, 1),
                discount_factor=round(df_t, 4),
                pv_ncf_man=round(pv_t, 1),
            )
        )

    g11 = g0_man * ((1.0 - rent_decay_rate) ** _HOLDING_YEARS)
    v11 = min(0.30, vacancy_rate + 0.0025 * _HOLDING_YEARS)
    ncf_11 = max(0.0, g11 * (1.0 - v11 - opex_ratio - capex_ratio) - land_rent_man)
    income_tv_before_cost = ncf_11 / exit_cap_rate
    income_tv = income_tv_before_cost * (1.0 - _SELLING_COST_RATIO)
    physical_floor_tv = max(0.0, land_residual_man + bldg_residual_y10_man) * (1.0 - _SELLING_COST_RATIO)
    physical_floor_haircut_tv = physical_floor_tv * _PHYSICAL_FLOOR_HAIRCUT

    if physical_floor_haircut_tv > income_tv:
        adopted_basis = "physical_floor"
        terminal_value = physical_floor_haircut_tv
    else:
        adopted_basis = "income"
        terminal_value = income_tv

    df_10 = 1.0 / ((1.0 + discount_rate) ** _HOLDING_YEARS)
    pv_tv = terminal_value * df_10

    total_dcf_man = pv_ncf_sum + pv_tv - initial_capex_man
    land_floor_fallback_applied = False
    if total_dcf_man <= 0.0 and land_residual_man > 0.0:
        total_dcf_man = land_residual_man * 0.65
        land_floor_fallback_applied = True

    tv_breakdown = DCFTerminalValueBreakdown(
        adopted_basis=adopted_basis,
        adopted_tv_man=round(terminal_value, 1),
        discount_factor_y10=round(df_10, 4),
        pv_terminal_man=round(pv_tv, 1),
        year11_gross_rent_man=round(g11, 1),
        year11_vacancy_rate_pct=round(v11 * 100.0, 2),
        year11_ncf_man=round(ncf_11, 1),
        exit_cap_rate_pct=round(exit_cap_rate_pct, 2),
        exit_spread_pct=round(exit_spread_pct, 2),
        selling_cost_ratio_pct=round(_SELLING_COST_RATIO * 100.0, 2),
        income_tv_before_cost_man=round(income_tv_before_cost, 1),
        income_tv_net_man=round(income_tv, 1),
        land_residual_man=round(land_residual_man, 1),
        bldg_residual_y10_man=round(bldg_residual_y10_man, 1),
        demolition_cost_man=round(max(0.0, -bldg_residual_y10_man), 1),
        physical_floor_tv_net_man=round(physical_floor_tv, 1),
        physical_floor_haircut_ratio=_PHYSICAL_FLOOR_HAIRCUT,
        physical_floor_haircut_tv_man=round(physical_floor_haircut_tv, 1),
    )

    return DCFBreakdown(
        dcf_theoretical_price_man=max(0, round(total_dcf_man)),
        pv_ncf_total_man=round(pv_ncf_sum, 1),
        pv_terminal_man=round(pv_tv, 1),
        initial_capex_man=round(initial_capex_man, 1),
        land_floor_fallback_applied=land_floor_fallback_applied,
        unbuildable_tochi_cap_applied=False,
        holding_years=_HOLDING_YEARS,
        expected_gross_yield_pct=round(expected_gross_yield, 2),
        expected_net_yield_pct=round(expected_net_yield, 2),
        discount_rate_pct=round(discount_rate_pct, 2),
        discount_illiquidity_spread_pct=round(_DISCOUNT_ILLIQUIDITY_SPREAD_PCT, 2),
        rent_decay_rate_pct=round(rent_decay_rate * 100.0, 2),
        initial_vacancy_rate_pct=round(vacancy_rate * 100.0, 2),
        opex_ratio_pct=round(opex_ratio * 100.0, 2),
        capex_ratio_pct=round(capex_ratio * 100.0, 2),
        estimated_annual_rent_yen=int(estimated_annual_rent),
        estimated_annual_rent_man=round(g0_man, 1),
        annual_land_rent_man=round(land_rent_man, 1),
        terminal_value=tv_breakdown,
        yearly_cash_flows=tuple(yearly_rows),
        property_assumptions=dict(property_assumptions or {}),
    )


def calculate_dcf_theoretical_price(
    estimated_annual_rent: int,
    expected_net_yield: float,
    vacancy_rate: float,
    opex_ratio: float,
    annual_land_rent_yen: int,
    land_residual_man: float,
    bldg_residual_y10_man: float,
    initial_capex_man: float = 0.0,
    rent_decay_rate: float = 0.007,
    capex_ratio: float = 0.04,
    exit_spread_pct: float = 0.65,
) -> int:
    """10年保有DCF法により割引現在価値＋10年後復帰価値からDCF理論価格（万円）を逆算する。"""
    return calculate_dcf_breakdown(
        estimated_annual_rent=estimated_annual_rent,
        expected_net_yield=expected_net_yield,
        vacancy_rate=vacancy_rate,
        opex_ratio=opex_ratio,
        annual_land_rent_yen=annual_land_rent_yen,
        land_residual_man=land_residual_man,
        bldg_residual_y10_man=bldg_residual_y10_man,
        initial_capex_man=initial_capex_man,
        rent_decay_rate=rent_decay_rate,
        capex_ratio=capex_ratio,
        exit_spread_pct=exit_spread_pct,
    ).dcf_theoretical_price_man


def _resolve_rent_decay_and_capex_ratio(ctx: _PropertyContext) -> tuple[float, float]:
    if ctx.future_pop_change < -5.0:
        pop_adj = 0.0015
    elif ctx.future_pop_change > 2.0:
        pop_adj = -0.0015
    else:
        pop_adj = 0.0
    rent_decay = min(0.014, max(0.004, 0.007 + pop_adj))

    if ctx.chikunen < 10.0:
        capex_ratio = 0.030
    elif ctx.chikunen < 25.0:
        capex_ratio = 0.045
    else:
        capex_ratio = 0.060
    return rent_decay, capex_ratio


def evaluate_dcf_with_breakdown(
    property_obj: Any,
    property_type: str,
    interior_score: float = 3.0,
    layout_score: float = 3.0,
) -> tuple[DCFValuationResult, DCFBreakdown]:
    """
    単一物件オブジェクトまたは辞書に対して、AI不使用で期待利回り・想定年間賃料・10年DCF理論価格と
    その完全計算内訳（DCFBreakdown）を単一ソースで算出する (Issue #2599)。
    """
    ctx = _build_property_context(property_obj, property_type)
    rentable_area, _ = _resolve_rent_areas(property_obj, ctx)
    annual_rent = estimate_market_rent(
        property_obj, property_type, interior_score=interior_score, layout_score=layout_score, _ctx=ctx
    )
    gross_yield, net_yield, vac_rate, opex_ratio = calculate_expected_yields(
        property_obj, property_type, estimated_annual_rent=annual_rent, interior_score=interior_score, _ctx=ctx
    )
    land_rent_yen = _extract_annual_land_rent_yen(property_obj)
    land_res_man, bldg_y10_man, init_capex_man, land_basis, bldg_basis = (
        _estimate_y10_residuals_and_initial_capex_with_basis(property_obj, ctx)
    )
    rent_decay, capex_ratio = _resolve_rent_decay_and_capex_ratio(ctx)
    exit_spread = 0.50 if ctx.kouzou_cat in (STRUCT_RC, STRUCT_SRC) else 0.75
    lifespan = float(LIFESPAN.get(ctx.kouzou_cat, 30))
    demo_unit_cost = float(
        _DEMOLITION_UNIT_COST_MAN.get(ctx.kouzou_cat, _DEMOLITION_UNIT_COST_MAN[STRUCT_DEFAULT])
    )
    prop_assumptions = {
        "property_type": ctx.norm_type,
        "structure": ctx.kouzou_cat,
        "age_years": round(ctx.chikunen, 1),
        "lifespan_years": int(lifespan),
        "rentable_area_m2": round(rentable_area, 1),
        "land_area_m2": round(ctx.tochi_area, 1),
        "building_area_m2": round(ctx.senyu_area if ctx.norm_type == PTYPE_MANSION else ctx.tatemono_area, 1),
        "avg_land_price_yen_m2": round(ctx.avg_land_price),
        "demolition_unit_cost_man_per_m2": demo_unit_cost,
        "future_pop_change_pct": round(ctx.future_pop_change, 2),
    }

    breakdown = calculate_dcf_breakdown(
        estimated_annual_rent=annual_rent,
        expected_net_yield=net_yield,
        vacancy_rate=vac_rate,
        opex_ratio=opex_ratio,
        annual_land_rent_yen=land_rent_yen,
        land_residual_man=land_res_man,
        bldg_residual_y10_man=bldg_y10_man,
        initial_capex_man=init_capex_man,
        rent_decay_rate=rent_decay,
        capex_ratio=capex_ratio,
        exit_spread_pct=exit_spread,
        expected_gross_yield=gross_yield,
        property_assumptions=prop_assumptions,
    )
    breakdown = replace(
        breakdown,
        terminal_value=replace(
            breakdown.terminal_value,
            land_basis=land_basis,
            building_basis=bldg_basis,
        ),
    )
    dcf_price = breakdown.dcf_theoretical_price_man
    if ctx.norm_type == PTYPE_TOCHI and (
        TERM_UNBUILDABLE in ctx.combined_text or ctx.effective_land_price_multiplier < 0.60
    ):
        capped_price = min(dcf_price, max(1, round(land_res_man * 0.85)))
        if capped_price != dcf_price:
            dcf_price = capped_price
            breakdown = DCFBreakdown(
                dcf_theoretical_price_man=dcf_price,
                pv_ncf_total_man=breakdown.pv_ncf_total_man,
                pv_terminal_man=breakdown.pv_terminal_man,
                initial_capex_man=breakdown.initial_capex_man,
                land_floor_fallback_applied=breakdown.land_floor_fallback_applied,
                unbuildable_tochi_cap_applied=True,
                holding_years=breakdown.holding_years,
                expected_gross_yield_pct=breakdown.expected_gross_yield_pct,
                expected_net_yield_pct=breakdown.expected_net_yield_pct,
                discount_rate_pct=breakdown.discount_rate_pct,
                discount_illiquidity_spread_pct=breakdown.discount_illiquidity_spread_pct,
                rent_decay_rate_pct=breakdown.rent_decay_rate_pct,
                initial_vacancy_rate_pct=breakdown.initial_vacancy_rate_pct,
                opex_ratio_pct=breakdown.opex_ratio_pct,
                capex_ratio_pct=breakdown.capex_ratio_pct,
                estimated_annual_rent_yen=breakdown.estimated_annual_rent_yen,
                estimated_annual_rent_man=breakdown.estimated_annual_rent_man,
                annual_land_rent_man=breakdown.annual_land_rent_man,
                terminal_value=breakdown.terminal_value,
                yearly_cash_flows=breakdown.yearly_cash_flows,
                property_assumptions=breakdown.property_assumptions,
            )

    result = DCFValuationResult(
        expected_gross_yield=gross_yield,
        expected_net_yield=net_yield,
        estimated_annual_rent=annual_rent,
        dcf_theoretical_price=dcf_price,
    )
    return result, breakdown


def evaluate_dcf_and_yields(
    property_obj: Any,
    property_type: str,
    interior_score: float = 3.0,
    layout_score: float = 3.0,
) -> DCFValuationResult:
    """
    単一物件オブジェクトまたは辞書に対して、AI不使用で期待表面利回り・期待実質利回り・想定年間賃料・10年DCF理論価格を算出する。
    """
    result, _ = evaluate_dcf_with_breakdown(
        property_obj, property_type, interior_score=interior_score, layout_score=layout_score
    )
    return result
