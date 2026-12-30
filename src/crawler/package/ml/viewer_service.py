"""
EstateScope Viewer Phase 1 サービス層 (Issue #2504)

- 高速インデックス検索・カーソルページネーション・タブ別集計
- 事前条件3点セットによる即時合格（exact_pass）/ 指値準合格（near_pass）判定および件数シミュレーション
- ユーザー別事前条件プロファイル CRUD（メール完全分離）
- ユーザー別物件仕分け（triage）永続化（検討中登録時の AI 審査ブリーフ queued 遷移）
"""

from __future__ import annotations

import base64
import datetime
import json
import logging
import os
import threading
import time
from typing import Any

from django.db import DatabaseError, connection, transaction
from django.db.models import F, Q, QuerySet
from package.models.evaluation import PropertyEvaluation
from package.models.viewer import (
    ViewerPropertyIndex,
    ViewerPropertyTriage,
    ViewerSearchProfile,
    ViewerSummarySnapshot,
)

logger = logging.getLogger(__name__)

STATUS_UNREVIEWED = "unreviewed"
STATUS_SHORTLISTED = "shortlisted"
STATUS_WATCHING = "watching"
STATUS_PASSED = "passed"
VALID_TRIAGE_STATUSES = frozenset(
    {STATUS_UNREVIEWED, STATUS_SHORTLISTED, STATUS_WATCHING, STATUS_PASSED}
)

TIER_EXACT_PASS = "exact_pass"
TIER_NEAR_PASS = "near_pass"
TIER_BELOW_THRESHOLD = "below_threshold"

BRIEF_NOT_STARTED = "not_started"
BRIEF_QUEUED = "queued"

DEFAULT_NEAR_PASS_GAP_PCT = 15.0
MAX_VIEWER_LIMIT = 200
MIN_VIEWER_LIMIT = 1

_PROPERTY_TYPE_FILTER_ALIASES: dict[str, tuple[str, ...]] = {
    "apartment": ("invest_apartment",),
    "investmentapartment": ("invest_apartment",),
    "invest_apartment": ("invest_apartment",),
    "investmentbuilding": ("invest_apartment",),
    "invest_building": ("invest_apartment",),
    "invest_kodate": ("invest_kodate",),
    "investment_kodate": ("invest_kodate",),
    "investmentkodate": ("invest_kodate",),
    "investment": ("invest_apartment", "invest_kodate"),
    "mansion": ("mansion",),
    "kodate": ("kodate",),
    "tochi": ("tochi",),
}


def _to_float(value: Any) -> float | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _to_int(value: Any) -> int | None:
    val = _to_float(value)
    return round(val) if val is not None else None


def encode_cursor(score: float | None, eval_id: int) -> str:
    """ソートキー (score, evaluation_id) を URL 安全な Base64 カーソルへエンコードする。"""
    payload = json.dumps([score, int(eval_id)], separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(payload).decode("ascii")


def decode_cursor(cursor: str | None) -> tuple[float | None, int] | None:
    """Base64 カーソル文字列を (score, evaluation_id) へデコードする。不正値は None。"""
    if not cursor:
        return None
    try:
        raw = base64.urlsafe_b64decode(cursor.encode("ascii"))
        parsed = json.loads(raw.decode("utf-8"))
        if not isinstance(parsed, list) or len(parsed) != 2:
            return None
        score = None if parsed[0] is None else float(parsed[0])
        eval_id = int(parsed[1])
        return score, eval_id
    except (ValueError, TypeError):
        return None


def _matches_hard_constraints(
    idx: ViewerPropertyIndex,
    constraints: dict[str, Any],
    near_gap_pct: float,
) -> bool:
    list_checks = (
        ("prefectures", idx.prefecture),
        ("cities", idx.city),
        ("propertyTypes", idx.property_type),
        ("structures", idx.structure),
    )
    for key, val in list_checks:
        allowed = constraints.get(key) or []
        if allowed and val not in allowed:
            return False
    return _matches_numeric_constraints(idx, constraints, near_gap_pct) and _matches_risk_constraints(
        idx, constraints
    )


def _matches_numeric_constraints(
    idx: ViewerPropertyIndex,
    constraints: dict[str, Any],
    near_gap_pct: float,
) -> bool:
    max_price = _to_float(constraints.get("maxPriceMan"))
    if max_price is not None and max_price > 0:
        min_ratio = max(0.5, 1.0 - max(0.0, near_gap_pct) / 100.0)
        if (idx.price_man * min_ratio) > max_price:
            return False

    min_units = _to_int(constraints.get("minUnits"))
    if min_units is not None and (idx.units is None or idx.units < min_units):
        return False

    max_walk = _to_int(constraints.get("maxWalkMin"))
    if max_walk is not None and (idx.walk_min is None or idx.walk_min > max_walk):
        return False

    max_age = _to_int(constraints.get("maxAgeYears"))
    return not (max_age is not None and (idx.age_years is None or idx.age_years > max_age))


def _matches_risk_constraints(
    idx: ViewerPropertyIndex,
    constraints: dict[str, Any],
) -> bool:
    risk_checks = (
        ("excludeUnbuildable", idx.is_unbuildable),
        ("excludeLeasehold", idx.is_leasehold),
        ("excludeUrbanizationControl", idx.is_urbanization_control_area),
    )
    return not any(constraints.get(key) and flag for key, flag in risk_checks)


def _metric_required_ratio(actual: float | None, minimum: float | None) -> float | None:
    if minimum is None or minimum <= 0:
        return 1.0
    if actual is None or actual <= 0:
        return None
    return actual / minimum


def _required_price_ratio_for_criteria(
    idx: ViewerPropertyIndex,
    constraints: dict[str, Any],
    criteria: dict[str, Any],
) -> float | None:
    """
    全合格基準を満たすために必要な売出価格倍率の上限 (<= 1.0) を算出する。
    1.0 以上なら現行価格で即時合格。達成不能な項目がある場合は None を返す。
    """
    ratios: list[float] = [1.0]

    max_price = _to_float(constraints.get("maxPriceMan"))
    if max_price is not None and max_price > 0 and idx.price_man > 0:
        ratios.append(max_price / idx.price_man)

    metric_specs = (
        (idx.expected_net_yield_pct, _to_float(criteria.get("minNetYieldPct"))),
        (idx.dscr, _to_float(criteria.get("minDscr"))),
        (idx.sekisan_ratio_pct, _to_float(criteria.get("minSekisanRatioPct"))),
    )
    for actual, minimum in metric_specs:
        ratio = _metric_required_ratio(actual, minimum)
        if ratio is None:
            return None
        ratios.append(ratio)

    cf_ratio = _required_ratio_for_cf(idx, _to_float(criteria.get("minAnnualCfMan")))
    if cf_ratio is None:
        return None
    ratios.append(cf_ratio)

    return min(ratios)


def _required_ratio_for_cf(idx: ViewerPropertyIndex, min_cf: float | None) -> float | None:
    if min_cf is None:
        return 1.0
    if idx.annual_cf_man is None:
        return None
    if idx.annual_cf_man >= min_cf:
        return 1.0
    if (
        idx.price_man > 0
        and idx.expected_net_yield_pct is not None
        and idx.expected_net_yield_pct > 0
        and idx.dscr is not None
        and idx.dscr > 0
    ):
        noi_man = idx.price_man * idx.expected_net_yield_pct / 100.0
        debt_service_man = noi_man / idx.dscr
        if debt_service_man > 0 and noi_man > min_cf:
            return (noi_man - min_cf) / debt_service_man
    return None


def classify_qualification_tier(
    idx: ViewerPropertyIndex,
    profile_dict: dict[str, Any] | None,
) -> tuple[str, int | None, float | None]:
    """
    事前条件プロファイルに対し、(qualification_tier, target_bid_price_man, target_bid_discount_pct) を判定する。
    """
    if not profile_dict:
        return TIER_EXACT_PASS, None, None

    constraints = profile_dict.get("constraints") or {}
    criteria = profile_dict.get("criteria") or {}
    near_gap_pct = _to_float(criteria.get("nearPassBidGapPct"))
    if near_gap_pct is None:
        near_gap_pct = DEFAULT_NEAR_PASS_GAP_PCT

    if not _matches_hard_constraints(idx, constraints, near_gap_pct):
        return TIER_BELOW_THRESHOLD, None, None

    req_ratio = _required_price_ratio_for_criteria(idx, constraints, criteria)
    if req_ratio is None or req_ratio <= 0:
        return TIER_BELOW_THRESHOLD, None, None

    if req_ratio >= 1.0:
        return TIER_EXACT_PASS, None, None

    min_allowed_ratio = max(0.5, 1.0 - max(0.0, near_gap_pct) / 100.0)
    if req_ratio >= min_allowed_ratio:
        target_bid = int(idx.price_man * req_ratio)
        discount_pct = round((1.0 - req_ratio) * 100.0, 1)
        return TIER_NEAR_PASS, target_bid, discount_pct

    return TIER_BELOW_THRESHOLD, None, None


def count_properties_for_profile(profile_payload: dict[str, Any]) -> dict[str, int]:
    """事前条件3点セットに対する市場ヒット件数（即時合格・準合格・隔離件数）をシミュレーションする。"""
    published_qs = ViewerPropertyIndex.objects.filter(is_published=True)
    quarantined_count = published_qs.filter(is_anomaly=True).count()
    healthy_rows = list(published_qs.filter(is_anomaly=False))

    exact_count = 0
    near_count = 0
    for row in healthy_rows:
        tier, _, _ = classify_qualification_tier(row, profile_payload)
        if tier == TIER_EXACT_PASS:
            exact_count += 1
        elif tier == TIER_NEAR_PASS:
            near_count += 1

    return {
        "exactPassCount": exact_count,
        "nearPassCount": near_count,
        "quarantinedAnomalyCount": quarantined_count,
        "totalActiveMarketCount": len(healthy_rows),
    }


def _apply_cursor_filter(
    qs: QuerySet[ViewerPropertyIndex],
    cursor_pair: tuple[float | None, int] | None,
) -> QuerySet[ViewerPropertyIndex]:
    if cursor_pair is None:
        return qs
    last_score, last_id = cursor_pair
    if last_score is None:
        return qs.filter(total_investment_score__isnull=True, evaluation_id__lt=last_id)
    return qs.filter(
        Q(total_investment_score__lt=last_score)
        | Q(total_investment_score=last_score, evaluation_id__lt=last_id)
        | Q(total_investment_score__isnull=True)
    )


def _apply_basic_filters(
    qs: QuerySet[ViewerPropertyIndex],
    *,
    company: str,
    property_type: str,
    query_text: str,
    include_anomalies: bool,
) -> QuerySet[ViewerPropertyIndex]:
    if not include_anomalies:
        qs = qs.filter(is_anomaly=False)
    if company and company != "all":
        qs = qs.filter(company=company)
    if property_type and property_type != "all":
        aliases = _PROPERTY_TYPE_FILTER_ALIASES.get(property_type)
        if aliases:
            qs = qs.filter(property_type__in=aliases)
        else:
            qs = qs.filter(property_type=property_type)
    if query_text:
        qs = qs.filter(
            Q(property_name__icontains=query_text)
            | Q(address__icontains=query_text)
            | Q(prefecture__icontains=query_text)
            | Q(city__icontains=query_text)
            | Q(station_name__icontains=query_text)
            | Q(railway_line__icontains=query_text)
            | Q(page_url__icontains=query_text)
        )
    return qs


def _serialize_triage_dict(triage: ViewerPropertyTriage | None) -> dict[str, Any]:
    if triage is None:
        return {
            "status": STATUS_UNREVIEWED,
            "passReason": None,
            "passReasonMemo": "",
            "targetBidPriceMan": None,
            "reappearPriceMan": None,
            "briefStatus": BRIEF_NOT_STARTED,
            "updatedAt": None,
        }
    return {
        "status": triage.status,
        "passReason": triage.pass_reason or None,
        "passReasonMemo": triage.pass_reason_memo or "",
        "targetBidPriceMan": triage.target_bid_price_man,
        "reappearPriceMan": triage.reappear_price_man,
        "briefStatus": triage.brief_status,
        "updatedAt": triage.updated_at.isoformat() if triage.updated_at else None,
    }


_JST = datetime.timezone(datetime.timedelta(hours=9))


def serialize_ai_report(ev: PropertyEvaluation | None) -> dict[str, Any] | None:
    """PropertyEvaluation に保存済みの AI 多面鑑定レポート＆団長コメントをシリアライズする。"""
    if ev is None:
        return None
    report = {
        "summary": (getattr(ev, "ai_evaluation_summary", "") or "").strip(),
        "areaEvaluation": (getattr(ev, "area_evaluation", "") or "").strip(),
        "stationEvaluation": (getattr(ev, "station_evaluation", "") or "").strip(),
        "hazardEvaluation": (getattr(ev, "hazard_evaluation", "") or "").strip(),
        "propertySpecEvaluation": (getattr(ev, "property_spec_evaluation", "") or "").strip(),
        "mansionMarketEvaluation": (getattr(ev, "mansion_market_evaluation", "") or "").strip(),
        "highestAndBestUse": (getattr(ev, "highest_and_best_use", "") or "").strip(),
        "positivePoints": (getattr(ev, "ai_positive_points", "") or "").strip(),
        "negativePoints": (getattr(ev, "ai_negative_points", "") or "").strip(),
        "danchouComment": (getattr(ev, "danchou_comment", "") or "").strip(),
    }
    if not any(report.values()):
        return None
    return report


def _serialize_indexed_item(
    idx: ViewerPropertyIndex,
    triage: ViewerPropertyTriage | None,
    profile_dict: dict[str, Any] | None,
    *,
    include_ai_report: bool = False,
) -> dict[str, Any]:
    tier, target_bid, target_disc = classify_qualification_tier(idx, profile_dict)
    triage_payload = _serialize_triage_dict(triage)
    routes = (
        [{"railway": idx.railway_line, "station": idx.station_name, "walkMinute": idx.walk_min}]
        if (idx.station_name or idx.railway_line)
        else []
    )
    ai_report = serialize_ai_report(idx.evaluation) if include_ai_report else None
    return {
        "id": idx.evaluation_id,
        "propertyId": idx.property_id,
        "company": idx.company,
        "propertyType": idx.property_type,
        "propertyName": idx.property_name,
        "pageUrl": idx.page_url,
        "price": idx.price_man * 10_000,
        "priceMan": idx.price_man,
        "prefecture": idx.prefecture,
        "city": idx.city,
        "address": idx.address,
        "stationName": idx.station_name,
        "railwayLine": idx.railway_line,
        "walkMin": idx.walk_min,
        "routes": routes,
        "structure": idx.structure,
        "kouzou": idx.structure,
        "ageYears": idx.age_years,
        "units": idx.units,
        "tochiMenseki": idx.land_area_m2,
        "tatemonoMenseki": idx.building_area_m2,
        "kenpei": getattr(idx, "kenpei", None),
        "youseki": getattr(idx, "youseki", None),
        "youtoChiiki": getattr(idx, "youto_chiiki", None) or getattr(idx, "youtoChiiki", None),
        "grossYield": idx.gross_yield_pct,
        "grossYieldPct": idx.gross_yield_pct,
        "annualRent": int(idx.annual_rent_man * 10_000) if idx.annual_rent_man is not None else None,
        "annualRentMan": idx.annual_rent_man,
        "currentStatus": idx.current_status or None,
        "daysOnMarket": idx.days_on_market,
        "priceDropCount": idx.price_drop_count,
        "latestPriceDropMan": idx.latest_price_drop_man,
        "isPublished": idx.is_published,
        "delistedAt": idx.delisted_at.isoformat() if idx.delisted_at else None,
        "isDailyPick": bool(idx.is_slack_notified),
        "slackNotifiedAt": idx.slack_notified_at.isoformat() if idx.slack_notified_at else None,
        "recommendationReason": idx.recommendation_reason or "",
        "pickupTracks": _resolve_pickup_tracks(idx.pickup_tracks, idx.primary_pickup_track, bool(idx.is_slack_notified)),
        "primaryPickupTrack": _resolve_primary_pickup_track(idx.pickup_tracks, idx.primary_pickup_track, bool(idx.is_slack_notified)),
        "aiReport": ai_report,
        "isAnomaly": idx.is_anomaly,
        "anomalyReason": idx.anomaly_reason or None,
        "qualificationTier": tier,
        "targetBidPriceMan": target_bid,
        "targetBidDiscountPct": target_disc,
        "evaluation": {
            "firstStagePredictedPrice": idx.predicted_price_man,
            "firstStageP10Price": idx.p10_price_man,
            "p10DiscountPct": idx.p10_discount_pct,
            "dcfTheoreticalPrice": int(idx.dcf_price_man) if idx.dcf_price_man is not None else None,
            "expectedNetYield": idx.expected_net_yield_pct,
            "estimatedSekisanPrice": idx.sekisan_price_man,
            "sekisanRatio": idx.sekisan_ratio_pct,
            "landSekisanRatio": idx.land_sekisan_ratio_pct,
            "cashFlow": idx.annual_cf_man,
            "dscr": idx.dscr,
            "totalInvestmentScore": idx.total_investment_score,
            "investmentRating": idx.investment_rating,
        },
        "riskFlags": {
            "hasMajorRisk": idx.has_major_risk,
            "isUnbuildable": idx.is_unbuildable,
            "isUrbanizationControlArea": idx.is_urbanization_control_area,
            "isLeasehold": idx.is_leasehold,
            "retainingWallRisk": idx.retaining_wall_risk,
            "roadWidthEstM": idx.road_width_est_m,
            "isPsychologicalDefect": idx.is_psychological_defect,
            "isAsIsCondition": idx.is_as_is_condition,
            "isSublease": idx.is_sublease,
            "renovationBudgetTier": idx.renovation_budget_tier,
        },
        "triage": triage_payload,
        "briefStatus": triage_payload["briefStatus"],
    }


_PICKUP_TRACK_ORDER: tuple[str, ...] = ("asset_bargain", "high_cf", "sekisan_over", "price_drop")
_VALID_PICKUP_TRACKS: frozenset[str] = frozenset(_PICKUP_TRACK_ORDER)


def _resolve_pickup_tracks(raw_tracks: Any, primary_track: str | None, is_notified: bool) -> list[str]:
    tracks: list[str] = []
    if isinstance(raw_tracks, (list, tuple)):
        for t in raw_tracks:
            ts = str(t or "").strip()
            if ts in _VALID_PICKUP_TRACKS and ts not in tracks:
                tracks.append(ts)
    pt = str(primary_track or "").strip()
    if pt in _VALID_PICKUP_TRACKS and pt not in tracks:
        tracks.insert(0, pt)
    if not tracks and is_notified:
        tracks = ["asset_bargain"]
    return tracks


def _resolve_primary_pickup_track(raw_tracks: Any, primary_track: str | None, is_notified: bool) -> str | None:
    tracks = _resolve_pickup_tracks(raw_tracks, primary_track, is_notified)
    pt = str(primary_track or "").strip()
    if pt in tracks:
        return pt
    return tracks[0] if tracks else None


def _matches_tab(
    idx: ViewerPropertyIndex,
    triage: ViewerPropertyTriage | None,
    tab: str,
    tier: str,
) -> bool:
    status = triage.status if triage is not None else STATUS_UNREVIEWED
    if tab == "all" or not tab:
        return True
    if tab == "daily_picks":
        return bool(idx.is_slack_notified)
    if tab == STATUS_UNREVIEWED:
        if status == STATUS_PASSED and triage is not None and triage.reappear_price_man:
            return idx.price_man <= triage.reappear_price_man
        return status == STATUS_UNREVIEWED
    if tab in (STATUS_SHORTLISTED, STATUS_WATCHING, STATUS_PASSED):
        return status == tab
    if tab == "price_dropped":
        return idx.price_drop_count > 0
    if tab == "near_pass":
        return tier == TIER_NEAR_PASS
    return True


def _load_profile_dict(user_email: str, profile_id: int | None) -> dict[str, Any] | None:
    if profile_id is None:
        return None
    prof = ViewerSearchProfile.objects.filter(id=profile_id, user_email=user_email).first()
    if prof is None:
        return None
    return serialize_profile(prof)


_SUMMARY_CACHE_LOCK = threading.Lock()
_SUMMARY_COMPUTE_LOCK = threading.Lock()
_SUMMARY_CACHE_DATA: dict[str, Any] | None = None
_SUMMARY_CACHE_TS: float = 0.0
_DEFAULT_SUMMARY_CACHE_TTL_SECONDS = 300.0
_SUMMARY_SNAPSHOT_PK = 1


def _is_pytest_running() -> bool:
    return bool(os.environ.get("PYTEST_CURRENT_TEST"))


def _get_summary_cache_ttl_seconds() -> float:
    raw = os.environ.get("VIEWER_SUMMARY_CACHE_TTL_SECONDS")
    if raw is not None and raw.strip() != "":
        try:
            return max(0.0, float(raw))
        except ValueError:
            return _DEFAULT_SUMMARY_CACHE_TTL_SECONDS
    if _is_pytest_running():
        return 0.0
    return _DEFAULT_SUMMARY_CACHE_TTL_SECONDS


def clear_viewer_summary_cache() -> None:
    """プロセス内の ViewerPropertyIndex サマリー集計キャッシュをクリアする。"""
    global _SUMMARY_CACHE_DATA, _SUMMARY_CACHE_TS
    with _SUMMARY_CACHE_LOCK:
        _SUMMARY_CACHE_DATA = None
        _SUMMARY_CACHE_TS = 0.0


def _order_by_desc_nulls_last(
    qs: QuerySet[ViewerPropertyIndex],
    field_name: str,
    tiebreaker: str,
) -> QuerySet[ViewerPropertyIndex]:
    """
    MySQL では ORDER BY col DESC で NULL が自然に末尾へ配置されるため、
    IS NULL ソートによる filesort を回避して複合インデックスを活用する (Issue #2607)。
    """
    if connection.vendor == "mysql":
        return qs.order_by(f"-{field_name}", tiebreaker)
    return qs.order_by(F(field_name).desc(nulls_last=True), tiebreaker)


def _compute_daily_picks_summary(
    base_published: QuerySet[ViewerPropertyIndex],
) -> tuple[int, int, str | None]:
    daily_qs = base_published.filter(is_anomaly=False, is_slack_notified=True)
    daily_count = daily_qs.count()
    if daily_count == 0:
        return 0, 0, None
    now_jst = datetime.datetime.now(_JST)
    start_of_today_jst = now_jst.replace(hour=0, minute=0, second=0, microsecond=0)
    today_count = daily_qs.filter(slack_notified_at__gte=start_of_today_jst).count()
    latest_dt = (
        daily_qs.filter(slack_notified_at__isnull=False)
        .order_by("-slack_notified_at")
        .values_list("slack_notified_at", flat=True)
        .first()
    )
    latest_iso = latest_dt.isoformat() if latest_dt is not None else None
    return daily_count, today_count, latest_iso


def _compute_pickup_track_counts(
    base_published: QuerySet[ViewerPropertyIndex],
) -> dict[str, int]:
    track_counts: dict[str, int] = dict.fromkeys(_PICKUP_TRACK_ORDER, 0)
    daily_qs = base_published.filter(is_anomaly=False, is_slack_notified=True)
    for raw_tracks, primary_track in daily_qs.values_list("pickup_tracks", "primary_pickup_track"):
        for tid in _resolve_pickup_tracks(raw_tracks, primary_track, True):
            track_counts[tid] = track_counts.get(tid, 0) + 1
    return track_counts


def _normalize_pickup_track_counts(raw: Any) -> dict[str, int]:
    normalized: dict[str, int] = dict.fromkeys(_PICKUP_TRACK_ORDER, 0)
    if isinstance(raw, dict):
        for tid in _PICKUP_TRACK_ORDER:
            try:
                normalized[tid] = max(0, int(raw.get(tid) or 0))
            except (TypeError, ValueError):
                normalized[tid] = 0
    return normalized


def _compute_global_viewer_summary_live(
    base_published: QuerySet[ViewerPropertyIndex],
) -> dict[str, Any]:
    quarantined_count = base_published.filter(is_anomaly=True).count()
    daily_picks_count, today_daily_picks_count, latest_notified_at = _compute_daily_picks_summary(
        base_published
    )
    pickup_track_counts = (
        _compute_pickup_track_counts(base_published)
        if daily_picks_count > 0
        else dict.fromkeys(_PICKUP_TRACK_ORDER, 0)
    )
    return {
        "quarantined_count": quarantined_count,
        "daily_picks_count": daily_picks_count,
        "today_daily_picks_count": today_daily_picks_count,
        "latest_notified_at": latest_notified_at,
        "pickup_track_counts": pickup_track_counts,
    }


def _parse_iso_datetime(raw: str | None) -> datetime.datetime | None:
    if not raw:
        return None
    try:
        return datetime.datetime.fromisoformat(raw)
    except ValueError:
        return None


def _persist_viewer_summary_snapshot(
    computed: dict[str, Any],
    *,
    now_jst: datetime.datetime | None = None,
) -> None:
    jst_date = (now_jst or datetime.datetime.now(_JST)).date().isoformat()
    ViewerSummarySnapshot.objects.update_or_create(
        id=_SUMMARY_SNAPSHOT_PK,
        defaults={
            "quarantined_count": int(computed.get("quarantined_count") or 0),
            "daily_picks_count": int(computed.get("daily_picks_count") or 0),
            "today_daily_picks_count": int(computed.get("today_daily_picks_count") or 0),
            "latest_notified_at": _parse_iso_datetime(computed.get("latest_notified_at")),
            "pickup_track_counts_json": _normalize_pickup_track_counts(
                computed.get("pickup_track_counts")
            ),
            "snapshot_jst_date": jst_date,
        },
    )


def _read_viewer_summary_snapshot() -> dict[str, Any] | None:
    try:
        snap = ViewerSummarySnapshot.objects.filter(id=_SUMMARY_SNAPSHOT_PK).first()
    except DatabaseError as exc:
        logger.warning("ViewerSummarySnapshot read failed; falling back to live query: %s", exc)
        return None
    if snap is None:
        return None
    today_jst = datetime.datetime.now(_JST).date().isoformat()
    today_count = int(snap.today_daily_picks_count or 0) if snap.snapshot_jst_date == today_jst else 0
    return {
        "quarantined_count": int(snap.quarantined_count or 0),
        "daily_picks_count": int(snap.daily_picks_count or 0),
        "today_daily_picks_count": today_count,
        "latest_notified_at": snap.latest_notified_at.isoformat() if snap.latest_notified_at else None,
        "pickup_track_counts": _normalize_pickup_track_counts(snap.pickup_track_counts_json),
    }


def refresh_viewer_summary_snapshot(
    base_published: QuerySet[ViewerPropertyIndex] | None = None,
) -> dict[str, Any]:
    """バッチ同期・配信完了時に ViewerSummarySnapshot (1行テーブル) とプロセス内キャッシュを最新化する (Issue #2665)。"""
    global _SUMMARY_CACHE_DATA, _SUMMARY_CACHE_TS
    qs = base_published if base_published is not None else ViewerPropertyIndex.objects.filter(is_published=True)
    computed = _compute_global_viewer_summary_live(qs)
    _persist_viewer_summary_snapshot(computed)
    if _get_summary_cache_ttl_seconds() > 0.0:
        with _SUMMARY_CACHE_LOCK:
            _SUMMARY_CACHE_DATA = dict(computed)
            _SUMMARY_CACHE_TS = time.monotonic()
    return computed


def _load_or_compute_global_summary(
    base_published: QuerySet[ViewerPropertyIndex],
) -> dict[str, Any]:
    snapshot = _read_viewer_summary_snapshot()
    if snapshot is not None:
        return snapshot

    computed = _compute_global_viewer_summary_live(base_published)
    if not _is_pytest_running():
        try:
            _persist_viewer_summary_snapshot(computed)
        except DatabaseError as exc:
            logger.warning("ViewerSummarySnapshot auto-persist skipped: %s", exc)
    return computed


def _read_cached_summary(ttl: float) -> dict[str, Any] | None:
    if ttl <= 0.0:
        return None
    now = time.monotonic()
    with _SUMMARY_CACHE_LOCK:
        if _SUMMARY_CACHE_DATA is not None and (now - _SUMMARY_CACHE_TS) < ttl:
            return dict(_SUMMARY_CACHE_DATA)
    return None


def _get_global_viewer_summary(
    base_published: QuerySet[ViewerPropertyIndex],
) -> dict[str, Any]:
    """
    公開中 ViewerPropertyIndex のサマリーを取得する（事前計算 1 行スナップショット＋single-flight 300秒 TTL キャッシュ）。

    Issue #2612 / #2665: リクエスト時のオンデマンド全件集計および並列リクエストによる
    Thundering Herd を防止し、db-f1-micro への DB 負荷を実質ゼロに抑える。
    """
    global _SUMMARY_CACHE_DATA, _SUMMARY_CACHE_TS
    ttl = _get_summary_cache_ttl_seconds()
    cached = _read_cached_summary(ttl)
    if cached is not None:
        return cached

    with _SUMMARY_COMPUTE_LOCK:
        cached = _read_cached_summary(ttl)
        if cached is not None:
            return cached

        computed = _load_or_compute_global_summary(base_published)
        if ttl > 0.0:
            with _SUMMARY_CACHE_LOCK:
                _SUMMARY_CACHE_DATA = dict(computed)
                _SUMMARY_CACHE_TS = time.monotonic()
        return computed


def _matches_page_filters(
    idx: ViewerPropertyIndex,
    triage: ViewerPropertyTriage | None,
    tab: str,
    item: dict[str, Any],
    normalized_track: str,
) -> bool:
    if not _matches_tab(idx, triage, tab, item["qualificationTier"]):
        return False
    return normalized_track not in _VALID_PICKUP_TRACKS or normalized_track in item["pickupTracks"]


def _compute_item_status_increments(
    idx: ViewerPropertyIndex,
    triage: ViewerPropertyTriage | None,
) -> tuple[int, int]:
    if idx.is_anomaly:
        return 0, 0
    triage_status = triage.status if triage else STATUS_UNREVIEWED
    return int(triage_status == STATUS_UNREVIEWED), int((idx.price_drop_count or 0) > 0)


def _collect_indexed_page(
    ordered: QuerySet[ViewerPropertyIndex],
    *,
    fetch_window: int,
    clamped_limit: int,
    user_triages: dict[int, ViewerPropertyTriage],
    profile_dict: dict[str, Any] | None,
    tab: str,
    is_daily_picks_mode: bool,
    pickup_track: str = "",
) -> tuple[list[dict[str, Any]], bool, ViewerPropertyIndex | None, int, int, int]:
    """ソート済み ViewerPropertyIndex から1ページ分を抽出し、ページ内カウントを返す。"""
    matched: list[dict[str, Any]] = []
    has_more = False
    last_idx: ViewerPropertyIndex | None = None
    near_pass_count = 0
    unreviewed_count = 0
    price_dropped_count = 0
    normalized_track = pickup_track.strip().lower() if pickup_track else ""

    for idx in ordered[:fetch_window]:
        triage = user_triages.get(idx.evaluation_id)
        item = _serialize_indexed_item(
            idx,
            triage,
            profile_dict,
            include_ai_report=is_daily_picks_mode,
        )
        near_pass_count += int(item["qualificationTier"] == TIER_NEAR_PASS)
        if not _matches_page_filters(idx, triage, tab, item, normalized_track):
            continue
        if len(matched) >= clamped_limit:
            has_more = True
            break
        matched.append(item)
        last_idx = idx
        unrev_inc, drop_inc = _compute_item_status_increments(idx, triage)
        unreviewed_count += unrev_inc
        price_dropped_count += drop_inc

    return matched, has_more, last_idx, near_pass_count, unreviewed_count, price_dropped_count


def query_viewer_properties_indexed(
    *,
    user_email: str,
    company: str = "",
    property_type: str = "",
    query_text: str = "",
    limit: int = 50,
    cursor: str | None = None,
    include_anomalies: bool = False,
    tab: str = "all",
    profile_id: int | None = None,
    recommended_only: bool = False,
    pickup_track: str = "",
) -> dict[str, Any]:
    """ViewerPropertyIndex を使った高速検索・異常値隔離・カーソルページネーション・仕分け統合取得。"""
    base_published = ViewerPropertyIndex.objects.filter(is_published=True)
    global_summary = _get_global_viewer_summary(base_published)
    user_triages = {
        row.evaluation_id: row
        for row in ViewerPropertyTriage.objects.filter(user_email=user_email)
    }

    normalized_track = (pickup_track or "").strip().lower()
    has_track_filter = normalized_track in _VALID_PICKUP_TRACKS
    is_daily_picks_mode = recommended_only or tab == "daily_picks" or has_track_filter
    qs = _apply_basic_filters(
        base_published,
        company=company,
        property_type=property_type,
        query_text=query_text,
        include_anomalies=include_anomalies,
    )
    if is_daily_picks_mode:
        ordered = _order_by_desc_nulls_last(
            qs.filter(is_slack_notified=True).select_related("evaluation"),
            "slack_notified_at",
            "-evaluation_id",
        )
    else:
        ordered = _order_by_desc_nulls_last(
            _apply_cursor_filter(qs, decode_cursor(cursor)),
            "total_investment_score",
            "-evaluation_id",
        )

    profile_dict = _load_profile_dict(user_email, profile_id)
    clamped_limit = max(MIN_VIEWER_LIMIT, min(MAX_VIEWER_LIMIT, limit))
    needs_wide_window = (
        tab not in ("", "all", "daily_picks") or profile_dict is not None or has_track_filter
    )
    if has_track_filter:
        fetch_window = clamped_limit * 4 + 1
    elif needs_wide_window:
        fetch_window = clamped_limit * 3 + 1
    else:
        fetch_window = clamped_limit + 1

    (
        matched,
        has_more,
        last_idx,
        near_pass_count,
        unreviewed_count,
        price_dropped_count,
    ) = _collect_indexed_page(
        ordered,
        fetch_window=fetch_window,
        clamped_limit=clamped_limit,
        user_triages=user_triages,
        profile_dict=profile_dict,
        tab=tab,
        is_daily_picks_mode=is_daily_picks_mode,
        pickup_track=normalized_track if has_track_filter else "",
    )

    next_cursor = (
        encode_cursor(last_idx.total_investment_score, last_idx.evaluation_id)
        if (has_more and last_idx is not None and not is_daily_picks_mode)
        else None
    )

    return {
        "items": matched,
        "nextCursor": next_cursor,
        "summary": {
            "unreviewedCount": unreviewed_count,
            "priceDroppedCount": price_dropped_count,
            "nearPassCount": near_pass_count,
            "quarantinedAnomalyCount": global_summary["quarantined_count"],
            "dailyPicksCount": global_summary["daily_picks_count"],
            "todayDailyPicksCount": global_summary["today_daily_picks_count"],
            "latestSlackNotifiedAt": global_summary["latest_notified_at"],
            "pickupTrackCounts": dict(global_summary.get("pickup_track_counts") or {}),
        },
        "syncedAt": datetime.datetime.now(datetime.UTC).isoformat(),
    }


def serialize_profile(profile: ViewerSearchProfile) -> dict[str, Any]:
    return {
        "id": profile.id,
        "name": profile.name,
        "isDefault": bool(profile.is_default),
        "constraints": profile.constraints_json or {},
        "financing": profile.financing_json or {},
        "criteria": profile.criteria_json or {},
        "createdAt": profile.created_at.isoformat() if profile.created_at else None,
        "updatedAt": profile.updated_at.isoformat() if profile.updated_at else None,
    }


def list_user_profiles(user_email: str) -> list[dict[str, Any]]:
    rows = ViewerSearchProfile.objects.filter(user_email=user_email).order_by("-is_default", "-updated_at")
    return [serialize_profile(row) for row in rows]


@transaction.atomic
def create_user_profile(user_email: str, payload: dict[str, Any]) -> dict[str, Any]:
    name = str(payload.get("name") or "").strip()
    if not name:
        raise ValueError("'name' is required.")
    is_default = bool(payload.get("isDefault", False))
    if is_default:
        ViewerSearchProfile.objects.filter(user_email=user_email, is_default=True).update(is_default=False)

    prof = ViewerSearchProfile.objects.create(
        user_email=user_email,
        name=name[:100],
        is_default=is_default,
        constraints_json=payload.get("constraints") if isinstance(payload.get("constraints"), dict) else {},
        financing_json=payload.get("financing") if isinstance(payload.get("financing"), dict) else {},
        criteria_json=payload.get("criteria") if isinstance(payload.get("criteria"), dict) else {},
    )
    return serialize_profile(prof)


@transaction.atomic
def update_user_profile(user_email: str, profile_id: int, payload: dict[str, Any]) -> dict[str, Any] | None:
    prof = ViewerSearchProfile.objects.filter(id=profile_id, user_email=user_email).first()
    if prof is None:
        return None
    if "name" in payload:
        name = str(payload.get("name") or "").strip()
        if not name:
            raise ValueError("'name' cannot be empty.")
        prof.name = name[:100]
    if "isDefault" in payload:
        new_default = bool(payload["isDefault"])
        if new_default:
            ViewerSearchProfile.objects.filter(user_email=user_email, is_default=True).exclude(
                id=prof.id
            ).update(is_default=False)
        prof.is_default = new_default
    if isinstance(payload.get("constraints"), dict):
        prof.constraints_json = payload["constraints"]
    if isinstance(payload.get("financing"), dict):
        prof.financing_json = payload["financing"]
    if isinstance(payload.get("criteria"), dict):
        prof.criteria_json = payload["criteria"]
    prof.save()
    return serialize_profile(prof)


def delete_user_profile(user_email: str, profile_id: int) -> bool:
    deleted_count, _ = ViewerSearchProfile.objects.filter(id=profile_id, user_email=user_email).delete()
    return deleted_count > 0


def upsert_user_triage(
    user_email: str,
    evaluation_id: int,
    payload: dict[str, Any],
) -> dict[str, Any] | None:
    eval_rec = PropertyEvaluation.objects.filter(id=evaluation_id).first()
    if eval_rec is None:
        return None

    status = str(payload.get("status") or "").strip().lower()
    if status not in VALID_TRIAGE_STATUSES:
        raise ValueError(f"Invalid triage status: {status}")

    existing = ViewerPropertyTriage.objects.filter(
        user_email=user_email, evaluation=eval_rec
    ).first()
    current_brief_status = existing.brief_status if existing is not None else BRIEF_NOT_STARTED
    trigger_brief = bool(payload.get("triggerAiBrief", True))
    next_brief_status = (
        BRIEF_QUEUED
        if (status == STATUS_SHORTLISTED and trigger_brief and current_brief_status == BRIEF_NOT_STARTED)
        else current_brief_status
    )

    triage, _ = ViewerPropertyTriage.objects.update_or_create(
        user_email=user_email,
        evaluation=eval_rec,
        defaults={
            "status": status,
            "pass_reason": str(payload.get("passReason") or "")[:50],
            "pass_reason_memo": str(payload.get("passReasonMemo") or ""),
            "target_bid_price_man": _to_int(payload.get("targetBidPriceMan")),
            "reappear_price_man": _to_int(payload.get("reappearPriceMan")),
            "brief_status": next_brief_status,
        },
    )
    return {
        "evaluationId": evaluation_id,
        **_serialize_triage_dict(triage),
    }
