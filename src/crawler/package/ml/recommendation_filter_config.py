"""
割安物件ピックアップ・フィルタ条件の構造化設定・バリデーション・Cloud SQL 永続化モジュール (Issue #2495).

- Cloud SQL (`recommendation_filter_config`) を SSOT とし、コード修正・再デプロイ不要で条件を変更可能にする。
- DB 未接続・テーブル未作成・レコード未存在時はビルトインデフォルト設定へ安全にフォールバックする。
- 将来の Next.js Viewer UI がフォームを自動生成できるメタデータ (`get_recommendation_filter_schema`) を提供する。
"""

from __future__ import annotations

import copy
import logging
from dataclasses import asdict, dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_CONFIG_KEY = "default"
_SOURCE_DEFAULT = "default"
_SECTION_COMMON = "common"
_SECTION_CATEGORIES = "categories"
_SECTION_TRACKS = "tracks"

_CAT_INVEST_APARTMENT = "invest_apartment"
_CAT_INVEST_KODATE = "invest_kodate"
_CAT_MANSION = "mansion"
_CAT_KODATE = "kodate"
_CAT_TOCHI = "tochi"

TRACK_ASSET_BARGAIN = "asset_bargain"
TRACK_HIGH_CF = "high_cf"
TRACK_SEKISAN_OVER = "sekisan_over"
TRACK_PRICE_DROP = "price_drop"

TRACK_ORDER: tuple[str, ...] = (
    TRACK_ASSET_BARGAIN,
    TRACK_HIGH_CF,
    TRACK_SEKISAN_OVER,
    TRACK_PRICE_DROP,
)

TRACK_LABELS: dict[str, str] = {
    TRACK_ASSET_BARGAIN: "資産割安",
    TRACK_HIGH_CF: "高CF・高利回り",
    TRACK_SEKISAN_OVER: "積算オーバー",
    TRACK_PRICE_DROP: "値下げ・指値チャンス",
}

TRACK_DESCRIPTIONS: dict[str, str] = {
    TRACK_ASSET_BARGAIN: "市場予測価格・P10下限予測に対して割安なキャピタルゲイン重視物件",
    TRACK_HIGH_CF: "実質利回り・DSCR・年間CFまたはDCF収益還元が突出するインカム重視物件",
    TRACK_SEKISAN_OVER: "推定積算比率100%超で担保余力・土地値防衛力が高い融資拡大向け物件",
    TRACK_PRICE_DROP: "複数回/大幅値下げ済みで仮指値により割安・高CF準合格水準に達する交渉チャンス物件",
}

CATEGORY_ORDER: tuple[str, ...] = (
    _CAT_INVEST_APARTMENT,
    _CAT_INVEST_KODATE,
    _CAT_MANSION,
    _CAT_KODATE,
    _CAT_TOCHI,
)

CATEGORY_LABELS: dict[str, str] = {
    _CAT_INVEST_APARTMENT: "一棟アパート",
    _CAT_INVEST_KODATE: "インベストメント戸建（投資用戸建）",
    _CAT_MANSION: "中古マンション",
    _CAT_KODATE: "中古戸建",
    _CAT_TOCHI: "土地",
}

DEFAULT_EXCLUDED_PREFECTURES: tuple[str, ...] = (
    "大阪府",
    "京都府",
    "兵庫県",
    "奈良県",
    "滋賀県",
    "和歌山県",
)

_TYPE_INT = "integer"
_TYPE_FLOAT = "number"
_TYPE_BOOL = "boolean"
_TYPE_STR_LIST = "string_list"
_UNIT_MAN = "万円"
_UNIT_KEN = "件"
_KEY_EXCLUDED_PREFECTURES = "excluded_prefectures"

_COMMON_KEYS: frozenset[str] = frozenset(
    {
        "lookback_days",
        "min_discount_pct",
        "max_realistic_discount_pct",
        "max_realistic_valuation_ratio",
        "max_walk_minutes",
        "min_station_passenger_volume",
        "min_road_width_m",
        "exclude_already_reported",
        "exclude_leasehold",
        "exclude_non_rebuildable",
        "exclude_missing_road_frontage",
        "exclude_narrow_road",
        "exclude_retaining_wall",
        "exclude_urbanization_control_area",
        "exclude_severe_cliff_or_hazard",
        "exclude_rural_area",
        "exclude_bus_access",
        _KEY_EXCLUDED_PREFECTURES,
    }
)

_CATEGORY_KEYS: frozenset[str] = frozenset(
    {
        "enabled",
        "stage1_quota",
        "stage2_quota",
        "ai_report_quota",
        "min_units",
        "max_units",
        "require_units_known",
        "min_price_man",
        "max_price_man",
        "max_price_inclusive",
        "min_area_per_unit_m2",
        "max_area_per_unit_m2",
        "min_gross_yield_pct",
        "max_gross_yield_pct",
        "max_building_age_years",
        "min_area_m2",
        "max_area_m2",
        "min_land_area_m2",
        "max_land_area_m2",
        "max_monthly_fixed_cost_yen",
        "min_maguchi_m",
    }
)

_TRACK_KEYS: frozenset[str] = frozenset(
    {
        "enabled",
        "site_top_percentile",
        "stage1_quota",
        "stage2_quota",
        "min_net_yield_apartment_pct",
        "min_net_yield_kodate_pct",
        "max_realistic_net_yield_pct",
        "min_dscr",
        "min_dcf_discount_pct",
        "min_sekisan_ratio_pct",
        "exclude_flagpole",
        "min_price_drop_count",
        "min_latest_drop_pct",
        "min_latest_drop_man",
        "min_days_on_market",
        "hypothetical_bid_discount_pct",
        "min_hypothetical_discount_pct",
        "min_hypothetical_net_yield_pct",
        "min_hypothetical_dscr",
    }
)


class ConfigVersionConflictError(RuntimeError):
    """楽観ロックの expected_version 不一致時に送出される例外。"""

    def __init__(self, expected: int, actual: int) -> None:
        self.expected = expected
        self.actual = actual
        super().__init__(f"Version conflict: expected {expected}, actual {actual}")


@dataclass(frozen=True)
class CommonFilterSettings:
    lookback_days: int = 30
    min_discount_pct: float = 15.0
    max_realistic_discount_pct: float = 85.0
    max_realistic_valuation_ratio: float = 6.0
    max_walk_minutes: int = 14
    min_station_passenger_volume: int = 10000
    min_road_width_m: float = 3.0
    exclude_already_reported: bool = True
    exclude_leasehold: bool = True
    exclude_non_rebuildable: bool = True
    exclude_missing_road_frontage: bool = True
    exclude_narrow_road: bool = True
    exclude_retaining_wall: bool = True
    exclude_urbanization_control_area: bool = True
    exclude_severe_cliff_or_hazard: bool = True
    exclude_rural_area: bool = True
    exclude_bus_access: bool = True
    excluded_prefectures: tuple[str, ...] = DEFAULT_EXCLUDED_PREFECTURES

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data[_KEY_EXCLUDED_PREFECTURES] = list(self.excluded_prefectures)
        return data


@dataclass(frozen=True)
class CategoryFilterSettings:
    enabled: bool = True
    stage1_quota: int = 10
    stage2_quota: int = 1
    ai_report_quota: int = 10
    min_units: int | None = None
    max_units: int | None = None
    require_units_known: bool = False
    min_price_man: int | None = None
    max_price_man: int | None = None
    max_price_inclusive: bool = False
    min_area_per_unit_m2: float | None = None
    max_area_per_unit_m2: float | None = None
    min_gross_yield_pct: float | None = None
    max_gross_yield_pct: float | None = None
    max_building_age_years: int | None = None
    min_area_m2: float | None = None
    max_area_m2: float | None = None
    min_land_area_m2: float | None = None
    max_land_area_m2: float | None = None
    max_monthly_fixed_cost_yen: int | None = None
    min_maguchi_m: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class TrackFilterSettings:
    enabled: bool = True
    site_top_percentile: float = 5.0
    stage1_quota: int = 20
    stage2_quota: int = 2
    min_net_yield_apartment_pct: float | None = None
    min_net_yield_kodate_pct: float | None = None
    max_realistic_net_yield_pct: float | None = None
    min_dscr: float | None = None
    min_dcf_discount_pct: float | None = None
    min_sekisan_ratio_pct: float | None = None
    exclude_flagpole: bool = True
    min_price_drop_count: int | None = None
    min_latest_drop_pct: float | None = None
    min_latest_drop_man: int | None = None
    min_days_on_market: int | None = None
    hypothetical_bid_discount_pct: float | None = None
    min_hypothetical_discount_pct: float | None = None
    min_hypothetical_net_yield_pct: float | None = None
    min_hypothetical_dscr: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _default_tracks_map() -> dict[str, TrackFilterSettings]:
    return {
        TRACK_ASSET_BARGAIN: TrackFilterSettings(
            enabled=True,
            site_top_percentile=5.0,
            stage1_quota=170,
            stage2_quota=13,
        ),
        TRACK_HIGH_CF: TrackFilterSettings(
            enabled=True,
            site_top_percentile=5.0,
            stage1_quota=20,
            stage2_quota=2,
            min_net_yield_apartment_pct=7.5,
            min_net_yield_kodate_pct=9.0,
            max_realistic_net_yield_pct=35.0,
            min_dscr=1.30,
            min_dcf_discount_pct=15.0,
        ),
        TRACK_SEKISAN_OVER: TrackFilterSettings(
            enabled=True,
            site_top_percentile=5.0,
            stage1_quota=20,
            stage2_quota=2,
            min_sekisan_ratio_pct=100.0,
            exclude_flagpole=True,
        ),
        TRACK_PRICE_DROP: TrackFilterSettings(
            enabled=True,
            site_top_percentile=5.0,
            stage1_quota=20,
            stage2_quota=2,
            min_price_drop_count=2,
            min_latest_drop_pct=5.0,
            min_latest_drop_man=200,
            min_days_on_market=0,
            hypothetical_bid_discount_pct=10.0,
            min_hypothetical_discount_pct=10.0,
            min_hypothetical_net_yield_pct=6.5,
            min_hypothetical_dscr=1.20,
        ),
    }


@dataclass(frozen=True)
class RecommendationFilterSettings:
    common: CommonFilterSettings = field(default_factory=CommonFilterSettings)
    categories: dict[str, CategoryFilterSettings] = field(default_factory=dict)
    tracks: dict[str, TrackFilterSettings] = field(default_factory=_default_tracks_map)

    def to_dict(self) -> dict[str, Any]:
        return {
            _SECTION_COMMON: self.common.to_dict(),
            _SECTION_CATEGORIES: {cat: self.categories[cat].to_dict() for cat in CATEGORY_ORDER if cat in self.categories},
            _SECTION_TRACKS: {tid: self.tracks[tid].to_dict() for tid in TRACK_ORDER if tid in self.tracks},
        }

    def stage1_quotas(self) -> dict[str, int]:
        return {
            cat: (self.categories[cat].stage1_quota if self.categories[cat].enabled else 0)
            for cat in CATEGORY_ORDER
            if cat in self.categories
        }

    def stage2_quotas(self) -> dict[str, int]:
        return {
            cat: (self.categories[cat].stage2_quota if self.categories[cat].enabled else 0)
            for cat in CATEGORY_ORDER
            if cat in self.categories
        }

    def ai_report_quotas(self) -> dict[str, int]:
        return {
            cat: (self.categories[cat].ai_report_quota if self.categories[cat].enabled else 0)
            for cat in CATEGORY_ORDER
            if cat in self.categories
        }

    def get_category(self, category_key: str) -> CategoryFilterSettings | None:
        return self.categories.get(category_key)

    def get_track(self, track_key: str) -> TrackFilterSettings | None:
        return self.tracks.get(track_key)

    def has_non_bargain_tracks_enabled(self) -> bool:
        return any(
            bool(self.tracks.get(tid) and self.tracks[tid].enabled)
            for tid in (TRACK_HIGH_CF, TRACK_SEKISAN_OVER, TRACK_PRICE_DROP)
        )


def get_default_recommendation_filter_config() -> RecommendationFilterSettings:
    """ビルトインのデフォルト割安・マルチトラック物件フィルタ設定を返す（現行全仕様と一致）。"""
    return RecommendationFilterSettings(
        common=CommonFilterSettings(),
        categories={
            _CAT_INVEST_APARTMENT: CategoryFilterSettings(
                enabled=True,
                stage1_quota=70,
                stage2_quota=5,
                ai_report_quota=35,
                min_units=8,
                require_units_known=True,
                min_price_man=None,
                max_price_man=8000,
                max_price_inclusive=False,
            ),
            _CAT_INVEST_KODATE: CategoryFilterSettings(
                enabled=True,
                stage1_quota=70,
                stage2_quota=5,
                ai_report_quota=10,
            ),
            _CAT_MANSION: CategoryFilterSettings(enabled=True, stage1_quota=10, stage2_quota=1, ai_report_quota=15),
            _CAT_KODATE: CategoryFilterSettings(enabled=True, stage1_quota=10, stage2_quota=1, ai_report_quota=10),
            _CAT_TOCHI: CategoryFilterSettings(enabled=True, stage1_quota=10, stage2_quota=1, ai_report_quota=10),
        },
        tracks=_default_tracks_map(),
    )


def _field_meta(
    key: str,
    label: str,
    field_type: str,
    *,
    unit: str | None = None,
    min_val: float | None = None,
    max_val: float | None = None,
    nullable: bool = False,
) -> dict[str, Any]:
    meta: dict[str, Any] = {"key": key, "label": label, "type": field_type}
    if unit is not None:
        meta["unit"] = unit
    if min_val is not None:
        meta["min"] = min_val
    if max_val is not None:
        meta["max"] = max_val
    if nullable:
        meta["nullable"] = True
    return meta


def get_recommendation_filter_schema() -> dict[str, Any]:
    """将来の管理画面（Next.js Viewer UI）向けフォーム自動生成スキーマメタデータを返す。"""
    return {
        _SECTION_COMMON: [
            _field_meta("lookback_days", "対象解析期間", _TYPE_INT, unit="日", min_val=1, max_val=365),
            _field_meta("min_discount_pct", "割安率下限", _TYPE_FLOAT, unit="%", min_val=0.0, max_val=95.0),
            _field_meta("max_realistic_discount_pct", "割安率上限（外れ値安全弁）", _TYPE_FLOAT, unit="%", min_val=5.0, max_val=99.9),
            _field_meta("max_realistic_valuation_ratio", "積算・DCF倍率上限", _TYPE_FLOAT, unit="倍", min_val=1.0, max_val=50.0),
            _field_meta("max_walk_minutes", "最寄り駅徒歩上限", _TYPE_INT, unit="分", min_val=1, max_val=60),
            _field_meta("min_station_passenger_volume", "最寄り駅1日乗降客数下限", _TYPE_INT, unit="人/日", min_val=0, max_val=500000),
            _field_meta("min_road_width_m", "前面道路幅員下限（マンション除く）", _TYPE_FLOAT, unit="m", min_val=0.0, max_val=20.0),
            _field_meta("exclude_already_reported", "AIレポート作成済みを除外", _TYPE_BOOL),
            _field_meta("exclude_leasehold", "借地権物件を除外", _TYPE_BOOL),
            _field_meta("exclude_non_rebuildable", "再建築不可・非道路物件を除外", _TYPE_BOOL),
            _field_meta("exclude_missing_road_frontage", "接道未記載物件を除外（マンション除く）", _TYPE_BOOL),
            _field_meta("exclude_narrow_road", "狭小道路物件を除外（マンション除く）", _TYPE_BOOL),
            _field_meta("exclude_retaining_wall", "擁壁・がけ条例物件を除外", _TYPE_BOOL),
            _field_meta("exclude_urbanization_control_area", "市街化調整区域を除外", _TYPE_BOOL),
            _field_meta("exclude_severe_cliff_or_hazard", "土砂災害レッドゾーン・急傾斜崖地・車進入不可を除外", _TYPE_BOOL),
            _field_meta("exclude_rural_area", "郡部・村などの過疎エリアを除外", _TYPE_BOOL),
            _field_meta("exclude_bus_access", "全経路バス利用物件を除外", _TYPE_BOOL),
            _field_meta(_KEY_EXCLUDED_PREFECTURES, "除外都道府県リスト", _TYPE_STR_LIST),
        ],
        _SECTION_CATEGORIES: {cat: {"label": CATEGORY_LABELS[cat]} for cat in CATEGORY_ORDER},
        "category_fields": [
            _field_meta("enabled", "ピックアップ有効", _TYPE_BOOL),
            _field_meta("stage1_quota", "Stage 1 一次選抜上限", _TYPE_INT, unit=_UNIT_KEN, min_val=0, max_val=500),
            _field_meta("stage2_quota", "Stage 2 日次配信上限", _TYPE_INT, unit=_UNIT_KEN, min_val=0, max_val=100),
            _field_meta("ai_report_quota", "AI定性鑑定 日次上限（Slack通知外含む）", _TYPE_INT, unit=_UNIT_KEN, min_val=0, max_val=500),
            _field_meta("min_units", "最小総戸数（室数）", _TYPE_INT, unit="室", min_val=1, max_val=500, nullable=True),
            _field_meta("max_units", "最大総戸数（室数）", _TYPE_INT, unit="室", min_val=1, max_val=500, nullable=True),
            _field_meta("require_units_known", "総戸数未記載を除外", _TYPE_BOOL),
            _field_meta("min_price_man", "売出価格下限", _TYPE_INT, unit=_UNIT_MAN, min_val=1, max_val=500000, nullable=True),
            _field_meta("max_price_man", "売出価格上限", _TYPE_INT, unit=_UNIT_MAN, min_val=1, max_val=500000, nullable=True),
            _field_meta("max_price_inclusive", "価格上限を「以下」として扱う（OFF=未満）", _TYPE_BOOL),
            _field_meta("min_area_per_unit_m2", "1戸あたり面積下限", _TYPE_FLOAT, unit="㎡/戸", min_val=1.0, max_val=500.0, nullable=True),
            _field_meta("max_area_per_unit_m2", "1戸あたり面積上限", _TYPE_FLOAT, unit="㎡/戸", min_val=1.0, max_val=500.0, nullable=True),
            _field_meta("min_gross_yield_pct", "表面利回り下限", _TYPE_FLOAT, unit="%", min_val=0.1, max_val=100.0, nullable=True),
            _field_meta("max_gross_yield_pct", "表面利回り上限", _TYPE_FLOAT, unit="%", min_val=0.1, max_val=100.0, nullable=True),
            _field_meta("max_building_age_years", "築年数上限", _TYPE_INT, unit="年", min_val=1, max_val=120, nullable=True),
            _field_meta("min_area_m2", "専有/建物面積下限", _TYPE_FLOAT, unit="㎡", min_val=1.0, max_val=50000.0, nullable=True),
            _field_meta("max_area_m2", "専有/建物面積上限", _TYPE_FLOAT, unit="㎡", min_val=1.0, max_val=50000.0, nullable=True),
            _field_meta("min_land_area_m2", "土地面積下限", _TYPE_FLOAT, unit="㎡", min_val=1.0, max_val=50000.0, nullable=True),
            _field_meta("max_land_area_m2", "土地面積上限", _TYPE_FLOAT, unit="㎡", min_val=1.0, max_val=50000.0, nullable=True),
            _field_meta("max_monthly_fixed_cost_yen", "管理費＋修繕積立金上限", _TYPE_INT, unit="円/月", min_val=1000, max_val=500000, nullable=True),
            _field_meta("min_maguchi_m", "間口下限", _TYPE_FLOAT, unit="m", min_val=0.5, max_val=100.0, nullable=True),
        ],
        _SECTION_TRACKS: {
            tid: {"label": TRACK_LABELS[tid], "description": TRACK_DESCRIPTIONS[tid]}
            for tid in TRACK_ORDER
        },
        "track_fields": [
            _field_meta("enabled", "トラック有効", _TYPE_BOOL),
            _field_meta("site_top_percentile", "サイト掲載 上位%（件数上限なし）", _TYPE_FLOAT, unit="%", min_val=0.5, max_val=50.0),
            _field_meta("stage1_quota", "Slack 一次選抜上限 (Stage 1)", _TYPE_INT, unit=_UNIT_KEN, min_val=0, max_val=500),
            _field_meta("stage2_quota", "Slack 日次配信上限 (Stage 2)", _TYPE_INT, unit=_UNIT_KEN, min_val=0, max_val=100),
            _field_meta("min_net_yield_apartment_pct", "一棟アパート実質利回り下限", _TYPE_FLOAT, unit="%", min_val=1.0, max_val=40.0, nullable=True),
            _field_meta("min_net_yield_kodate_pct", "投資戸建実質利回り下限", _TYPE_FLOAT, unit="%", min_val=1.0, max_val=40.0, nullable=True),
            _field_meta("max_realistic_net_yield_pct", "実質利回り上限（異常値安全弁）", _TYPE_FLOAT, unit="%", min_val=5.0, max_val=100.0, nullable=True),
            _field_meta("min_dscr", "DSCR下限", _TYPE_FLOAT, unit="倍", min_val=0.5, max_val=10.0, nullable=True),
            _field_meta("min_dcf_discount_pct", "DCF理論価格比割安率下限", _TYPE_FLOAT, unit="%", min_val=1.0, max_val=80.0, nullable=True),
            _field_meta("min_sekisan_ratio_pct", "推定積算比率下限", _TYPE_FLOAT, unit="%", min_val=50.0, max_val=300.0, nullable=True),
            _field_meta("exclude_flagpole", "旗竿地を除外", _TYPE_BOOL),
            _field_meta("min_price_drop_count", "最小値下げ回数", _TYPE_INT, unit="回", min_val=1, max_val=20, nullable=True),
            _field_meta("min_latest_drop_pct", "直近値下げ率下限", _TYPE_FLOAT, unit="%", min_val=0.5, max_val=50.0, nullable=True),
            _field_meta("min_latest_drop_man", "直近値下げ額下限", _TYPE_INT, unit=_UNIT_MAN, min_val=10, max_val=50000, nullable=True),
            _field_meta("min_days_on_market", "最小掲載日数", _TYPE_INT, unit="日", min_val=0, max_val=1095, nullable=True),
            _field_meta("hypothetical_bid_discount_pct", "仮指値ディスカウント率", _TYPE_FLOAT, unit="%", min_val=1.0, max_val=40.0, nullable=True),
            _field_meta("min_hypothetical_discount_pct", "仮指値後の相場割安率下限", _TYPE_FLOAT, unit="%", min_val=1.0, max_val=80.0, nullable=True),
            _field_meta("min_hypothetical_net_yield_pct", "仮指値後の実質利回り下限", _TYPE_FLOAT, unit="%", min_val=1.0, max_val=40.0, nullable=True),
            _field_meta("min_hypothetical_dscr", "仮指値後のDSCR下限", _TYPE_FLOAT, unit="倍", min_val=0.5, max_val=10.0, nullable=True),
        ],
    }


class FilterConfigValidationError(ValueError):
    """フィルタ設定の型・範囲・整合性バリデーション違反時に送出される例外。"""


def _check_bool(val: Any, path: str) -> bool:
    if not isinstance(val, bool):
        raise FilterConfigValidationError(f"{path} must be a boolean")
    return val


def _check_int(val: Any, path: str, *, min_val: int, max_val: int, nullable: bool = False) -> int | None:
    if val is None and nullable:
        return None
    if isinstance(val, bool) or not isinstance(val, int):
        raise FilterConfigValidationError(f"{path} must be an integer")
    if val < min_val or val > max_val:
        raise FilterConfigValidationError(f"{path} must be between {min_val} and {max_val}")
    return val


def _check_float(val: Any, path: str, *, min_val: float, max_val: float, nullable: bool = False) -> float | None:
    if val is None and nullable:
        return None
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise FilterConfigValidationError(f"{path} must be a number")
    num = float(val)
    if num < min_val or num > max_val:
        raise FilterConfigValidationError(f"{path} must be between {min_val} and {max_val}")
    return num


def _check_range_order(min_v: float | int | None, max_v: float | int | None, min_path: str, max_path: str, *, strict: bool = True) -> None:
    if min_v is None or max_v is None:
        return
    bad = (min_v >= max_v) if strict else (min_v > max_v)
    if bad:
        op = "strictly less than" if strict else "less than or equal to"
        raise FilterConfigValidationError(f"{min_path} must be {op} {max_path}")


def _check_str_list(val: Any, path: str) -> tuple[str, ...]:
    if not isinstance(val, list):
        raise FilterConfigValidationError(f"{path} must be a list of strings")
    cleaned: list[str] = []
    for item in val:
        if not isinstance(item, str) or not item.strip():
            raise FilterConfigValidationError(f"{path} items must be non-empty strings")
        text = item.strip()
        if text not in cleaned:
            cleaned.append(text)
    return tuple(cleaned)


def _validate_common_section(raw_common: Any, base: CommonFilterSettings) -> CommonFilterSettings:
    if raw_common is None:
        return base
    if not isinstance(raw_common, dict):
        raise FilterConfigValidationError("common must be an object")
    unknown = set(raw_common.keys()) - _COMMON_KEYS
    if unknown:
        raise FilterConfigValidationError(f"Unknown keys in common: {sorted(unknown)}")

    merged = base.to_dict()
    merged.update(raw_common)

    min_disc = float(_check_float(merged["min_discount_pct"], "common.min_discount_pct", min_val=0.0, max_val=95.0))
    max_disc = float(_check_float(merged["max_realistic_discount_pct"], "common.max_realistic_discount_pct", min_val=5.0, max_val=99.9))
    if min_disc >= max_disc:
        raise FilterConfigValidationError(
            "common.min_discount_pct must be strictly less than common.max_realistic_discount_pct"
        )

    return CommonFilterSettings(
        lookback_days=int(_check_int(merged["lookback_days"], "common.lookback_days", min_val=1, max_val=365)),
        min_discount_pct=min_disc,
        max_realistic_discount_pct=max_disc,
        max_realistic_valuation_ratio=float(
            _check_float(merged["max_realistic_valuation_ratio"], "common.max_realistic_valuation_ratio", min_val=1.0, max_val=50.0)
        ),
        max_walk_minutes=int(_check_int(merged["max_walk_minutes"], "common.max_walk_minutes", min_val=1, max_val=60)),
        min_station_passenger_volume=int(
            _check_int(merged["min_station_passenger_volume"], "common.min_station_passenger_volume", min_val=0, max_val=500000)
        ),
        min_road_width_m=float(_check_float(merged["min_road_width_m"], "common.min_road_width_m", min_val=0.0, max_val=20.0)),
        exclude_already_reported=_check_bool(merged["exclude_already_reported"], "common.exclude_already_reported"),
        exclude_leasehold=_check_bool(merged["exclude_leasehold"], "common.exclude_leasehold"),
        exclude_non_rebuildable=_check_bool(merged["exclude_non_rebuildable"], "common.exclude_non_rebuildable"),
        exclude_missing_road_frontage=_check_bool(merged["exclude_missing_road_frontage"], "common.exclude_missing_road_frontage"),
        exclude_narrow_road=_check_bool(merged["exclude_narrow_road"], "common.exclude_narrow_road"),
        exclude_retaining_wall=_check_bool(merged["exclude_retaining_wall"], "common.exclude_retaining_wall"),
        exclude_urbanization_control_area=_check_bool(
            merged["exclude_urbanization_control_area"], "common.exclude_urbanization_control_area"
        ),
        exclude_severe_cliff_or_hazard=_check_bool(merged["exclude_severe_cliff_or_hazard"], "common.exclude_severe_cliff_or_hazard"),
        exclude_rural_area=_check_bool(merged["exclude_rural_area"], "common.exclude_rural_area"),
        exclude_bus_access=_check_bool(merged["exclude_bus_access"], "common.exclude_bus_access"),
        excluded_prefectures=_check_str_list(merged[_KEY_EXCLUDED_PREFECTURES], "common.excluded_prefectures"),
    )


def _validate_single_category(cat_key: str, raw_cat: Any, base: CategoryFilterSettings) -> CategoryFilterSettings:
    if not isinstance(raw_cat, dict):
        raise FilterConfigValidationError(f"categories.{cat_key} must be an object")
    unknown = set(raw_cat.keys()) - _CATEGORY_KEYS
    if unknown:
        raise FilterConfigValidationError(f"Unknown keys in categories.{cat_key}: {sorted(unknown)}")

    merged = base.to_dict()
    merged.update(raw_cat)

    prefix = f"categories.{cat_key}"
    min_price = _check_int(merged["min_price_man"], f"{prefix}.min_price_man", min_val=1, max_val=500000, nullable=True)
    max_price = _check_int(merged["max_price_man"], f"{prefix}.max_price_man", min_val=1, max_val=500000, nullable=True)
    _check_range_order(min_price, max_price, f"{prefix}.min_price_man", f"{prefix}.max_price_man", strict=True)

    min_units = _check_int(merged["min_units"], f"{prefix}.min_units", min_val=1, max_val=500, nullable=True)
    max_units = _check_int(merged["max_units"], f"{prefix}.max_units", min_val=1, max_val=500, nullable=True)
    _check_range_order(min_units, max_units, f"{prefix}.min_units", f"{prefix}.max_units", strict=False)

    min_apu = _check_float(merged["min_area_per_unit_m2"], f"{prefix}.min_area_per_unit_m2", min_val=1.0, max_val=500.0, nullable=True)
    max_apu = _check_float(merged["max_area_per_unit_m2"], f"{prefix}.max_area_per_unit_m2", min_val=1.0, max_val=500.0, nullable=True)
    _check_range_order(min_apu, max_apu, f"{prefix}.min_area_per_unit_m2", f"{prefix}.max_area_per_unit_m2", strict=True)

    min_gy = _check_float(merged["min_gross_yield_pct"], f"{prefix}.min_gross_yield_pct", min_val=0.1, max_val=100.0, nullable=True)
    max_gy = _check_float(merged["max_gross_yield_pct"], f"{prefix}.max_gross_yield_pct", min_val=0.1, max_val=100.0, nullable=True)
    _check_range_order(min_gy, max_gy, f"{prefix}.min_gross_yield_pct", f"{prefix}.max_gross_yield_pct", strict=True)

    min_area = _check_float(merged["min_area_m2"], f"{prefix}.min_area_m2", min_val=1.0, max_val=50000.0, nullable=True)
    max_area = _check_float(merged["max_area_m2"], f"{prefix}.max_area_m2", min_val=1.0, max_val=50000.0, nullable=True)
    _check_range_order(min_area, max_area, f"{prefix}.min_area_m2", f"{prefix}.max_area_m2", strict=True)

    min_land = _check_float(merged["min_land_area_m2"], f"{prefix}.min_land_area_m2", min_val=1.0, max_val=50000.0, nullable=True)
    max_land = _check_float(merged["max_land_area_m2"], f"{prefix}.max_land_area_m2", min_val=1.0, max_val=50000.0, nullable=True)
    _check_range_order(min_land, max_land, f"{prefix}.min_land_area_m2", f"{prefix}.max_land_area_m2", strict=True)

    return CategoryFilterSettings(
        enabled=_check_bool(merged["enabled"], f"{prefix}.enabled"),
        stage1_quota=int(_check_int(merged["stage1_quota"], f"{prefix}.stage1_quota", min_val=0, max_val=500)),
        stage2_quota=int(_check_int(merged["stage2_quota"], f"{prefix}.stage2_quota", min_val=0, max_val=100)),
        ai_report_quota=int(_check_int(merged["ai_report_quota"], f"{prefix}.ai_report_quota", min_val=0, max_val=500)),
        min_units=min_units,
        max_units=max_units,
        require_units_known=_check_bool(merged["require_units_known"], f"{prefix}.require_units_known"),
        min_price_man=min_price,
        max_price_man=max_price,
        max_price_inclusive=_check_bool(merged["max_price_inclusive"], f"{prefix}.max_price_inclusive"),
        min_area_per_unit_m2=min_apu,
        max_area_per_unit_m2=max_apu,
        min_gross_yield_pct=min_gy,
        max_gross_yield_pct=max_gy,
        max_building_age_years=_check_int(merged["max_building_age_years"], f"{prefix}.max_building_age_years", min_val=1, max_val=120, nullable=True),
        min_area_m2=min_area,
        max_area_m2=max_area,
        min_land_area_m2=min_land,
        max_land_area_m2=max_land,
        max_monthly_fixed_cost_yen=_check_int(merged["max_monthly_fixed_cost_yen"], f"{prefix}.max_monthly_fixed_cost_yen", min_val=1000, max_val=500000, nullable=True),
        min_maguchi_m=_check_float(merged["min_maguchi_m"], f"{prefix}.min_maguchi_m", min_val=0.5, max_val=100.0, nullable=True),
    )


def _validate_single_track(track_key: str, raw_track: Any, base: TrackFilterSettings) -> TrackFilterSettings:
    if not isinstance(raw_track, dict):
        raise FilterConfigValidationError(f"tracks.{track_key} must be an object")
    unknown = set(raw_track.keys()) - _TRACK_KEYS
    if unknown:
        raise FilterConfigValidationError(f"Unknown keys in tracks.{track_key}: {sorted(unknown)}")

    merged = base.to_dict()
    merged.update(raw_track)

    prefix = f"tracks.{track_key}"
    min_apt = _check_float(merged["min_net_yield_apartment_pct"], f"{prefix}.min_net_yield_apartment_pct", min_val=1.0, max_val=40.0, nullable=True)
    min_kod = _check_float(merged["min_net_yield_kodate_pct"], f"{prefix}.min_net_yield_kodate_pct", min_val=1.0, max_val=40.0, nullable=True)
    max_ny = _check_float(merged["max_realistic_net_yield_pct"], f"{prefix}.max_realistic_net_yield_pct", min_val=5.0, max_val=100.0, nullable=True)
    _check_range_order(min_apt, max_ny, f"{prefix}.min_net_yield_apartment_pct", f"{prefix}.max_realistic_net_yield_pct", strict=True)
    _check_range_order(min_kod, max_ny, f"{prefix}.min_net_yield_kodate_pct", f"{prefix}.max_realistic_net_yield_pct", strict=True)

    return TrackFilterSettings(
        enabled=_check_bool(merged["enabled"], f"{prefix}.enabled"),
        site_top_percentile=float(
            _check_float(
                merged.get("site_top_percentile", 5.0),
                f"{prefix}.site_top_percentile",
                min_val=0.5,
                max_val=50.0,
            )
        ),
        stage1_quota=int(_check_int(merged["stage1_quota"], f"{prefix}.stage1_quota", min_val=0, max_val=500)),
        stage2_quota=int(_check_int(merged["stage2_quota"], f"{prefix}.stage2_quota", min_val=0, max_val=100)),
        ai_report_quota=int(_check_int(merged["ai_report_quota"], f"{prefix}.ai_report_quota", min_val=0, max_val=500)),
        min_net_yield_apartment_pct=min_apt,
        min_net_yield_kodate_pct=min_kod,
        max_realistic_net_yield_pct=max_ny,
        min_dscr=_check_float(merged["min_dscr"], f"{prefix}.min_dscr", min_val=0.5, max_val=10.0, nullable=True),
        min_dcf_discount_pct=_check_float(merged["min_dcf_discount_pct"], f"{prefix}.min_dcf_discount_pct", min_val=1.0, max_val=80.0, nullable=True),
        min_sekisan_ratio_pct=_check_float(merged["min_sekisan_ratio_pct"], f"{prefix}.min_sekisan_ratio_pct", min_val=50.0, max_val=300.0, nullable=True),
        exclude_flagpole=_check_bool(merged["exclude_flagpole"], f"{prefix}.exclude_flagpole"),
        min_price_drop_count=_check_int(merged["min_price_drop_count"], f"{prefix}.min_price_drop_count", min_val=1, max_val=20, nullable=True),
        min_latest_drop_pct=_check_float(merged["min_latest_drop_pct"], f"{prefix}.min_latest_drop_pct", min_val=0.5, max_val=50.0, nullable=True),
        min_latest_drop_man=_check_int(merged["min_latest_drop_man"], f"{prefix}.min_latest_drop_man", min_val=10, max_val=50000, nullable=True),
        min_days_on_market=_check_int(merged["min_days_on_market"], f"{prefix}.min_days_on_market", min_val=0, max_val=1095, nullable=True),
        hypothetical_bid_discount_pct=_check_float(merged["hypothetical_bid_discount_pct"], f"{prefix}.hypothetical_bid_discount_pct", min_val=1.0, max_val=40.0, nullable=True),
        min_hypothetical_discount_pct=_check_float(merged["min_hypothetical_discount_pct"], f"{prefix}.min_hypothetical_discount_pct", min_val=1.0, max_val=80.0, nullable=True),
        min_hypothetical_net_yield_pct=_check_float(merged["min_hypothetical_net_yield_pct"], f"{prefix}.min_hypothetical_net_yield_pct", min_val=1.0, max_val=40.0, nullable=True),
        min_hypothetical_dscr=_check_float(merged["min_hypothetical_dscr"], f"{prefix}.min_hypothetical_dscr", min_val=0.5, max_val=10.0, nullable=True),
    )


def _validate_categories_section(
    raw_categories: Any,
    base_categories: dict[str, CategoryFilterSettings],
) -> dict[str, CategoryFilterSettings]:
    if raw_categories is not None and not isinstance(raw_categories, dict):
        raise FilterConfigValidationError("categories must be an object")

    categories: dict[str, CategoryFilterSettings] = copy.deepcopy(base_categories)
    if not raw_categories:
        return categories

    unknown_cats = set(raw_categories.keys()) - set(CATEGORY_ORDER)
    if unknown_cats:
        raise FilterConfigValidationError(f"Unknown category keys: {sorted(unknown_cats)}")
    for cat_key, raw_cat in raw_categories.items():
        categories[cat_key] = _validate_single_category(cat_key, raw_cat, base_categories[cat_key])
    return categories


def _validate_tracks_section(
    raw_tracks: Any,
    base_tracks: dict[str, TrackFilterSettings],
) -> dict[str, TrackFilterSettings]:
    if raw_tracks is not None and not isinstance(raw_tracks, dict):
        raise FilterConfigValidationError("tracks must be an object")

    default_tracks = _default_tracks_map()
    tracks: dict[str, TrackFilterSettings] = {
        tid: copy.deepcopy(base_tracks.get(tid, default_tracks[tid])) for tid in TRACK_ORDER
    }
    if not raw_tracks:
        return tracks

    unknown_tracks = set(raw_tracks.keys()) - set(TRACK_ORDER)
    if unknown_tracks:
        raise FilterConfigValidationError(f"Unknown track keys: {sorted(unknown_tracks)}")
    for track_key, raw_track in raw_tracks.items():
        tracks[track_key] = _validate_single_track(track_key, raw_track, tracks[track_key])
    return tracks


def validate_and_build_filter_config(
    payload: dict[str, Any] | None,
    *,
    base_config: RecommendationFilterSettings | None = None,
) -> RecommendationFilterSettings:
    """入力辞書を厳格バリデーションし、基準設定へマージした RecommendationFilterSettings を返す。"""
    base = base_config or get_default_recommendation_filter_config()
    if payload is None:
        return base
    if not isinstance(payload, dict):
        raise FilterConfigValidationError("config payload must be an object")

    unknown_top = set(payload.keys()) - {_SECTION_COMMON, _SECTION_CATEGORIES, _SECTION_TRACKS}
    if unknown_top:
        raise FilterConfigValidationError(f"Unknown top-level config sections: {sorted(unknown_top)}")

    common = _validate_common_section(payload.get(_SECTION_COMMON), base.common)
    categories = _validate_categories_section(payload.get(_SECTION_CATEGORIES), base.categories)
    tracks = _validate_tracks_section(payload.get(_SECTION_TRACKS), base.tracks)

    return RecommendationFilterSettings(common=common, categories=categories, tracks=tracks)


def _format_meta(
    *,
    source: str,
    config_key: str,
    version: int,
    updated_at: Any = None,
    updated_by: str = "",
    note: str = "",
) -> dict[str, Any]:
    updated_at_iso = updated_at.isoformat() if hasattr(updated_at, "isoformat") else None
    return {
        "source": source,
        "config_key": config_key,
        "version": int(version),
        "updated_at": updated_at_iso,
        "updated_by": updated_by or "",
        "note": note or "",
    }


def load_recommendation_filter_config_with_meta(
    config_key: str = DEFAULT_CONFIG_KEY,
    *,
    use_db: bool = True,
) -> tuple[RecommendationFilterSettings, dict[str, Any]]:
    """Cloud SQL からフィルタ設定とメタ情報を読み込む。未登録・障害時はデフォルトへフォールバック。"""
    default_cfg = get_default_recommendation_filter_config()
    if not use_db:
        return default_cfg, _format_meta(source=_SOURCE_DEFAULT, config_key=config_key, version=0)

    try:
        from package.models.recommendation_filter_config import (
            RecommendationFilterConfig,
        )

        record = RecommendationFilterConfig.objects.filter(config_key=config_key).first()
        if record is None:
            return default_cfg, _format_meta(source=_SOURCE_DEFAULT, config_key=config_key, version=0)

        raw_json = record.config_json if isinstance(record.config_json, dict) else {}
        validated = validate_and_build_filter_config(raw_json, base_config=default_cfg)
        meta = _format_meta(
            source="db",
            config_key=record.config_key,
            version=record.version,
            updated_at=record.updated_at,
            updated_by=record.updated_by,
            note=record.note,
        )
        return validated, meta
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Failed to load recommendation filter config from DB (key=%s); falling back to defaults: %s",
            config_key,
            exc,
        )
        return default_cfg, _format_meta(source=_SOURCE_DEFAULT, config_key=config_key, version=0)


def load_recommendation_filter_config(
    config_key: str = DEFAULT_CONFIG_KEY,
    *,
    use_db: bool = True,
) -> RecommendationFilterSettings:
    """有効な割安物件フィルタ設定を返す（DB 優先、失敗時デフォルト）。"""
    cfg, _ = load_recommendation_filter_config_with_meta(config_key=config_key, use_db=use_db)
    return cfg


def save_recommendation_filter_config(
    payload: dict[str, Any],
    *,
    config_key: str = DEFAULT_CONFIG_KEY,
    partial: bool = False,
    expected_version: int | None = None,
    updated_by: str = "",
    note: str = "",
) -> tuple[RecommendationFilterSettings, dict[str, Any]]:
    """フィルタ設定をバリデーションして Cloud SQL へ永続化し、新しいバージョンを返す。"""
    from django.db import transaction
    from package.models.recommendation_filter_config import RecommendationFilterConfig

    default_cfg = get_default_recommendation_filter_config()

    with transaction.atomic():
        existing = RecommendationFilterConfig.objects.filter(config_key=config_key).first()
        current_version = existing.version if existing is not None else 0
        if expected_version is not None and expected_version != current_version:
            raise ConfigVersionConflictError(expected=expected_version, actual=current_version)

        if partial and existing is not None and isinstance(existing.config_json, dict):
            base_cfg = validate_and_build_filter_config(existing.config_json, base_config=default_cfg)
        else:
            base_cfg = default_cfg

        validated = validate_and_build_filter_config(payload, base_config=base_cfg)
        new_version = current_version + 1

        if existing is None:
            record = RecommendationFilterConfig.objects.create(
                config_key=config_key,
                config_json=validated.to_dict(),
                version=new_version,
                updated_by=updated_by[:255],
                note=note,
            )
        else:
            existing.config_json = validated.to_dict()
            existing.version = new_version
            existing.updated_by = updated_by[:255]
            existing.note = note
            existing.save(update_fields=["config_json", "version", "updated_by", "note", "updated_at"])
            record = existing

    meta = _format_meta(
        source="db",
        config_key=record.config_key,
        version=record.version,
        updated_at=record.updated_at,
        updated_by=record.updated_by,
        note=record.note,
    )
    return validated, meta


def reset_recommendation_filter_config(
    *,
    config_key: str = DEFAULT_CONFIG_KEY,
    expected_version: int | None = None,
    updated_by: str = "",
    note: str = "Reset to defaults",
) -> tuple[RecommendationFilterSettings, dict[str, Any]]:
    """設定をビルトインデフォルト値へリセットして永続化する。"""
    return save_recommendation_filter_config(
        get_default_recommendation_filter_config().to_dict(),
        config_key=config_key,
        partial=False,
        expected_version=expected_version,
        updated_by=updated_by,
        note=note,
    )
