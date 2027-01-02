"""
PropertyEvaluation 永続 SSOT カラム維持ヘルパー (Issue #2671 Phase 1)

- 105 個のサイト別物件テーブルおよび価格履歴から、PropertyEvaluation の表示属性・鮮度タイムスタンプを
  viewer_index_sync と 100% 同一ルール (DRY) で設定する。
- 旧 viewer_property_index テーブルには一切書き込まない。
"""

from __future__ import annotations

import datetime
import logging
from collections.abc import Sequence
from typing import Any

from django.utils import timezone
from package.models.evaluation import PropertyEvaluation

logger = logging.getLogger(__name__)

SSOT_DISPLAY_COPY_FIELDS: tuple[str, ...] = (
    "property_name",
    "price_man",
    "prefecture",
    "city",
    "address",
    "station_name",
    "railway_line",
    "walk_min",
    "station_passenger_volume",
    "structure",
    "age_years",
    "units",
    "land_area_m2",
    "building_area_m2",
    "gross_yield_pct",
    "annual_rent_man",
    "current_status",
    "p10_discount_pct",
    "land_sekisan_ratio_pct",
    "days_on_market",
    "price_drop_count",
    "latest_price_drop_man",
    "is_leasehold",
    "is_anomaly",
    "anomaly_reason",
    "has_major_risk",
)

SSOT_TIMESTAMP_FIELDS: tuple[str, ...] = (
    "first_seen_at",
    "latest_price_changed_at",
)

SSOT_MODEL_FIELD_NAMES: tuple[str, ...] = SSOT_TIMESTAMP_FIELDS + SSOT_DISPLAY_COPY_FIELDS


def normalize_utc_datetime(val: Any) -> datetime.datetime | None:
    """datetime / date を UTC aware datetime へ正規化する。不正値は None。"""
    if val is None:
        return None
    if isinstance(val, datetime.datetime):
        if val.tzinfo is None:
            return val.replace(tzinfo=datetime.UTC)
        return val.astimezone(datetime.UTC)
    if isinstance(val, datetime.date):
        return datetime.datetime(val.year, val.month, val.day, tzinfo=datetime.UTC)
    return None


def _resolve_earliest_price_history_dt(price_history_rows: Sequence[Any] | None) -> datetime.datetime | None:
    if not price_history_rows:
        return None
    dts = [normalize_utc_datetime(getattr(row, "recorded_at", None)) for row in price_history_rows]
    valid = [dt for dt in dts if dt is not None]
    return min(valid) if valid else None


def _resolve_latest_price_history_dt(price_history_rows: Sequence[Any] | None) -> datetime.datetime | None:
    if not price_history_rows:
        return None
    dts = [normalize_utc_datetime(getattr(row, "recorded_at", None)) for row in price_history_rows]
    valid = [dt for dt in dts if dt is not None]
    return max(valid) if valid else None


def _resolve_initial_first_seen_at(
    rec: Any,
    prop: Any,
    price_history_rows: Sequence[Any] | None,
    now_utc: datetime.datetime,
) -> datetime.datetime:
    existing_dt = normalize_utc_datetime(getattr(rec, "first_seen_at", None))
    if existing_dt is not None:
        return existing_dt

    candidates = [
        normalize_utc_datetime(getattr(prop, "createDateTime", None)),
        normalize_utc_datetime(getattr(prop, "inputDateTime", None)),
        normalize_utc_datetime(getattr(prop, "inputDate", None)),
        _resolve_earliest_price_history_dt(price_history_rows),
        normalize_utc_datetime(getattr(rec, "analyzed_at", None)),
    ]
    for dt in candidates:
        if dt is not None:
            return dt
    return now_utc


class _NonDeferredEvalProxy:
    """Deferred DB ロードを発生させず、軽量な SimpleNamespace スタブでも安全に読める読み取り専用プロキシ。"""

    def __init__(self, rec: Any) -> None:
        self._rec = rec
        self._deferred: set[str] = (
            rec.get_deferred_fields() if hasattr(rec, "get_deferred_fields") else set()
        )

    def __getattr__(self, name: str) -> Any:
        if name in self._deferred:
            return None
        return getattr(self._rec, name, None)


def build_evaluation_ssot_defaults(
    rec: Any,
    prop: Any,
    *,
    price_history_rows: Sequence[Any] | None = None,
    station_passenger_volume: int | None = None,
    now_utc: datetime.datetime | None = None,
) -> dict[str, Any]:
    """元物件オブジェクトと評価レコードから PropertyEvaluation 用 SSOT 28 列の辞書を構築する（N+1 ゼロ）。"""
    from package.ml.viewer_field_helpers import _build_index_defaults

    now = normalize_utc_datetime(now_utc) or timezone.now().astimezone(datetime.UTC)
    has_explicit_history = price_history_rows is not None
    history_list = list(price_history_rows) if has_explicit_history else []
    safe_rec: Any = _NonDeferredEvalProxy(rec)
    eff_station_vol = (
        station_passenger_volume
        if station_passenger_volume is not None
        else safe_rec.station_passenger_volume
    )
    idx_defaults = _build_index_defaults(
        safe_rec,
        prop,
        price_history_rows=history_list,
        station_passenger_volume=eff_station_vol,
    )

    ssot_values: dict[str, Any] = {}
    for field_name in SSOT_DISPLAY_COPY_FIELDS:
        if field_name in idx_defaults:
            ssot_values[field_name] = idx_defaults[field_name]

    if not has_explicit_history:
        ssot_values["price_drop_count"] = int(safe_rec.price_drop_count or 0)
        ssot_values["latest_price_drop_man"] = safe_rec.latest_price_drop_man

    ssot_values["first_seen_at"] = _resolve_initial_first_seen_at(safe_rec, prop, history_list, now)

    existing_changed = normalize_utc_datetime(safe_rec.latest_price_changed_at)
    latest_hist_dt = _resolve_latest_price_history_dt(history_list)
    if latest_hist_dt is not None and (existing_changed is None or latest_hist_dt > existing_changed):
        ssot_values["latest_price_changed_at"] = latest_hist_dt
    else:
        ssot_values["latest_price_changed_at"] = existing_changed

    return ssot_values


def populate_evaluation_ssot_fields(
    rec: Any,
    prop: Any,
    *,
    price_history_rows: Sequence[Any] | None = None,
    station_passenger_volume: int | None = None,
    now_utc: datetime.datetime | None = None,
) -> Any:
    """PropertyEvaluation インスタンスへ SSOT 28 列をインプレース設定する（first_seen_at は既存保持）。"""
    defaults = build_evaluation_ssot_defaults(
        rec,
        prop,
        price_history_rows=price_history_rows,
        station_passenger_volume=station_passenger_volume,
        now_utc=now_utc,
    )
    for field_name, val in defaults.items():
        setattr(rec, field_name, val)
    return rec


def _to_yen_man(val: float | None) -> int | None:
    if val is None:
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    if num == 0:
        return 0
    return round(num / 10_000.0) if abs(num) >= 10_000 else round(num)


def _index_latest_revisions_by_url(
    revisions: Sequence[tuple[str, float | None, float | None, datetime.datetime | None]],
    now_utc: datetime.datetime,
) -> dict[str, tuple[float | None, float | None, datetime.datetime]]:
    by_url: dict[str, tuple[float | None, float | None, datetime.datetime]] = {}
    for url, new_p, diff_p, rec_dt in revisions:
        if not url:
            continue
        ts = normalize_utc_datetime(rec_dt) or now_utc
        prev = by_url.get(url)
        if prev is None or ts >= prev[2]:
            by_url[url] = (new_p, diff_p, ts)
    return by_url


def _recompute_p10_and_stage1_pass_on_price_change(ev: PropertyEvaluation, new_man: int) -> None:
    from package.ml.viewer_field_helpers import (
        _compute_p10_discount_pct,
        _to_float,
        resolve_effective_p10_price_man,
    )

    eff_p10 = resolve_effective_p10_price_man(ev)
    new_disc = _compute_p10_discount_pct(new_man, eff_p10)
    if new_disc is not None:
        ev.p10_discount_pct = new_disc

    if bool(getattr(ev, "is_anomaly", False)):
        ev.is_first_stage_passed = False
        return

    p10_s1 = _to_float(getattr(ev, "first_stage_p10_price", None))
    pred1 = _to_float(getattr(ev, "first_stage_predicted_price", None))
    benchmark = p10_s1 if (p10_s1 is not None and p10_s1 > 0.0) else pred1
    if benchmark is not None and benchmark > 0.0:
        ev.is_first_stage_passed = benchmark >= new_man


def _apply_price_revision_to_eval(
    ev: PropertyEvaluation,
    new_p: float | None,
    diff_p: float | None,
    ts: datetime.datetime,
) -> None:
    existing_ts = normalize_utc_datetime(ev.latest_price_changed_at)
    if existing_ts is None or ts > existing_ts:
        ev.latest_price_changed_at = ts
    new_man = _to_yen_man(new_p)
    if new_man is not None and new_man > 0:
        ev.price_man = new_man
        _recompute_p10_and_stage1_pass_on_price_change(ev, new_man)
    diff_man = _to_yen_man(diff_p)
    if diff_man is not None and diff_man < 0:
        ev.price_drop_count = int(ev.price_drop_count or 0) + 1
        ev.latest_price_drop_man = diff_man


def touch_evaluations_price_changed(
    revisions: Sequence[tuple[str, float | None, float | None, datetime.datetime | None]],
) -> int:
    """
    価格改定履歴 (property_url, new_price_yen, price_diff_yen, recorded_at) に連動し、
    該当 PropertyEvaluation の latest_price_changed_at・price_man・値下げ統計・P10割安率・一次合否を更新する。
    """
    if not revisions:
        return 0

    now_utc = timezone.now().astimezone(datetime.UTC)
    by_url = _index_latest_revisions_by_url(revisions, now_utc)
    if not by_url:
        return 0

    evals = list(PropertyEvaluation.objects.filter(property_url__in=list(by_url.keys())))
    if not evals:
        return 0

    for ev in evals:
        new_p, diff_p, ts = by_url[ev.property_url]
        _apply_price_revision_to_eval(ev, new_p, diff_p, ts)

    from package.ml.constants import EVAL_DB_WRITE_BATCH_SIZE

    PropertyEvaluation.objects.bulk_update(
        evals,
        fields=[
            "latest_price_changed_at",
            "price_man",
            "price_drop_count",
            "latest_price_drop_man",
            "p10_discount_pct",
            "is_first_stage_passed",
        ],
        batch_size=EVAL_DB_WRITE_BATCH_SIZE,
    )
    return len(evals)
