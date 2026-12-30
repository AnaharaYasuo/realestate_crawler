"""
1 ヶ月限定フロント専用ホットテーブル viewer_active_property 同期モジュール (Issue #2685 Phase 2)

- 抽出・保持条件:
    is_published = 1 AND duplicate_of_id IS NULL AND
    (first_seen_at >= NOW() - 30d OR latest_price_changed_at >= NOW() - 30d)
- 永続 SSOT である PropertyEvaluation から表示属性・評価値・リスク・AI レポート 10 列をコピーする。
- dcf_price_man と dcf_breakdown_json は evaluate_dcf_with_breakdown() の同一実行結果からペア保存し、
  表示数値と計算内訳の乖離をゼロ保証する（未算出または価格/DCF変動行のみ差分計算）。
- 1 ヶ月超過・掲載終了・重複統合となった行は仕分け状態に関わらず DELETE パージし、行数を恒久有界化する。
"""

from __future__ import annotations

import datetime
import logging
from typing import Any

from django.db import connection
from django.db.models import Q
from django.utils import timezone
from package.ml.constants import EVAL_DB_WRITE_BATCH_SIZE
from package.ml.evaluation_ssot import normalize_utc_datetime
from package.ml.viewer_index_sync import (
    _compute_annual_cf_man,
    _compute_p10_discount_pct,
    _extract_pickup_tracks,
    _resolve_slack_notified_at,
    _to_float,
    _to_str,
    normalize_viewer_property_type,
)
from package.models.evaluation import PropertyEvaluation
from package.models.viewer import ViewerActiveProperty

logger = logging.getLogger(__name__)

ACTIVE_WINDOW_DAYS = 30

_AI_REPORT_FIELD_NAMES: tuple[str, ...] = (
    "ai_evaluation_summary",
    "area_evaluation",
    "station_evaluation",
    "hazard_evaluation",
    "property_spec_evaluation",
    "mansion_market_evaluation",
    "highest_and_best_use",
    "ai_positive_points",
    "ai_negative_points",
    "danchou_comment",
)


def is_evaluation_active(ev: Any, cutoff_utc: datetime.datetime) -> bool:
    """PropertyEvaluation が 1 ヶ月アクティブ窓・公開中・非重複の条件を満たすか判定する。"""
    if not bool(getattr(ev, "is_published", False)):
        return False
    if getattr(ev, "duplicate_of_id", None) is not None:
        return False
    first_seen = normalize_utc_datetime(getattr(ev, "first_seen_at", None))
    price_changed = normalize_utc_datetime(getattr(ev, "latest_price_changed_at", None))
    return (first_seen is not None and first_seen >= cutoff_utc) or (
        price_changed is not None and price_changed >= cutoff_utc
    )


def _needs_dcf_breakdown_recompute(
    ev: PropertyEvaluation,
    existing_active: ViewerActiveProperty | None,
) -> bool:
    """既存アクティブ行に有効な dcf_breakdown_json があり、価格・DCF 値不変なら再計算を省略する。"""
    if existing_active is None or not existing_active.dcf_breakdown_json:
        return True
    ev_price = int(ev.price_man or 0)
    if int(existing_active.price_man or 0) != ev_price:
        return True
    ev_dcf = _to_float(ev.dcf_theoretical_price)
    act_dcf = _to_float(existing_active.dcf_price_man)
    return ev_dcf is not None and act_dcf is not None and round(ev_dcf) != round(act_dcf)


def _invoke_dcf_breakdown(ev: PropertyEvaluation, prop: Any) -> tuple[float | None, dict[str, Any] | None, bool]:
    try:
        from package.ml.dcf_valuation import evaluate_dcf_with_breakdown

        interior = _to_float(getattr(ev, "interior_score", None))
        layout = _to_float(getattr(ev, "layout_score", None))
        dcf_res, breakdown = evaluate_dcf_with_breakdown(
            prop,
            ev.property_type,
            interior_score=interior if interior is not None else 3.0,
            layout_score=layout if layout is not None else 3.0,
        )
        bd_dict = breakdown.to_dict() if breakdown is not None else None
        paired_price = _to_float(getattr(dcf_res, "dcf_theoretical_price", None))
        if paired_price is None and isinstance(bd_dict, dict):
            paired_price = _to_float(bd_dict.get("dcf_theoretical_price_man"))
        return paired_price, bd_dict, True
    except Exception as exc:  # noqa: BLE001
        logger.debug("Paired DCF breakdown skipped for eval=%s: %s", ev.id, exc)
        return _to_float(ev.dcf_theoretical_price), None, False


def _compute_paired_dcf(
    ev: PropertyEvaluation,
    prop: Any | None,
    existing_active: ViewerActiveProperty | None,
    *,
    compute_dcf_breakdown: bool,
) -> tuple[float | None, dict[str, Any] | None, bool]:
    """
    (dcf_price_man, dcf_breakdown_json, computed_now) を返す。
    prop があり再計算が必要な場合は evaluate_dcf_with_breakdown() で両方を同時生成し乖離ゼロを保証する。
    """
    has_existing_pair = (
        existing_active is not None
        and existing_active.dcf_breakdown_json is not None
        and existing_active.dcf_price_man is not None
    )
    if not compute_dcf_breakdown:
        if has_existing_pair and existing_active is not None:
            return existing_active.dcf_price_man, existing_active.dcf_breakdown_json, False
        return _to_float(ev.dcf_theoretical_price), None, False

    if not _needs_dcf_breakdown_recompute(ev, existing_active) and existing_active is not None:
        return existing_active.dcf_price_man, existing_active.dcf_breakdown_json, False

    if prop is None:
        return _to_float(ev.dcf_theoretical_price), None, False

    return _invoke_dcf_breakdown(ev, prop)


def _resolve_annual_rent_man_from_eval(ev: PropertyEvaluation) -> float | None:
    if ev.annual_rent_man is not None:
        return float(ev.annual_rent_man)
    raw = _to_float(ev.estimated_annual_rent)
    if raw is None or raw <= 0.0:
        return None
    return round(raw / 10_000.0, 2) if raw >= 100_000.0 else round(raw, 2)


def _extract_ai_report_defaults(ev: PropertyEvaluation) -> dict[str, str]:
    return {
        field_name: str(getattr(ev, field_name, "") or "")
        for field_name in _AI_REPORT_FIELD_NAMES
    }


def build_active_property_defaults(
    ev: PropertyEvaluation,
    prop: Any | None = None,
    *,
    existing_active: ViewerActiveProperty | None = None,
    compute_dcf_breakdown: bool = True,
) -> tuple[dict[str, Any], bool]:
    """PropertyEvaluation (SSOT) から ViewerActiveProperty 用全カラム辞書を構築する。"""
    price_man = int(ev.price_man or 0)
    pred_man = _to_float(ev.second_stage_predicted_price or ev.first_stage_predicted_price)
    p10_man = _to_float(ev.first_stage_p10_price)
    p10_disc = (
        ev.p10_discount_pct
        if ev.p10_discount_pct is not None
        else _compute_p10_discount_pct(price_man, p10_man)
    )
    dcf_price_man, dcf_breakdown_json, dcf_computed = _compute_paired_dcf(
        ev,
        prop,
        existing_active,
        compute_dcf_breakdown=compute_dcf_breakdown,
    )

    is_notified = bool(getattr(ev, "is_slack_notified", False))
    normalized_tracks, primary_track = _extract_pickup_tracks(ev, is_notified)

    defaults: dict[str, Any] = {
        "company": _to_str(ev.company, 50).lower(),
        "property_type": normalize_viewer_property_type(ev.property_type, prop),
        "property_id": ev.property_id,
        "property_name": _to_str(ev.property_name, 255),
        "page_url": _to_str(ev.property_url, 500),
        "price_man": price_man,
        "prefecture": _to_str(ev.prefecture, 32),
        "city": _to_str(ev.city, 64),
        "address": _to_str(ev.address, 255),
        "station_name": _to_str(ev.station_name, 64),
        "railway_line": _to_str(ev.railway_line, 100),
        "walk_min": ev.walk_min,
        "station_passenger_volume": ev.station_passenger_volume,
        "structure": _to_str(ev.structure, 16),
        "age_years": ev.age_years,
        "units": ev.units,
        "land_area_m2": ev.land_area_m2,
        "building_area_m2": ev.building_area_m2,
        "gross_yield_pct": ev.gross_yield_pct or _to_float(ev.expected_gross_yield),
        "annual_rent_man": _resolve_annual_rent_man_from_eval(ev),
        "current_status": _to_str(ev.current_status, 64),
        "predicted_price_man": pred_man,
        "p10_price_man": p10_man,
        "p10_discount_pct": p10_disc,
        "dcf_price_man": dcf_price_man,
        "dcf_breakdown_json": dcf_breakdown_json,
        "expected_net_yield_pct": _to_float(ev.expected_net_yield),
        "sekisan_price_man": _to_float(ev.estimated_sekisan_price),
        "sekisan_ratio_pct": _to_float(ev.sekisan_ratio),
        "land_sekisan_ratio_pct": ev.land_sekisan_ratio_pct,
        "annual_cf_man": _compute_annual_cf_man(ev),
        "dscr": _to_float(ev.dscr),
        "total_investment_score": _to_float(ev.total_investment_score),
        "investment_rating": _to_str(ev.investment_rating, 10),
        "first_seen_at": normalize_utc_datetime(ev.first_seen_at),
        "latest_price_changed_at": normalize_utc_datetime(ev.latest_price_changed_at),
        "days_on_market": ev.days_on_market,
        "price_drop_count": int(ev.price_drop_count or 0),
        "latest_price_drop_man": ev.latest_price_drop_man,
        "is_published": True,
        "delisted_at": None,
        "is_slack_notified": is_notified,
        "slack_notified_at": _resolve_slack_notified_at(ev, is_notified),
        "recommendation_reason": _to_str(getattr(ev, "recommendation_reason", ""), 255),
        "pickup_tracks": normalized_tracks,
        "primary_pickup_track": primary_track,
        "is_anomaly": bool(ev.is_anomaly),
        "anomaly_reason": _to_str(ev.anomaly_reason, 255),
        "has_major_risk": bool(ev.has_major_risk),
        "is_unbuildable": bool(ev.is_unbuildable),
        "is_urbanization_control_area": bool(ev.is_urbanization_control_area),
        "is_leasehold": bool(ev.is_leasehold),
        "retaining_wall_risk": _to_str(ev.retaining_wall_risk or "none", 30),
        "road_width_est_m": _to_float(ev.road_width_est),
        "is_psychological_defect": bool(ev.is_psychological_defect),
        "is_as_is_condition": bool(ev.is_as_is_condition),
        "is_sublease": bool(ev.is_sublease),
        "renovation_budget_tier": _to_str(ev.renovation_budget_tier or "tier_medium", 30),
        **_extract_ai_report_defaults(ev),
    }
    return defaults, dcf_computed


def sync_viewer_active_property_for_evaluation(
    ev: PropertyEvaluation,
    prop: Any | None = None,
    *,
    window_days: int = ACTIVE_WINDOW_DAYS,
    compute_dcf_breakdown: bool = True,
    now_utc: datetime.datetime | None = None,
) -> ViewerActiveProperty | None:
    """単一評価レコードを viewer_active_property へ Upsert（条件外なら削除）する。"""
    now = normalize_utc_datetime(now_utc) or timezone.now().astimezone(datetime.UTC)
    cutoff = now - datetime.timedelta(days=max(1, int(window_days)))

    if not is_evaluation_active(ev, cutoff):
        ViewerActiveProperty.objects.filter(evaluation_id=ev.id).delete()
        return None

    existing = ViewerActiveProperty.objects.filter(evaluation_id=ev.id).first()
    defaults, _ = build_active_property_defaults(
        ev,
        prop,
        existing_active=existing,
        compute_dcf_breakdown=compute_dcf_breakdown,
    )
    obj, _ = ViewerActiveProperty.objects.update_or_create(
        evaluation=ev,
        defaults=defaults,
    )
    return obj


def _batch_fetch_raw_props(evals: list[PropertyEvaluation]) -> dict[int, Any]:
    """DCF 内訳再計算が必要なアクティブ行に限定して、元サイトテーブルからバッチ取得する。"""
    if not evals:
        return {}
    from routes.viewer_api_routes import _batch_fetch_properties

    return _batch_fetch_properties(evals)


def _bulk_upsert_active_chunk(
    chunk: list[PropertyEvaluation],
    *,
    with_dcf_breakdown: bool,
    batch_size: int,
    now: datetime.datetime,
) -> tuple[int, int]:
    eval_ids = [ev.id for ev in chunk]
    existing_map = {
        row.evaluation_id: row
        for row in ViewerActiveProperty.objects.filter(evaluation_id__in=eval_ids).only(
            "evaluation_id", "price_man", "dcf_price_man", "dcf_breakdown_json"
        )
    }

    prop_map: dict[int, Any] = {}
    if with_dcf_breakdown:
        needs_dcf = [
            ev for ev in chunk if _needs_dcf_breakdown_recompute(ev, existing_map.get(ev.id))
        ]
        if needs_dcf:
            prop_map = _batch_fetch_raw_props(needs_dcf)

    objs: list[ViewerActiveProperty] = []
    update_fields: list[str] | None = None
    dcf_computed_count = 0

    for ev in chunk:
        defaults, computed = build_active_property_defaults(
            ev,
            prop_map.get(ev.id),
            existing_active=existing_map.get(ev.id),
            compute_dcf_breakdown=with_dcf_breakdown,
        )
        if computed:
            dcf_computed_count += 1
        if update_fields is None:
            update_fields = [*defaults.keys(), "synced_at"]
        objs.append(ViewerActiveProperty(evaluation=ev, synced_at=now, **defaults))

    if not objs:
        return 0, 0

    bulk_kwargs: dict[str, Any] = {
        "batch_size": max(1, min(batch_size, EVAL_DB_WRITE_BATCH_SIZE)),
        "update_conflicts": True,
        "update_fields": update_fields or [],
    }
    if connection.features.supports_update_conflicts_with_target:
        bulk_kwargs["unique_fields"] = ["evaluation"]

    ViewerActiveProperty.objects.bulk_create(objs, **bulk_kwargs)
    return len(objs), dcf_computed_count


def _purge_inactive_rows(active_ids: set[int], *, batch_size: int = EVAL_DB_WRITE_BATCH_SIZE) -> int:
    """アクティブ集合に含まれない全行（1 ヶ月超過・非公開・重複）をチャンク削除する。"""
    existing_ids = list(ViewerActiveProperty.objects.values_list("evaluation_id", flat=True))
    stale_ids = [eid for eid in existing_ids if eid not in active_ids]
    if not stale_ids:
        return 0

    total_deleted = 0
    step = max(1, int(batch_size))
    for i in range(0, len(stale_ids), step):
        chunk_ids = stale_ids[i : i + step]
        deleted, _ = ViewerActiveProperty.objects.filter(evaluation_id__in=chunk_ids).delete()
        total_deleted += int(deleted)
    return total_deleted


def sync_viewer_active_properties(
    *,
    window_days: int = ACTIVE_WINDOW_DAYS,
    batch_size: int = EVAL_DB_WRITE_BATCH_SIZE,
    with_dcf_breakdown: bool = True,
    now_utc: datetime.datetime | None = None,
    progress_state: dict[str, int] | None = None,
    refresh_site_pickups: bool = True,
) -> dict[str, int]:
    """
    PropertyEvaluation (SSOT) から 1 ヶ月アクティブ物件を viewer_active_property へ全量同期し、
    期限切れ・非公開・重複行をパージする。
    """
    now = normalize_utc_datetime(now_utc) or timezone.now().astimezone(datetime.UTC)
    cutoff = now - datetime.timedelta(days=max(1, int(window_days)))
    chunk_size = max(1, int(batch_size))

    active_qs = (
        PropertyEvaluation.objects.filter(
            is_published=True,
            duplicate_of__isnull=True,
        )
        .filter(Q(first_seen_at__gte=cutoff) | Q(latest_price_changed_at__gte=cutoff))
        .order_by("id")
    )

    active_ids: set[int] = set()
    upserted = 0
    dcf_computed = 0
    last_id = 0

    while True:
        chunk = list(active_qs.filter(id__gt=last_id)[:chunk_size])
        if not chunk:
            break
        chunk_upserted, chunk_dcf = _bulk_upsert_active_chunk(
            chunk,
            with_dcf_breakdown=with_dcf_breakdown,
            batch_size=chunk_size,
            now=now,
        )
        upserted += chunk_upserted
        dcf_computed += chunk_dcf
        for ev in chunk:
            active_ids.add(ev.id)
        last_id = chunk[-1].id
        if progress_state is not None:
            progress_state["upserted"] = upserted
            progress_state["dcf_computed"] = dcf_computed
            progress_state["last_id"] = last_id

    purged = _purge_inactive_rows(active_ids, batch_size=min(chunk_size, EVAL_DB_WRITE_BATCH_SIZE))
    if progress_state is not None:
        progress_state["purged"] = purged

    site_pickup_updated = 0
    if refresh_site_pickups and active_ids:
        try:
            from package.ml.site_pickup_selector import refresh_site_pickup_tracks

            pickup_res = refresh_site_pickup_tracks(model_cls=ViewerActiveProperty)
            site_pickup_updated = int(pickup_res.get("updated_rows", 0))
        except Exception as exc:
            logger.warning("Site pickup tracks refresh skipped after active sync: %s", exc)

    stats = {
        "active_count": len(active_ids),
        "upserted": upserted,
        "dcf_computed": dcf_computed,
        "purged": purged,
        "site_pickup_updated": site_pickup_updated,
    }
    logger.info("ViewerActiveProperty sync completed (window=%dd): %s", window_days, stats)
    return stats
