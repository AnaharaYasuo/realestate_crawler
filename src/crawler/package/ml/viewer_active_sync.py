"""
1 週間（7 日）限定フロント専用ホットテーブル viewer_active_property 同期モジュール (Issue #2685 Phase 2, #2708)

- 抽出・保持条件:
    is_published = 1 AND duplicate_of_id IS NULL AND
    (first_seen_at >= NOW() - 7d OR latest_price_changed_at >= NOW() - 7d)
- 永続 SSOT である PropertyEvaluation から表示属性・評価値・リスク・AI レポート 10 列をコピーする。
- dcf_price_man と dcf_breakdown_json は evaluate_dcf_with_breakdown() の同一実行結果からペア保存し、
  表示数値と計算内訳の乖離をゼロ保証する（未算出または価格/DCF変動行のみ差分計算）。
- 1 週間超過・掲載終了・重複統合となった行は仕分け状態に関わらず DELETE パージし、行数を恒久有界化する。
- 初回・日次同期高速化 (Issue #2708):
  - オンデマンド外部 GSI ジオコーディング HTTP 呼び出しを遮断し、参照マスタを事前インメモリ展開する。
  - 2-Pass 軽量 PK ウィンドウ差分スキャンにより、既存未変更行の全列取得・DCF 再計算・DB 書き込みを完全スキップする。
"""

from __future__ import annotations

import contextlib
import datetime
import logging
import os
from collections.abc import Iterable, Iterator
from typing import Any, NamedTuple

from django.db import OperationalError, close_old_connections, connection
from django.db.models import BooleanField, Case, Max, Min, Q, Value, When
from django.utils import timezone
from package.ml.constants import EVAL_DB_WRITE_BATCH_SIZE
from package.ml.evaluation_ssot import normalize_utc_datetime
from package.ml.viewer_field_helpers import (
    _compute_annual_cf_man,
    _compute_p10_discount_pct,
    _extract_pickup_tracks,
    _resolve_slack_notified_at,
    _to_float,
    _to_str,
    compute_effective_p10_price_man,
    normalize_viewer_property_type,
    resolve_effective_p10_price_man,
)
from package.models.evaluation import PropertyEvaluation
from package.models.viewer import ViewerActiveProperty

logger = logging.getLogger(__name__)

ACTIVE_WINDOW_DAYS = 7
PK_SCAN_WINDOW_SIZE = 10_000
PROGRESS_LOG_INTERVAL = 2_000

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
    既定 (compute_dcf_breakdown=False, Issue #2756) では 4.5KB/行の JSON LOB を事前保存せず None とし、
    詳細画面 API 側で 1 件オンデマンド算出する。
    """
    if not compute_dcf_breakdown:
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


def _resolve_active_p10_discount_pct(
    price_man: int,
    second_stage_pred: Any,
    stored_p10_disc: Any,
    p10_man: float | None,
) -> float | None:
    computed = _compute_p10_discount_pct(price_man, p10_man)
    pred2 = _to_float(second_stage_pred)
    if pred2 is not None and pred2 > 0.0 and computed is not None:
        return computed
    return _to_float(stored_p10_disc) if stored_p10_disc is not None else computed


def build_active_property_defaults(
    ev: PropertyEvaluation,
    prop: Any | None = None,
    *,
    existing_active: ViewerActiveProperty | None = None,
    compute_dcf_breakdown: bool = False,
) -> tuple[dict[str, Any], bool]:
    """PropertyEvaluation (SSOT) から ViewerActiveProperty 用全カラム辞書を構築する。"""
    price_man = int(ev.price_man or 0)
    pred_man = _to_float(ev.second_stage_predicted_price or ev.first_stage_predicted_price)
    p10_man = resolve_effective_p10_price_man(ev)
    p10_disc = _resolve_active_p10_discount_pct(
        price_man,
        ev.second_stage_predicted_price,
        ev.p10_discount_pct,
        p10_man,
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
        "is_site_pickup": bool(is_notified or primary_track),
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
    compute_dcf_breakdown: bool = False,
    now_utc: datetime.datetime | None = None,
) -> ViewerActiveProperty | None:
    """単一評価レコードを viewer_active_property へ Upsert（条件外なら削除）する。"""
    now = normalize_utc_datetime(now_utc) or timezone.now().astimezone(datetime.UTC)
    cutoff = now - datetime.timedelta(days=max(1, int(window_days)))

    if not is_evaluation_active(ev, cutoff):
        ViewerActiveProperty.objects.filter(evaluation_id=ev.id).delete()
        return None

    existing = (
        ViewerActiveProperty.objects.filter(evaluation_id=ev.id).first()
        if compute_dcf_breakdown
        else None
    )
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
    existing_map: dict[int, ViewerActiveProperty] = {}
    prop_map: dict[int, Any] = {}
    if with_dcf_breakdown:
        eval_ids = [ev.id for ev in chunk]
        existing_map = {
            row.evaluation_id: row
            for row in ViewerActiveProperty.objects.filter(evaluation_id__in=eval_ids).only(
                "evaluation_id", "price_man", "dcf_price_man", "dcf_breakdown_json"
            )
        }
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


class _ActiveRowFingerprint(NamedTuple):
    synced_at: datetime.datetime | None
    price_man: int
    dcf_price_rounded: int | None
    is_slack_notified: bool
    is_anomaly: bool
    score_rounded: float | None
    has_dcf_breakdown: bool
    has_ai_summary: bool
    predicted_price_rounded: int | None = None
    p10_price_rounded: int | None = None
    p10_discount_rounded: float | None = None


@contextlib.contextmanager
def _suppress_ondemand_open_geo() -> Iterator[None]:
    """バッチ同期中のオンデマンド外部 GSI ジオコーディング HTTP 呼び出しを遮断する (Issue #2708)。"""
    prev = os.environ.get("ALLOW_ONDEMAND_OPEN_GEO")
    os.environ["ALLOW_ONDEMAND_OPEN_GEO"] = "0"
    try:
        yield
    finally:
        if prev is None:
            os.environ.pop("ALLOW_ONDEMAND_OPEN_GEO", None)
        else:
            os.environ["ALLOW_ONDEMAND_OPEN_GEO"] = prev


def _preload_dcf_reference_caches() -> None:
    """DCF 内訳計算用の地価・自治体・駅参照マスタをインメモリ一括ロードする（pytest 時はスキップ）。"""
    if os.getenv("PYTEST_CURRENT_TEST"):
        return
    try:
        from package.ml.features.reference_data import _init_global_caches

        _init_global_caches()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed to preload DCF reference caches (continuing): %s", exc)


def _round_optional_int(value: Any) -> int | None:
    parsed = _to_float(value)
    return round(parsed) if parsed is not None else None


def _round_optional_score(value: Any) -> float | None:
    parsed = _to_float(value)
    return round(parsed, 2) if parsed is not None else None


def _load_existing_active_fingerprints(
    *,
    check_dcf_breakdown: bool = False,
) -> dict[int, _ActiveRowFingerprint]:
    """既存 viewer_active_property の軽量フィンガープリントを一括取得する（既定では dcf_breakdown_json 列に一切触れない）。"""
    annotations: dict[str, Any] = {
        "_has_ai": Case(
            When(~Q(ai_evaluation_summary=""), then=Value(True)),
            default=Value(False),
            output_field=BooleanField(),
        ),
    }
    if check_dcf_breakdown:
        annotations["_has_dcf"] = Case(
            When(dcf_breakdown_json__isnull=False, then=Value(True)),
            default=Value(False),
            output_field=BooleanField(),
        )
    else:
        annotations["_has_dcf"] = Value(False, output_field=BooleanField())

    rows = ViewerActiveProperty.objects.annotate(**annotations).values_list(
        "evaluation_id",
        "synced_at",
        "price_man",
        "dcf_price_man",
        "is_slack_notified",
        "is_anomaly",
        "total_investment_score",
        "_has_dcf",
        "_has_ai",
        "predicted_price_man",
        "p10_price_man",
        "p10_discount_pct",
    )
    fps: dict[int, _ActiveRowFingerprint] = {}
    for (
        eval_id,
        synced_at,
        price_man,
        dcf_price_man,
        is_notified,
        is_anomaly,
        score,
        has_dcf,
        has_ai,
        pred_price_man,
        p10_price_man,
        p10_discount_pct,
    ) in rows:
        fps[int(eval_id)] = _ActiveRowFingerprint(
            synced_at=normalize_utc_datetime(synced_at),
            price_man=int(price_man or 0),
            dcf_price_rounded=_round_optional_int(dcf_price_man),
            is_slack_notified=bool(is_notified),
            is_anomaly=bool(is_anomaly),
            score_rounded=_round_optional_score(score),
            has_dcf_breakdown=bool(has_dcf),
            has_ai_summary=bool(has_ai),
            predicted_price_rounded=_round_optional_int(pred_price_man),
            p10_price_rounded=_round_optional_int(p10_price_man),
            p10_discount_rounded=_round_optional_score(p10_discount_pct),
        )
    return fps


def _latest_eval_timestamp(
    analyzed_at: Any,
    slack_notified_at: Any,
    latest_price_changed_at: Any,
) -> datetime.datetime | None:
    timestamps = [
        ts
        for ts in (
            normalize_utc_datetime(analyzed_at),
            normalize_utc_datetime(slack_notified_at),
            normalize_utc_datetime(latest_price_changed_at),
        )
        if ts is not None
    ]
    return max(timestamps) if timestamps else None


def _has_valuation_drift(
    price_man: int,
    first_pred: Any,
    second_pred: Any,
    first_p10: Any,
    unc_ratio: Any,
    stored_p10_disc: Any,
    fp: _ActiveRowFingerprint,
) -> bool:
    eff_pred = _round_optional_int(second_pred or first_pred)
    eff_p10 = compute_effective_p10_price_man(first_p10, second_pred, unc_ratio, first_pred)
    eff_disc = _resolve_active_p10_discount_pct(
        price_man,
        second_pred,
        stored_p10_disc,
        eff_p10,
    )
    return (
        eff_pred != fp.predicted_price_rounded
        or _round_optional_int(eff_p10) != fp.p10_price_rounded
        or _round_optional_score(eff_disc) != fp.p10_discount_rounded
    )


def _needs_active_row_sync(
    row: tuple[Any, ...],
    fp: _ActiveRowFingerprint | None,
    *,
    with_dcf_breakdown: bool,
) -> bool:
    """軽量フィンガープリント比較により、行の再同期（全列取得・Upsert）が必要か判定する。"""
    if fp is None:
        return True
    (
        _eval_id,
        analyzed_at,
        slack_notified_at,
        latest_price_changed_at,
        price_man,
        dcf_theoretical_price,
        is_slack_notified,
        is_anomaly,
        total_investment_score,
        has_ai_summary,
        first_stage_predicted_price,
        second_stage_predicted_price,
        first_stage_p10_price,
        prediction_uncertainty_ratio,
        p10_discount_pct,
    ) = row
    if with_dcf_breakdown and not fp.has_dcf_breakdown:
        return True
    price_int = int(price_man or 0)
    if (
        price_int != fp.price_man
        or bool(is_slack_notified) != fp.is_slack_notified
        or bool(is_anomaly) != fp.is_anomaly
        or _round_optional_score(total_investment_score) != fp.score_rounded
        or bool(has_ai_summary) != fp.has_ai_summary
    ):
        return True
    if _has_valuation_drift(
        price_int,
        first_stage_predicted_price,
        second_stage_predicted_price,
        first_stage_p10_price,
        prediction_uncertainty_ratio,
        p10_discount_pct,
        fp,
    ):
        return True
    ev_dcf = _round_optional_int(dcf_theoretical_price)
    if ev_dcf is not None and fp.dcf_price_rounded is not None and ev_dcf != fp.dcf_price_rounded:
        return True
    latest_ts = _latest_eval_timestamp(analyzed_at, slack_notified_at, latest_price_changed_at)
    return latest_ts is not None and (fp.synced_at is None or latest_ts > fp.synced_at)


def _scan_active_and_dirty_ids(
    cutoff: datetime.datetime,
    existing_fps: dict[int, _ActiveRowFingerprint],
    *,
    with_dcf_breakdown: bool,
    scan_window: int = PK_SCAN_WINDOW_SIZE,
) -> tuple[set[int], list[int], int]:
    """
    Pass 2: PropertyEvaluation を読み取り専用 PK ウィンドウで軽量列のみ走査し、
    全アクティブ ID 集合と差分同期が必要な dirty_ids を抽出する。
    """
    bounds = PropertyEvaluation.objects.aggregate(min_id=Min("id"), max_id=Max("id"))
    min_id = bounds.get("min_id")
    max_id = bounds.get("max_id")
    if min_id is None or max_id is None:
        return set(), [], 0

    active_ids: set[int] = set()
    dirty_ids: list[int] = []
    skipped_unchanged = 0
    step = max(1, int(scan_window))

    window_start = int(min_id)
    max_id_int = int(max_id)
    while window_start <= max_id_int:
        window_end = min(window_start + step - 1, max_id_int)
        rows = (
            PropertyEvaluation.objects.filter(
                id__gte=window_start,
                id__lte=window_end,
                is_published=True,
                duplicate_of__isnull=True,
            )
            .filter(Q(first_seen_at__gte=cutoff) | Q(latest_price_changed_at__gte=cutoff))
            .annotate(
                _has_ai=Case(
                    When(~Q(ai_evaluation_summary=""), then=Value(True)),
                    default=Value(False),
                    output_field=BooleanField(),
                )
            )
            .values_list(
                "id",
                "analyzed_at",
                "slack_notified_at",
                "latest_price_changed_at",
                "price_man",
                "dcf_theoretical_price",
                "is_slack_notified",
                "is_anomaly",
                "total_investment_score",
                "_has_ai",
                "first_stage_predicted_price",
                "second_stage_predicted_price",
                "first_stage_p10_price",
                "prediction_uncertainty_ratio",
                "p10_discount_pct",
            )
        )
        for row in rows:
            eval_id = int(row[0])
            active_ids.add(eval_id)
            if _needs_active_row_sync(
                row,
                existing_fps.get(eval_id),
                with_dcf_breakdown=with_dcf_breakdown,
            ):
                dirty_ids.append(eval_id)
            else:
                skipped_unchanged += 1
        window_start = window_end + 1

    dirty_ids.sort()
    return active_ids, dirty_ids, skipped_unchanged


def _upsert_dirty_ids(
    dirty_ids: list[int],
    *,
    with_dcf_breakdown: bool,
    chunk_size: int,
    now: datetime.datetime,
    progress_state: dict[str, int] | None,
    skipped_unchanged: int,
) -> tuple[int, int]:
    """Pass 3: 差分 ID のみ PK 直接参照で chunk_size 件ずつ Upsert し進捗を出力する。"""
    upserted = 0
    dcf_computed = 0
    total_dirty = len(dirty_ids)
    next_log_at = PROGRESS_LOG_INTERVAL

    for offset in range(0, total_dirty, chunk_size):
        chunk_ids = dirty_ids[offset : offset + chunk_size]
        chunk = list(PropertyEvaluation.objects.filter(id__in=chunk_ids).order_by("id"))
        if not chunk:
            continue
        chunk_upserted, chunk_dcf = _bulk_upsert_active_chunk(
            chunk,
            with_dcf_breakdown=with_dcf_breakdown,
            batch_size=chunk_size,
            now=now,
        )
        upserted += chunk_upserted
        dcf_computed += chunk_dcf
        last_id = chunk[-1].id
        if progress_state is not None:
            progress_state["upserted"] = upserted
            progress_state["dcf_computed"] = dcf_computed
            progress_state["last_id"] = last_id
        if upserted >= next_log_at:
            logger.info(
                "ViewerActiveProperty sync progress: upserted=%d/%d dcf_computed=%d skipped=%d last_id=%d",
                upserted,
                total_dirty,
                dcf_computed,
                skipped_unchanged,
                last_id,
            )
            next_log_at += PROGRESS_LOG_INTERVAL
    return upserted, dcf_computed


def _purge_inactive_rows(
    active_ids: set[int],
    *,
    batch_size: int = EVAL_DB_WRITE_BATCH_SIZE,
    existing_ids: Iterable[int] | None = None,
) -> int:
    """アクティブ集合に含まれない全行（7 日超過・非公開・重複）をチャンク削除する。"""
    id_source = (
        existing_ids
        if existing_ids is not None
        else ViewerActiveProperty.objects.values_list("evaluation_id", flat=True)
    )
    stale_ids = [int(eid) for eid in id_source if int(eid) not in active_ids]
    if not stale_ids:
        return 0

    total_deleted = 0
    step = max(1, int(batch_size))
    for i in range(0, len(stale_ids), step):
        chunk_ids = stale_ids[i : i + step]
        deleted, _ = ViewerActiveProperty.objects.filter(evaluation_id__in=chunk_ids).delete()
        total_deleted += int(deleted)
    return total_deleted


def _refresh_site_pickups_safe(active_ids: set[int], *, enabled: bool) -> int:
    if not enabled or not active_ids:
        return 0
    from package.ml.site_pickup_selector import refresh_site_pickup_tracks

    for attempt in range(2):
        try:
            close_old_connections()
            pickup_res = refresh_site_pickup_tracks(model_cls=ViewerActiveProperty)
            return int(pickup_res.get("updated_rows", 0))
        except OperationalError as exc:
            logger.warning(
                "Site pickup tracks refresh OperationalError (attempt %d/2): %s",
                attempt + 1,
                exc,
            )
            connection.close()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Site pickup tracks refresh skipped after active sync: %s", exc)
            return 0
    return 0


def sync_viewer_active_properties(
    *,
    window_days: int = ACTIVE_WINDOW_DAYS,
    batch_size: int = EVAL_DB_WRITE_BATCH_SIZE,
    with_dcf_breakdown: bool = False,
    now_utc: datetime.datetime | None = None,
    progress_state: dict[str, int] | None = None,
    refresh_site_pickups: bool = True,
) -> dict[str, int]:
    """
    PropertyEvaluation (SSOT) から 7 日アクティブ物件を viewer_active_property へ差分高速同期し、
    期限切れ・非公開・重複行をパージする。
    """
    now = normalize_utc_datetime(now_utc) or timezone.now().astimezone(datetime.UTC)
    cutoff = now - datetime.timedelta(days=max(1, int(window_days)))
    chunk_size = max(1, int(batch_size))

    with _suppress_ondemand_open_geo():
        if with_dcf_breakdown:
            _preload_dcf_reference_caches()

        existing_fps = _load_existing_active_fingerprints(
            check_dcf_breakdown=with_dcf_breakdown,
        )
        active_ids, dirty_ids, skipped_unchanged = _scan_active_and_dirty_ids(
            cutoff,
            existing_fps,
            with_dcf_breakdown=with_dcf_breakdown,
        )
        logger.info(
            "ViewerActiveProperty scan finished (window=%dd): active=%d dirty=%d skipped_unchanged=%d existing=%d",
            window_days,
            len(active_ids),
            len(dirty_ids),
            skipped_unchanged,
            len(existing_fps),
        )
        if progress_state is not None:
            progress_state["skipped_unchanged"] = skipped_unchanged

        upserted, dcf_computed = _upsert_dirty_ids(
            dirty_ids,
            with_dcf_breakdown=with_dcf_breakdown,
            chunk_size=chunk_size,
            now=now,
            progress_state=progress_state,
            skipped_unchanged=skipped_unchanged,
        )
        purged = _purge_inactive_rows(
            active_ids,
            batch_size=min(chunk_size, EVAL_DB_WRITE_BATCH_SIZE),
            existing_ids=existing_fps.keys(),
        )
        if progress_state is not None:
            progress_state["purged"] = purged

        site_pickup_updated = _refresh_site_pickups_safe(active_ids, enabled=refresh_site_pickups)

    stats = {
        "active_count": len(active_ids),
        "upserted": upserted,
        "skipped_unchanged": skipped_unchanged,
        "dcf_computed": dcf_computed,
        "purged": purged,
        "site_pickup_updated": site_pickup_updated,
    }
    logger.info("ViewerActiveProperty sync completed (window=%dd): %s", window_days, stats)
    return stats


def sync_evaluations_to_viewer_active(
    eval_ids: Iterable[int],
    *,
    window_days: int = ACTIVE_WINDOW_DAYS,
    batch_size: int = EVAL_DB_WRITE_BATCH_SIZE,
    now_utc: datetime.datetime | None = None,
) -> int:
    """指定された評価 ID 群のうちアクティブ条件を満たす行のみ viewer_active_property へ即時 Upsert する。"""
    unique_ids = list(dict.fromkeys(int(eid) for eid in eval_ids if int(eid) > 0))
    if not unique_ids:
        return 0
    now = normalize_utc_datetime(now_utc) or timezone.now().astimezone(datetime.UTC)
    cutoff = now - datetime.timedelta(days=max(1, int(window_days)))
    candidates = list(PropertyEvaluation.objects.filter(id__in=unique_ids).order_by("id"))
    active_rows = [ev for ev in candidates if is_evaluation_active(ev, cutoff)]
    if not active_rows:
        return 0
    with _suppress_ondemand_open_geo():
        upserted, _ = _bulk_upsert_active_chunk(
            active_rows,
            with_dcf_breakdown=False,
            batch_size=max(1, int(batch_size)),
            now=now,
        )
    return upserted
