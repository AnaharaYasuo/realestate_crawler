"""
サイト用ピックアップ（EstateScope・件数上限なし）のハイブリッド厳選エンジン (Issue #2696)。

設計方針:
- Slack プッシュ通知は Stage 2 クォータ（1日 N 件）で最上位のみを厳選して通知疲れ・AIコストを制御する。
- 一方、プル型閲覧であるサイト（EstateScope）には固定件数上限を設けず、各トラックについて
  「絶対品質ライン（品質保証） AND トラック内上位 P%（希少性保証、既定 site_top_percentile=5.0%）」
  のハイブリッド基準を満たす全公開アクティブ物件へ pickup_tracks / primary_pickup_track を付与する。
- 既存の Slack 厳選済み（is_slack_notified=True）物件のトラックタグは必ず保持・マージする。
"""

from __future__ import annotations

import logging
import math
from typing import Any

from package.ml.constants import EVAL_DB_WRITE_BATCH_SIZE
from package.ml.pickup_quality_guard import detect_pickup_quality_exclusion
from package.ml.recommendation_filter_config import (
    TRACK_ASSET_BARGAIN,
    TRACK_HIGH_CF,
    TRACK_ORDER,
    TRACK_PRICE_DROP,
    TRACK_SEKISAN_OVER,
    RecommendationFilterSettings,
    TrackFilterSettings,
    load_recommendation_filter_config_with_meta,
)
from package.models.viewer import ViewerActiveProperty

logger = logging.getLogger(__name__)

_INVESTMENT_PROPERTY_TYPES: frozenset[str] = frozenset(
    {
        "invest_apartment",
        "invest_kodate",
        "investmentapartment",
        "investmentkodate",
        "investment",
        "investmentbuilding",
        "apartment",
    }
)
_INVEST_KODATE_TYPES: frozenset[str] = frozenset({"invest_kodate", "investmentkodate"})
_MAJOR_RETAINING_WALL_RISKS: frozenset[str] = frozenset({"rc_legal", "stone_masonry", "two_tier_illegal"})
_SITE_PICKUP_ONLY_FIELDS: tuple[str, ...] = (
    "evaluation_id",
    "property_type",
    "property_name",
    "page_url",
    "prefecture",
    "city",
    "address",
    "station_name",
    "walk_min",
    "station_passenger_volume",
    "structure",
    "age_years",
    "land_area_m2",
    "building_area_m2",
    "price_man",
    "predicted_price_man",
    "p10_discount_pct",
    "dcf_price_man",
    "expected_net_yield_pct",
    "sekisan_price_man",
    "sekisan_ratio_pct",
    "annual_cf_man",
    "dscr",
    "days_on_market",
    "price_drop_count",
    "latest_price_drop_man",
    "is_anomaly",
    "is_unbuildable",
    "is_urbanization_control_area",
    "is_leasehold",
    "retaining_wall_risk",
    "road_width_est_m",
    "is_psychological_defect",
    "is_sublease",
    "is_slack_notified",
    "pickup_tracks",
    "primary_pickup_track",
)


def _to_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        parsed = float(val)
        return parsed if parsed == parsed else None
    except (TypeError, ValueError):
        return None


def _opt_float(val: float | None, default: float) -> float:
    return default if val is None else float(val)


def _opt_int(val: int | None, default: int) -> int:
    return default if val is None else int(val)


def _has_legal_or_wall_risk(row: Any, common: Any) -> bool:
    if common.exclude_non_rebuildable and getattr(row, "is_unbuildable", False):
        return True
    if common.exclude_urbanization_control_area and getattr(row, "is_urbanization_control_area", False):
        return True
    if common.exclude_leasehold and getattr(row, "is_leasehold", False):
        return True
    if common.exclude_retaining_wall:
        rw = str(getattr(row, "retaining_wall_risk", "") or "").lower()
        if rw in _MAJOR_RETAINING_WALL_RISKS:
            return True
    return False


def _has_narrow_road_risk(row: Any, common: Any) -> bool:
    if not (common.exclude_narrow_road and common.min_road_width_m > 0):
        return False
    ptype = str(getattr(row, "property_type", "") or "").lower()
    if ptype == "mansion":
        return False
    road_w = _to_float(getattr(row, "road_width_est_m", None))
    return road_w is not None and 0 < road_w < common.min_road_width_m


def _passes_common_site_guard(row: Any, cfg: RecommendationFilterSettings) -> bool:
    """全トラック共通の絶対品質ガード（異常値・重大リスク・除外都道府県・価格<=0 を除外）。"""
    if getattr(row, "is_anomaly", False):
        return False
    price_man = _to_float(getattr(row, "price_man", None))
    if price_man is None or price_man <= 0:
        return False
    pref = str(getattr(row, "prefecture", "") or "").strip()
    if pref and pref in cfg.common.excluded_prefectures:
        return False
    if _has_legal_or_wall_risk(row, cfg.common):
        return False
    if _has_narrow_road_risk(row, cfg.common):
        return False
    return (
        detect_pickup_quality_exclusion(
            row,
            max_walk_minutes=cfg.common.max_walk_minutes,
            min_station_volume=cfg.common.min_station_passenger_volume,
        )
        is None
    )


def _score_asset_bargain(
    row: Any,
    cfg: RecommendationFilterSettings,
    track_cfg: TrackFilterSettings | None,
) -> float | None:
    """Track 1 (💎 資産割安): 絶対品質ラインを満たす場合の P10 割安率スコアを返す。"""
    if track_cfg is None or not track_cfg.enabled:
        return None
    if getattr(row, "is_psychological_defect", False):
        return None
    disc = _to_float(getattr(row, "p10_discount_pct", None))
    if disc is None:
        return None
    if disc < cfg.common.min_discount_pct or disc >= cfg.common.max_realistic_discount_pct:
        return None
    return disc


def _resolve_min_net_yield(ptype: str, track_cfg: TrackFilterSettings) -> float:
    if ptype in _INVEST_KODATE_TYPES:
        return _opt_float(track_cfg.min_net_yield_kodate_pct, 9.0)
    return _opt_float(track_cfg.min_net_yield_apartment_pct, 7.5)


def _compute_dcf_discount_pct(dcf_man: float | None, price_man: float) -> float:
    if dcf_man is None or price_man <= 0 or dcf_man <= price_man:
        return 0.0
    return (dcf_man - price_man) / dcf_man * 100.0


def _is_high_cf_eligible(
    row: Any,
    ptype: str,
    track_cfg: TrackFilterSettings | None,
) -> bool:
    if track_cfg is None or not track_cfg.enabled:
        return False
    if ptype not in _INVESTMENT_PROPERTY_TYPES:
        return False
    return not (getattr(row, "is_sublease", False) or getattr(row, "is_psychological_defect", False))


def _passes_high_cf_criteria(
    *,
    ptype: str,
    net_yield: float | None,
    dscr: float | None,
    annual_cf: float | None,
    dcf_disc: float,
    track_cfg: TrackFilterSettings,
) -> bool:
    min_ny = _resolve_min_net_yield(ptype, track_cfg)
    min_dscr = _opt_float(track_cfg.min_dscr, 1.30)
    min_dcf_disc = _opt_float(track_cfg.min_dcf_discount_pct, 15.0)
    cf_positive = annual_cf is None or annual_cf > 0.0
    cf_non_negative = annual_cf is None or annual_cf >= 0.0
    cf_pass = (
        net_yield is not None
        and net_yield >= min_ny
        and dscr is not None
        and dscr >= min_dscr
        and cf_positive
    )
    dcf_pass = dcf_disc >= min_dcf_disc and cf_non_negative
    return cf_pass or dcf_pass


def _score_high_cf(
    row: Any,
    cfg: RecommendationFilterSettings,
    track_cfg: TrackFilterSettings | None,
) -> float | None:
    """Track 2 (💰 高CF・高利回り): 投資用物件の絶対品質ラインを満たす場合の収益スコアを返す。"""
    ptype = str(getattr(row, "property_type", "") or "").lower()
    if not _is_high_cf_eligible(row, ptype, track_cfg) or track_cfg is None:
        return None

    price_man = _to_float(getattr(row, "price_man", None)) or 0.0
    net_yield = _to_float(getattr(row, "expected_net_yield_pct", None))
    dscr = _to_float(getattr(row, "dscr", None))
    annual_cf = _to_float(getattr(row, "annual_cf_man", None))
    dcf_man = _to_float(getattr(row, "dcf_price_man", None))

    max_ny = _opt_float(track_cfg.max_realistic_net_yield_pct, 35.0)
    if net_yield is not None and net_yield > max_ny:
        return None
    if dcf_man is not None and price_man > 0 and dcf_man > price_man * cfg.common.max_realistic_valuation_ratio:
        return None

    dcf_disc = _compute_dcf_discount_pct(dcf_man, price_man)
    if not _passes_high_cf_criteria(
        ptype=ptype,
        net_yield=net_yield,
        dscr=dscr,
        annual_cf=annual_cf,
        dcf_disc=dcf_disc,
        track_cfg=track_cfg,
    ):
        return None

    return (net_yield or 0.0) * 3.0 + max(0.0, (dscr or 1.0) - 1.0) * 20.0 + dcf_disc * 0.5


def _score_sekisan_over(
    row: Any,
    cfg: RecommendationFilterSettings,
    track_cfg: TrackFilterSettings | None,
) -> float | None:
    """Track 3 (🏦 積算オーバー): 区分マンション以外の積算比率 100%超スコアを返す。"""
    if track_cfg is None or not track_cfg.enabled:
        return None
    ptype = str(getattr(row, "property_type", "") or "").lower()
    if ptype == "mansion" or getattr(row, "is_psychological_defect", False):
        return None

    price_man = _to_float(getattr(row, "price_man", None)) or 0.0
    sekisan_man = _to_float(getattr(row, "sekisan_price_man", None))
    sekisan_ratio = _to_float(getattr(row, "sekisan_ratio_pct", None))
    if sekisan_ratio is None and sekisan_man is not None and price_man > 0:
        sekisan_ratio = sekisan_man / price_man * 100.0
    if sekisan_ratio is None:
        return None

    if sekisan_ratio > cfg.common.max_realistic_valuation_ratio * 100.0:
        return None
    if sekisan_ratio < _opt_float(track_cfg.min_sekisan_ratio_pct, 100.0):
        return None
    return sekisan_ratio


def _compute_latest_drop_pct(price_man: float, latest_drop_man: float) -> float:
    prev_price = price_man + latest_drop_man
    if prev_price <= 0 or latest_drop_man <= 0:
        return 0.0
    return latest_drop_man / prev_price * 100.0


def _passes_price_drop_magnitude(
    row: Any,
    drop_count: int,
    latest_drop_man: float,
    latest_drop_pct: float,
    track_cfg: TrackFilterSettings,
) -> bool:
    min_count = _opt_int(track_cfg.min_price_drop_count, 2)
    min_drop_pct = _opt_float(track_cfg.min_latest_drop_pct, 5.0)
    min_drop_man = _opt_int(track_cfg.min_latest_drop_man, 200)
    if not (drop_count >= min_count or latest_drop_pct >= min_drop_pct or latest_drop_man >= min_drop_man):
        return False
    min_dom = _opt_int(track_cfg.min_days_on_market, 0)
    if min_dom <= 0:
        return True
    dom = getattr(row, "days_on_market", None)
    return dom is not None and int(dom) >= min_dom


def _passes_hypothetical_bid(
    row: Any,
    price_man: float,
    cfg: RecommendationFilterSettings,
    track_cfg: TrackFilterSettings,
) -> tuple[bool, float]:
    hyp_bid_pct = _opt_float(track_cfg.hypothetical_bid_discount_pct, 10.0)
    min_hyp_disc = _opt_float(track_cfg.min_hypothetical_discount_pct, 10.0)
    min_hyp_ny = _opt_float(track_cfg.min_hypothetical_net_yield_pct, 6.5)
    min_hyp_dscr = _opt_float(track_cfg.min_hypothetical_dscr, 1.20)

    pred_man = _to_float(getattr(row, "predicted_price_man", None)) or 0.0
    hyp_price = price_man * (1.0 - hyp_bid_pct / 100.0)
    hyp_disc = ((pred_man - hyp_price) / pred_man * 100.0) if (pred_man > hyp_price > 0) else 0.0
    asset_near_pass = min_hyp_disc <= hyp_disc < cfg.common.max_realistic_discount_pct

    net_yield = _to_float(getattr(row, "expected_net_yield_pct", None))
    dscr = _to_float(getattr(row, "dscr", None))
    cf_near_pass = (
        net_yield is not None
        and min_hyp_ny <= net_yield <= 35.0
        and dscr is not None
        and dscr >= min_hyp_dscr
    )
    return (asset_near_pass or cf_near_pass), hyp_disc


def _score_price_drop(
    row: Any,
    cfg: RecommendationFilterSettings,
    track_cfg: TrackFilterSettings | None,
) -> float | None:
    """Track 4 (📉 値下げ・指値チャンス): 値下げ履歴 + 仮指値準合格のスコアを返す。"""
    if track_cfg is None or not track_cfg.enabled:
        return None
    if getattr(row, "is_psychological_defect", False):
        return None

    drop_count = int(getattr(row, "price_drop_count", 0) or 0)
    if drop_count <= 0:
        return None

    price_man = _to_float(getattr(row, "price_man", None)) or 0.0
    latest_drop_man = abs(_to_float(getattr(row, "latest_price_drop_man", None)) or 0.0)
    latest_drop_pct = _compute_latest_drop_pct(price_man, latest_drop_man)
    if not _passes_price_drop_magnitude(row, drop_count, latest_drop_man, latest_drop_pct, track_cfg):
        return None

    passed, hyp_disc = _passes_hypothetical_bid(row, price_man, cfg, track_cfg)
    if not passed:
        return None
    return drop_count * 6.0 + latest_drop_pct * 2.0 + hyp_disc * 0.8


def select_top_percentile_ids(
    scored_items: list[tuple[int, float]],
    top_percentile: float,
) -> tuple[set[int], float | None]:
    """
    絶対品質ライン通過集合 (evaluation_id, score) から上位 P% を件数上限なしで選出する。
    同点タイ（score == cutoff）は公平性のため全件含める。
    """
    if not scored_items or top_percentile <= 0.0:
        return set(), None
    clamped_pct = min(100.0, max(0.0, float(top_percentile)))
    sorted_scores = sorted((score for _, score in scored_items), reverse=True)
    top_k = max(1, math.ceil(len(sorted_scores) * clamped_pct / 100.0))
    cutoff = sorted_scores[min(top_k - 1, len(sorted_scores) - 1)]
    selected_ids = {eid for eid, score in scored_items if score >= cutoff}
    return selected_ids, round(cutoff, 4)


def _normalize_existing_tracks(raw_tracks: Any, primary_track: str, is_notified: bool) -> list[str]:
    cleaned = (
        [str(t).strip() for t in raw_tracks if str(t or "").strip()]
        if isinstance(raw_tracks, (list, tuple))
        else []
    )
    ordered = [primary_track, *cleaned] if primary_track else cleaned
    result = list(dict.fromkeys(ordered))
    if not result and is_notified:
        result = [TRACK_ASSET_BARGAIN]
    return result


def _merge_row_tracks(
    row: Any,
    selected_by_track: dict[str, set[int]],
    scores_by_track: dict[str, dict[int, float]],
) -> tuple[list[str], str]:
    eid = row.evaluation_id
    is_notified = bool(getattr(row, "is_slack_notified", False))
    new_tracks = [tid for tid in TRACK_ORDER if eid in selected_by_track[tid]]

    if is_notified:
        existing_primary = str(getattr(row, "primary_pickup_track", "") or "").strip()
        preserved = _normalize_existing_tracks(getattr(row, "pickup_tracks", None), existing_primary, True)
        merged = [tid for tid in TRACK_ORDER if tid in new_tracks or tid in preserved]
        extra = [tid for tid in preserved if tid not in merged]
        final_tracks = merged + extra
    else:
        final_tracks = new_tracks

    if not final_tracks:
        return [], ""

    if TRACK_ASSET_BARGAIN in final_tracks:
        primary = TRACK_ASSET_BARGAIN
    else:
        primary = max(final_tracks, key=lambda tid: scores_by_track.get(tid, {}).get(eid, 0.0))
    return final_tracks, primary


_TRACK_SCORERS = {
    TRACK_ASSET_BARGAIN: _score_asset_bargain,
    TRACK_HIGH_CF: _score_high_cf,
    TRACK_SEKISAN_OVER: _score_sekisan_over,
    TRACK_PRICE_DROP: _score_price_drop,
}


def _collect_track_scores(
    rows: list[Any],
    cfg: RecommendationFilterSettings,
) -> tuple[dict[str, list[tuple[int, float]]], dict[str, dict[int, float]]]:
    scored_by_track: dict[str, list[tuple[int, float]]] = {tid: [] for tid in TRACK_ORDER}
    scores_map: dict[str, dict[int, float]] = {tid: {} for tid in TRACK_ORDER}
    for row in rows:
        if not _passes_common_site_guard(row, cfg):
            continue
        for tid in TRACK_ORDER:
            score = _TRACK_SCORERS[tid](row, cfg, cfg.get_track(tid))
            if score is not None:
                scored_by_track[tid].append((row.evaluation_id, score))
                scores_map[tid][row.evaluation_id] = score
    return scored_by_track, scores_map


def _select_all_track_percentiles(
    scored_by_track: dict[str, list[tuple[int, float]]],
    cfg: RecommendationFilterSettings,
) -> tuple[dict[str, set[int]], dict[str, dict[str, Any]]]:
    selected_by_track: dict[str, set[int]] = {}
    track_stats: dict[str, dict[str, Any]] = {}
    for tid in TRACK_ORDER:
        tcfg = cfg.get_track(tid)
        pct = tcfg.site_top_percentile if tcfg is not None else 5.0
        sel_ids, cutoff = select_top_percentile_ids(scored_by_track[tid], pct)
        selected_by_track[tid] = sel_ids
        track_stats[tid] = {
            "qualified_count": len(scored_by_track[tid]),
            "selected_count": len(sel_ids),
            "site_top_percentile": pct,
            "cutoff_score": cutoff,
        }
    return selected_by_track, track_stats


def _build_rows_to_update(
    rows: list[Any],
    selected_by_track: dict[str, set[int]],
    scores_map: dict[str, dict[int, float]],
    *,
    include_site_pickup_flag: bool = False,
) -> list[Any]:
    to_update: list[Any] = []
    for row in rows:
        new_tracks, new_primary = _merge_row_tracks(row, selected_by_track, scores_map)
        cur_tracks = row.pickup_tracks if isinstance(row.pickup_tracks, list) else []
        cur_primary = str(row.primary_pickup_track or "")
        new_is_site_pickup = bool(new_primary or getattr(row, "is_slack_notified", False))
        flag_changed = include_site_pickup_flag and (
            bool(getattr(row, "is_site_pickup", False)) != new_is_site_pickup
        )
        if cur_tracks != new_tracks or cur_primary != new_primary or flag_changed:
            row.pickup_tracks = new_tracks
            row.primary_pickup_track = new_primary
            if include_site_pickup_flag:
                row.is_site_pickup = new_is_site_pickup
            to_update.append(row)
    return to_update


def refresh_site_pickup_tracks(
    *,
    model_cls: type[ViewerActiveProperty] = ViewerActiveProperty,
    filter_config: RecommendationFilterSettings | None = None,
    batch_size: int = EVAL_DB_WRITE_BATCH_SIZE,
) -> dict[str, Any]:
    """
    ViewerActiveProperty（7日アクティブ正本）の全公開・非異常物件に対し、
    4 トラックの「絶対品質ライン AND トラック内上位 P%（件数上限なし）」を一括判定し、
    pickup_tracks / primary_pickup_track / is_site_pickup を差分更新する。
    """
    cfg = filter_config
    if cfg is None:
        cfg, _ = load_recommendation_filter_config_with_meta(use_db=True)

    qs = model_cls.objects.all()
    only_fields = (*_SITE_PICKUP_ONLY_FIELDS, "is_site_pickup")
    rows = list(qs.only(*only_fields))
    scored_by_track, scores_map = _collect_track_scores(rows, cfg)
    selected_by_track, track_stats = _select_all_track_percentiles(scored_by_track, cfg)
    to_update = _build_rows_to_update(
        rows,
        selected_by_track,
        scores_map,
        include_site_pickup_flag=True,
    )

    update_fields = ["pickup_tracks", "primary_pickup_track", "is_site_pickup"]
    effective_batch = max(1, min(batch_size, EVAL_DB_WRITE_BATCH_SIZE))
    for offset in range(0, len(to_update), effective_batch):
        model_cls.objects.bulk_update(
            to_update[offset : offset + effective_batch],
            update_fields,
        )

    summary = {
        "model": model_cls.__name__,
        "scanned_rows": len(rows),
        "updated_rows": len(to_update),
        "tracks": track_stats,
    }
    logger.info("Site pickup tracks refreshed: %s", summary)
    return summary
