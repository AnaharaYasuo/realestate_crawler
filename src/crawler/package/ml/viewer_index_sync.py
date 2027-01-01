"""
ViewerPropertyIndex 同期モジュール (Issue #2504 / Phase 4 Step 1 で廃止予定・Step 2 で削除)

共通ヘルパーは package.ml.viewer_field_helpers へ分離済み (Issue #2775)。
"""

from __future__ import annotations

import datetime
from typing import Any

from package.ml.viewer_field_helpers import (  # noqa: F401
    TYPE_INVEST_APARTMENT,
    TYPE_INVEST_KODATE,
    TYPE_KODATE,
    TYPE_MANSION,
    TYPE_TOCHI,
    _build_index_defaults,
    _compute_annual_cf_man,
    _compute_annual_rent_man,
    _compute_days_on_market,
    _compute_p10_discount_pct,
    _compute_price_drop_stats,
    _extract_age_years,
    _extract_pickup_tracks,
    _extract_units,
    _normalize_structure,
    _resolve_slack_notified_at,
    _to_float,
    _to_int,
    _to_str,
    normalize_viewer_property_type,
)
from package.models.evaluation import (
    PropertyEvaluation,
    PropertyPriceHistory,
    StationPotential,
)
from package.models.viewer import ViewerPropertyIndex


def sync_viewer_index_for_evaluation(
    eval_rec: PropertyEvaluation,
    prop: Any,
    *,
    price_history_rows: list[PropertyPriceHistory] | None = None,
    station_passenger_volume: int | None = None,
) -> ViewerPropertyIndex:
    """単一の評価レコード＋物件オブジェクトを ViewerPropertyIndex へ Upsert する。"""
    defaults = _build_index_defaults(
        eval_rec,
        prop,
        price_history_rows=price_history_rows,
        station_passenger_volume=station_passenger_volume,
    )
    obj, _ = ViewerPropertyIndex.objects.update_or_create(
        evaluation=eval_rec,
        defaults=defaults,
    )
    return obj


def _prefetch_station_volumes(props: list[Any]) -> dict[str, int]:
    stations = {
        str(getattr(p, "station1", "") or "").strip().removesuffix("駅")
        for p in props
        if getattr(p, "station1", None)
    }
    stations.discard("")
    if not stations:
        return {}
    candidates = stations | {f"{s}駅" for s in stations}
    vol_map: dict[str, int] = {}
    for row in StationPotential.objects.filter(station_name__in=candidates):
        key = row.station_name.strip().removesuffix("駅")
        vol = int(row.passenger_volume or 0)
        if vol > vol_map.get(key, 0):
            vol_map[key] = vol
    return vol_map


def _prefetch_price_histories(urls: list[str]) -> dict[str, list[PropertyPriceHistory]]:
    if not urls:
        return {}
    by_url: dict[str, list[PropertyPriceHistory]] = {}
    for row in PropertyPriceHistory.objects.filter(property_url__in=urls).order_by(
        "-recorded_at", "-id"
    ):
        by_url.setdefault(row.property_url, []).append(row)
    return by_url


def bulk_sync_viewer_index(
    evaluations: list[PropertyEvaluation],
    prop_map: dict[int, Any],
    *,
    batch_size: int = 100,
) -> int:
    """複数評価レコードを bulk_create(update_conflicts=True) で一括 Upsert し、同期件数を返す。"""
    if not evaluations:
        return 0
    from django.db import connection

    # 同一バッチ内に同一 evaluation.id が重複して含まれても競合しないよう後勝ちで重複排除する
    deduped: dict[int, PropertyEvaluation] = {}
    for ev in evaluations:
        if ev.id in prop_map:
            deduped[ev.id] = ev
    if not deduped:
        return 0

    target_evals = list(deduped.values())
    matched_props = [prop_map[ev.id] for ev in target_evals]
    station_vols = _prefetch_station_volumes(matched_props)
    history_map = _prefetch_price_histories([ev.property_url for ev in target_evals if ev.property_url])

    now = datetime.datetime.now(datetime.UTC)
    objs: list[ViewerPropertyIndex] = []
    update_fields: list[str] | None = None
    for ev in target_evals:
        prop = prop_map[ev.id]
        raw_station = str(getattr(prop, "station1", "") or "").strip().removesuffix("駅")
        defaults = _build_index_defaults(
            ev,
            prop,
            price_history_rows=history_map.get(ev.property_url, []),
            station_passenger_volume=station_vols.get(raw_station),
        )
        if update_fields is None:
            update_fields = [*defaults.keys(), "synced_at"]
        objs.append(ViewerPropertyIndex(evaluation=ev, synced_at=now, **defaults))

    bulk_kwargs: dict[str, Any] = {
        "batch_size": max(1, batch_size),
        "update_conflicts": True,
        "update_fields": update_fields or [],
    }
    if connection.features.supports_update_conflicts_with_target:
        bulk_kwargs["unique_fields"] = ["evaluation"]

    ViewerPropertyIndex.objects.bulk_create(objs, **bulk_kwargs)
    return len(objs)
