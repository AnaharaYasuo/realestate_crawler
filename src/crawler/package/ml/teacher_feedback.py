"""
Google Sheets 経由 ブラウザ Gemini 教師フィードバック＆インクリメンタル改善サイクル (Issue #2765).

- ピックアップ物件（Slack通知済み + サイトピックアップ上位）を Google Sheets `review_queue`
  形式へ整形・重複除外・トラック分散選抜する。
- ブラウザ Gemini（専用 Gem）が記入した教師評価行をバリデーション・正規化し、
  合格率（BUY+WATCH）・原因レイヤー別集計・頻出 NG タグ・4層別改善アクション提案を算出する。
- 追加ライブラリ依存なしの Pure-Python Google Sheets API v4 クライアント（google.auth + urllib）と
  ローカル CSV/TSV I/O の双方を提供する。
"""

from __future__ import annotations

import csv
import datetime
import json
import logging
import math
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

JST = datetime.timezone(datetime.timedelta(hours=9))

REVIEW_QUEUE_SHEET_NAME = "review_queue"
SHEETS_API_BASE_URL = "https://sheets.googleapis.com/v4/spreadsheets"
SHEETS_SCOPES: tuple[str, ...] = ("https://www.googleapis.com/auth/spreadsheets",)

AUTO_EXPORT_HEADERS: tuple[str, ...] = (
    "exported_date",
    "evaluation_id",
    "pickup_source",
    "primary_track",
    "property_type",
    "property_name",
    "address",
    "access",
    "asking_price_man",
    "ml_predicted_price_man",
    "p10_discount_pct",
    "sekisan_price_man",
    "expected_net_yield_pct",
    "dscr",
    "ai_rating",
    "property_url",
    "spec_and_notes_digest",
)

TEACHER_INPUT_HEADERS: tuple[str, ...] = (
    "teacher_verdict",
    "teacher_score",
    "teacher_fair_price_man",
    "failure_layer",
    "reason_tags",
    "teacher_summary",
    "suggested_rule",
    "sync_status",
)

REVIEW_QUEUE_HEADERS: list[str] = list(AUTO_EXPORT_HEADERS + TEACHER_INPUT_HEADERS)

ALLOWED_VERDICTS: frozenset[str] = frozenset({"BUY", "WATCH", "PASS", "REJECT"})
PASSING_VERDICTS: frozenset[str] = frozenset({"BUY", "WATCH"})
ALLOWED_FAILURE_LAYERS: frozenset[str] = frozenset(
    {"NONE", "PARSER", "FILTER", "ML_OVERESTIMATE", "QUALITATIVE_RISK"}
)
ALLOWED_SYNC_STATUSES: frozenset[str] = frozenset({"PENDING", "IMPORTED", "PATCHED"})
IMPORTED_SYNC_STATUSES: frozenset[str] = frozenset({"IMPORTED", "PATCHED"})

LAYER_REMEDIATION_HINTS: dict[str, str] = {
    "PARSER": "各社パーサーまたは report_generator.py のテキスト抽出正規表現を修正し、権利・接道・面積等の見落としを解消",
    "FILTER": "recommendation_filter_config.py の閾値および site_pickup_selector.py の共通/カテゴリ別ガードを厳格化",
    "ML_OVERESTIMATE": "daily_feedback.py への教師妥当価格乖離ペナルティ反映・特徴量見直し・軽量リランカー導入",
    "QUALITATIVE_RISK": "report_generator.py のプロンプトへ本NG事例を動的 Few-Shot（失敗事例DB）として注入",
}

_MAX_DIGEST_CHARS = 500
_SYNC_STATUS_COL_LETTER = "Y"


@dataclass(frozen=True)
class TeacherFeedbackRecord:
    """正規化済みの 1 件分の教師フィードバックレコード。"""

    exported_date: str
    evaluation_id: int
    pickup_source: str
    primary_track: str
    property_type: str
    property_name: str
    address: str
    asking_price_man: float | None
    ml_predicted_price_man: float | None
    p10_discount_pct: float | None
    property_url: str
    teacher_verdict: str
    teacher_score: int | None
    teacher_fair_price_man: float | None
    failure_layer: str
    reason_tags: list[str]
    teacher_summary: str
    suggested_rule: str
    sync_status: str
    sheet_row_number: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _clean_inline_text(value: Any, max_len: int = 300) -> str:
    if value is None:
        return ""
    text = " ".join(str(value).replace("\t", " ").replace("\r", " ").replace("\n", " ").split())
    if len(text) <= max_len:
        return text
    return text[: max_len - 1] + "…"


def _to_float_or_none(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    s = str(value).strip().replace(",", "")
    if not s:
        return None
    try:
        parsed = float(s)
        return parsed if math.isfinite(parsed) else None
    except (TypeError, ValueError):
        return None


def _to_int_or_none(value: Any) -> int | None:
    fval = _to_float_or_none(value)
    return round(fval) if fval is not None else None


def _fmt_number(value: Any, decimals: int = 0) -> int | float | str:
    fval = _to_float_or_none(value)
    if fval is None:
        return ""
    if decimals <= 0:
        return round(fval)
    return round(fval, decimals)


def _get_attr(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


_AUDIT_SOURCES: frozenset[str] = frozenset({"both", "slack", "site"})


def classify_teacher_lane(pickup_source: str) -> str:
    """pickup_source を 3 レーン (pickup_audit / stage1_near_miss / random_sample) または旧 stage1_legacy へ分類する。"""
    src = str(pickup_source or "").strip().lower()
    if src in _AUDIT_SOURCES:
        return "pickup_audit"
    if src in {"stage1_near_miss", "random_sample"}:
        return src
    return "stage1_legacy"


def _resolve_pickup_source(row: Any) -> str:
    explicit_lane = str(_get_attr(row, "_teacher_lane", "") or "").strip().lower()
    if explicit_lane in {"stage1_near_miss", "random_sample"}:
        return explicit_lane
    is_slack = bool(_get_attr(row, "is_slack_notified", False))
    is_site = bool(_get_attr(row, "is_site_pickup", False)) or bool(
        str(_get_attr(row, "primary_pickup_track", "") or "").strip()
    )
    if is_slack and is_site:
        return "both"
    if is_slack:
        return "slack"
    if is_site:
        return "site"
    return "stage1"


def _format_access_summary(row: Any) -> str:
    line = str(_get_attr(row, "railway_line", "") or "").strip()
    station = str(_get_attr(row, "station_name", "") or "").strip()
    walk = _to_int_or_none(_get_attr(row, "walk_min", None))
    vol = _to_int_or_none(_get_attr(row, "station_passenger_volume", None))
    parts: list[str] = []
    if line or station:
        parts.append(f"{line} {station}駅".strip() if station else line)
    if walk is not None:
        parts.append(f"徒歩{walk}分")
    if vol is not None and vol > 0:
        parts.append(f"乗降{vol:,}人/日")
    return " ".join(parts)


def _collect_spec_parts(row: Any) -> list[str]:
    parts: list[str] = []
    ptype = str(_get_attr(row, "property_type", "") or "").strip().lower()
    structure = str(_get_attr(row, "structure", "") or "").strip()
    age = _to_int_or_none(_get_attr(row, "age_years", None))
    units = _to_int_or_none(_get_attr(row, "units", None))
    land_m2 = _to_float_or_none(_get_attr(row, "land_area_m2", None))
    bldg_m2 = _to_float_or_none(_get_attr(row, "building_area_m2", None))
    gross_y = _to_float_or_none(_get_attr(row, "gross_yield_pct", None))

    if structure:
        parts.append(f"構造:{structure}")
    if age is not None and ptype != "tochi":
        parts.append(f"築{age}年")
    if units is not None and units > 0:
        parts.append(f"総戸数{units}戸")
    if land_m2 is not None and land_m2 > 0:
        parts.append(f"土地{land_m2:.1f}m2")
    if bldg_m2 is not None and bldg_m2 > 0:
        parts.append(f"建物{bldg_m2:.1f}m2")
    if gross_y is not None and gross_y > 0:
        parts.append(f"表面利回り{gross_y:.2f}%")
    return parts


_RISK_FLAG_LABELS: tuple[tuple[str, str], ...] = (
    ("is_leasehold", "借地権"),
    ("is_unbuildable", "再建築不可"),
    ("is_urbanization_control_area", "市街化調整区域"),
    ("is_psychological_defect", "心理的瑕疵"),
    ("is_sublease", "サブリース"),
)


def _collect_risk_labels(row: Any) -> list[str]:
    risks = [label for attr, label in _RISK_FLAG_LABELS if _get_attr(row, attr, False)]
    rw = str(_get_attr(row, "retaining_wall_risk", "") or "").strip()
    if rw and rw.lower() != "none":
        risks.append(f"擁壁:{rw}")
    road_w = _to_float_or_none(_get_attr(row, "road_width_est_m", None))
    if road_w is not None and road_w > 0:
        risks.append(f"前面道路{road_w:.1f}m")
    return risks


def build_spec_and_notes_digest(row: Any) -> str:
    """ブラウザ Gemini が URL を開かずとも高精度判定できるスペック・リスク・備考ダイジェストを生成する。"""
    parts = _collect_spec_parts(row)
    risks = _collect_risk_labels(row)
    if risks:
        parts.append("リスク[" + "/".join(risks) + "]")

    reason = _clean_inline_text(_get_attr(row, "recommendation_reason", ""), max_len=120)
    if reason:
        parts.append(f"抽出理由:{reason}")
    neg = _clean_inline_text(_get_attr(row, "ai_negative_points", ""), max_len=180)
    if neg:
        parts.append(f"AI懸念:{neg}")

    return _clean_inline_text(" | ".join(parts), max_len=_MAX_DIGEST_CHARS)


def build_review_queue_row(row: Any, *, exported_date: str | None = None) -> list[Any]:
    """ViewerActiveProperty 互換オブジェクトから `review_queue` の 25 列レコードを生成する。"""
    exp_date = exported_date or datetime.datetime.now(JST).date().isoformat()
    eval_id = _to_int_or_none(_get_attr(row, "evaluation_id", None))
    return [
        exp_date,
        eval_id if eval_id is not None else "",
        _resolve_pickup_source(row),
        str(_get_attr(row, "primary_pickup_track", "") or "").strip(),
        str(_get_attr(row, "property_type", "") or "").strip(),
        _clean_inline_text(_get_attr(row, "property_name", ""), max_len=120),
        _clean_inline_text(_get_attr(row, "address", ""), max_len=120),
        _clean_inline_text(_format_access_summary(row), max_len=120),
        _fmt_number(_get_attr(row, "price_man", None), decimals=0),
        _fmt_number(_get_attr(row, "predicted_price_man", None), decimals=0),
        _fmt_number(_get_attr(row, "p10_discount_pct", None), decimals=1),
        _fmt_number(_get_attr(row, "sekisan_price_man", None), decimals=0),
        _fmt_number(_get_attr(row, "expected_net_yield_pct", None), decimals=2),
        _fmt_number(_get_attr(row, "dscr", None), decimals=2),
        str(_get_attr(row, "investment_rating", "") or "").strip(),
        str(_get_attr(row, "page_url", "") or "").strip(),
        build_spec_and_notes_digest(row),
        "",
        "",
        "",
        "",
        "",
        "",
        "",
        "PENDING",
    ]


def _row_sort_score(row: Any) -> float:
    p10 = _to_float_or_none(_get_attr(row, "p10_discount_pct", None)) or 0.0
    net_y = _to_float_or_none(_get_attr(row, "expected_net_yield_pct", None)) or 0.0
    total = _to_float_or_none(_get_attr(row, "total_investment_score", None)) or 0.0
    return p10 * 2.0 + net_y * 2.0 + total * 0.5


def _is_stage2_completed(row: Any) -> int:
    if bool(_get_attr(row, "_stage2_completed", False)) or bool(
        _get_attr(row, "is_stage2_completed", False)
    ):
        return 1
    return 1 if str(_get_attr(row, "analysis_status", "") or "").strip().lower() == "completed" else 0


def _row_sort_key(row: Any) -> tuple[int, float]:
    return (_is_stage2_completed(row), _row_sort_score(row))


def _partition_pickup_candidates(
    rows: list[Any],
    seen: set[int],
) -> tuple[list[Any], dict[str, list[Any]], list[Any]]:
    slack_rows: list[Any] = []
    site_by_track: dict[str, list[Any]] = defaultdict(list)
    fallback_stage1_rows: list[Any] = []

    for row in rows:
        eid = _to_int_or_none(_get_attr(row, "evaluation_id", None))
        if eid is None or eid in seen:
            continue
        if bool(_get_attr(row, "is_slack_notified", False)):
            slack_rows.append(row)
        elif bool(_get_attr(row, "is_site_pickup", False)) or bool(
            str(_get_attr(row, "primary_pickup_track", "") or "").strip()
        ):
            track = str(_get_attr(row, "primary_pickup_track", "") or "other").strip() or "other"
            site_by_track[track].append(row)
        else:
            fallback_stage1_rows.append(row)

    slack_rows.sort(key=_row_sort_key, reverse=True)
    for track_rows in site_by_track.values():
        track_rows.sort(key=_row_sort_key, reverse=True)
    fallback_stage1_rows.sort(key=_row_sort_key, reverse=True)
    return slack_rows, site_by_track, fallback_stage1_rows


def _pop_next_unseen(bucket: list[Any], cursor: int, seen: set[int]) -> tuple[Any | None, int]:
    while cursor < len(bucket):
        cand = bucket[cursor]
        cursor += 1
        eid = _to_int_or_none(_get_attr(cand, "evaluation_id", None))
        if eid is not None and eid not in seen:
            seen.add(eid)
            return cand, cursor
    return None, cursor


def _pick_site_round_robin(
    site_by_track: dict[str, list[Any]],
    seen: set[int],
    site_limit: int,
) -> list[Any]:
    picked: list[Any] = []
    track_keys = sorted(site_by_track.keys())
    cursors = dict.fromkeys(track_keys, 0)
    limit = max(0, site_limit)

    while len(picked) < limit and track_keys:
        progressed = False
        for k in track_keys:
            if len(picked) >= limit:
                break
            cand, cursors[k] = _pop_next_unseen(site_by_track[k], cursors[k], seen)
            if cand is not None:
                picked.append(cand)
                progressed = True
        if not progressed:
            break
    return picked


def _append_unseen_rows(
    selected: list[Any],
    candidates: list[Any],
    seen: set[int],
    limit: int,
) -> None:
    remaining = max(0, limit)
    for row in candidates:
        if remaining <= 0:
            break
        eid = _to_int_or_none(_get_attr(row, "evaluation_id", None))
        if eid is not None and eid not in seen:
            seen.add(eid)
            selected.append(row)
            remaining -= 1


def select_pickup_rows_for_export(
    rows: list[Any],
    *,
    existing_eval_ids: set[int] | None = None,
    slack_limit: int = 10,
    site_limit: int = 15,
    total_limit: int | None = None,
) -> list[Any]:
    """
    未エクスポートのピックアップ物件から、Slack 通知済みを優先しつつ
    サイトピックアップ上位をトラック別ラウンドロビンでバランス選抜する。
    合計件数が上限（既定 slack_limit + site_limit）未満の場合は純粋 Stage 1 通過候補で補完する。
    """
    seen: set[int] = set(existing_eval_ids or ())
    slack_rows, site_by_track, fallback_stage1_rows = _partition_pickup_candidates(rows, seen)

    selected: list[Any] = []
    _append_unseen_rows(selected, slack_rows[: max(0, slack_limit)], seen, slack_limit)

    site_picked = _pick_site_round_robin(site_by_track, seen, site_limit)
    selected.extend(site_picked)
    max_total = (
        total_limit
        if total_limit is not None
        else max(0, slack_limit) + max(0, site_limit)
    )
    if fallback_stage1_rows and len(selected) < max_total:
        _append_unseen_rows(selected, fallback_stage1_rows, seen, max_total - len(selected))
    return selected


def _normalize_reason_tags(raw: str) -> list[str]:
    if not raw:
        return []
    tokens = [t.strip().lower().replace(" ", "_") for t in raw.replace("、", ",").split(",")]
    result: list[str] = []
    for token in tokens:
        if token and token not in result:
            result.append(token)
    return result


def _read_cell(row: list[Any], col_idx: dict[str, int], col_name: str) -> str:
    idx = col_idx.get(col_name)
    if idx is None or idx >= len(row):
        return ""
    val = row[idx]
    return "" if val is None else str(val).strip()


def _parse_single_feedback_row(
    row: list[Any],
    row_num: int,
    col_idx: dict[str, int],
    *,
    skip_imported: bool,
) -> tuple[TeacherFeedbackRecord | None, str | None]:
    verdict = _read_cell(row, col_idx, "teacher_verdict").upper()
    if not verdict:
        return None, None

    sync_status = _read_cell(row, col_idx, "sync_status").upper() or "PENDING"
    if skip_imported and sync_status in IMPORTED_SYNC_STATUSES:
        return None, None

    eval_id = _to_int_or_none(_read_cell(row, col_idx, "evaluation_id"))
    if eval_id is None:
        return None, f"Row {row_num}: invalid evaluation_id"

    if verdict not in ALLOWED_VERDICTS:
        return None, f"Row {row_num} (eval={eval_id}): unsupported teacher_verdict={verdict!r}"

    raw_layer = _read_cell(row, col_idx, "failure_layer").upper()
    failure_layer = raw_layer or ("NONE" if verdict in PASSING_VERDICTS else "QUALITATIVE_RISK")
    if failure_layer not in ALLOWED_FAILURE_LAYERS:
        return None, f"Row {row_num} (eval={eval_id}): unsupported failure_layer={failure_layer!r}"

    warning: str | None = None
    score = _to_int_or_none(_read_cell(row, col_idx, "teacher_score"))
    if score is not None and not (0 <= score <= 100):
        warning = f"Row {row_num} (eval={eval_id}): teacher_score out of range ({score})"
        score = max(0, min(100, score))

    record = TeacherFeedbackRecord(
        exported_date=_read_cell(row, col_idx, "exported_date"),
        evaluation_id=eval_id,
        pickup_source=_read_cell(row, col_idx, "pickup_source") or "unknown",
        primary_track=_read_cell(row, col_idx, "primary_track") or "unknown",
        property_type=_read_cell(row, col_idx, "property_type") or "unknown",
        property_name=_read_cell(row, col_idx, "property_name"),
        address=_read_cell(row, col_idx, "address"),
        asking_price_man=_to_float_or_none(_read_cell(row, col_idx, "asking_price_man")),
        ml_predicted_price_man=_to_float_or_none(_read_cell(row, col_idx, "ml_predicted_price_man")),
        p10_discount_pct=_to_float_or_none(_read_cell(row, col_idx, "p10_discount_pct")),
        property_url=_read_cell(row, col_idx, "property_url"),
        teacher_verdict=verdict,
        teacher_score=score,
        teacher_fair_price_man=_to_float_or_none(_read_cell(row, col_idx, "teacher_fair_price_man")),
        failure_layer=failure_layer,
        reason_tags=_normalize_reason_tags(_read_cell(row, col_idx, "reason_tags")),
        teacher_summary=_read_cell(row, col_idx, "teacher_summary"),
        suggested_rule=_read_cell(row, col_idx, "suggested_rule"),
        sync_status=sync_status if sync_status in ALLOWED_SYNC_STATUSES else "PENDING",
        sheet_row_number=row_num,
    )
    return record, warning


def parse_teacher_feedback_rows(
    raw_rows: list[list[Any]],
    *,
    skip_imported: bool = True,
) -> tuple[list[TeacherFeedbackRecord], list[str]]:
    """
    スプレッドシート/CSV/TSV の 2 次元配列から教師記入済み行をバリデーション・正規化する。
    戻り値: (有効レコード一覧, 警告メッセージ一覧)
    """
    if not raw_rows:
        return [], []

    header = [str(c).strip() for c in raw_rows[0]]
    col_idx = {name: i for i, name in enumerate(header)}
    records: list[TeacherFeedbackRecord] = []
    warnings: list[str] = []

    for row_num, row in enumerate(raw_rows[1:], start=2):
        rec, warn = _parse_single_feedback_row(row, row_num, col_idx, skip_imported=skip_imported)
        if warn:
            warnings.append(warn)
        if rec is not None:
            records.append(rec)

    return records, warnings


def _summarize_group(records: list[TeacherFeedbackRecord]) -> dict[str, Any]:
    total = len(records)
    passed = sum(1 for r in records if r.teacher_verdict in PASSING_VERDICTS)
    scores = [r.teacher_score for r in records if r.teacher_score is not None]
    return {
        "count": total,
        "pass_count": passed,
        "pass_rate_pct": round(passed / total * 100.0, 1) if total > 0 else 0.0,
        "avg_score": round(sum(scores) / len(scores), 1) if scores else None,
    }


def _build_action_proposals(
    layer_counts: Counter[str],
    layer_rules: dict[str, list[str]],
    total: int,
) -> list[dict[str, Any]]:
    proposals: list[dict[str, Any]] = []
    for layer, count in layer_counts.most_common():
        if layer == "NONE" or count <= 0:
            continue
        sample_rules = list(dict.fromkeys(layer_rules.get(layer, [])))[:5]
        proposals.append(
            {
                "failure_layer": layer,
                "count": count,
                "share_pct": round(count / total * 100.0, 1) if total > 0 else 0.0,
                "remediation_hint": LAYER_REMEDIATION_HINTS.get(layer, ""),
                "sample_suggested_rules": sample_rules,
            }
        )
    return proposals


def summarize_teacher_feedback(records: list[TeacherFeedbackRecord]) -> dict[str, Any]:
    """教師フィードバックレコード群を集計し、4層別の改善アクション提案を生成する。"""
    verdict_counts = Counter(r.teacher_verdict for r in records)
    layer_counts = Counter(r.failure_layer for r in records)
    tag_counts = Counter(tag for r in records for tag in r.reason_tags)

    by_source_map: dict[str, list[TeacherFeedbackRecord]] = defaultdict(list)
    by_lane_map: dict[str, list[TeacherFeedbackRecord]] = defaultdict(list)
    by_track_map: dict[str, list[TeacherFeedbackRecord]] = defaultdict(list)
    layer_rules: dict[str, list[str]] = defaultdict(list)
    ml_overestimate_ratios: list[float] = []

    for rec in records:
        by_source_map[rec.pickup_source].append(rec)
        by_lane_map[classify_teacher_lane(rec.pickup_source)].append(rec)
        by_track_map[rec.primary_track].append(rec)
        if rec.failure_layer != "NONE" and rec.suggested_rule:
            layer_rules[rec.failure_layer].append(rec.suggested_rule)
        if rec.ml_predicted_price_man and rec.teacher_fair_price_man and rec.teacher_fair_price_man > 0:
            ml_overestimate_ratios.append(rec.ml_predicted_price_man / rec.teacher_fair_price_man)

    total = len(records)
    pass_count = verdict_counts["BUY"] + verdict_counts["WATCH"]
    scores = [r.teacher_score for r in records if r.teacher_score is not None]
    action_proposals = _build_action_proposals(layer_counts, layer_rules, total)

    return {
        "total_reviewed": total,
        "pass_count": pass_count,
        "pass_rate_pct": round(pass_count / total * 100.0, 1) if total > 0 else 0.0,
        "avg_score": round(sum(scores) / len(scores), 1) if scores else None,
        "avg_ml_to_teacher_price_ratio": (
            round(sum(ml_overestimate_ratios) / len(ml_overestimate_ratios), 3)
            if ml_overestimate_ratios
            else None
        ),
        "verdict_counts": {k: verdict_counts.get(k, 0) for k in ("BUY", "WATCH", "PASS", "REJECT")},
        "failure_layer_counts": {
            k: layer_counts.get(k, 0)
            for k in ("PARSER", "FILTER", "ML_OVERESTIMATE", "QUALITATIVE_RISK", "NONE")
        },
        "top_reason_tags": tag_counts.most_common(15),
        "by_lane": {k: _summarize_group(v) for k, v in sorted(by_lane_map.items())},
        "by_source": {k: _summarize_group(v) for k, v in sorted(by_source_map.items())},
        "by_track": {k: _summarize_group(v) for k, v in sorted(by_track_map.items())},
        "action_proposals": action_proposals,
    }


def render_feedback_markdown_report(summary: dict[str, Any]) -> str:
    """集計サマリーを人間・エージェント双方が即アクションできる Markdown レポートへ整形する。"""
    lines = [
        "# ブラウザ Gemini 教師フィードバック集計レポート",
        "",
        "## 1. 全体 KPI",
        f"- 総レビュー件数: **{summary['total_reviewed']} 件**",
        f"- 教師合格率 (BUY + WATCH): **{summary['pass_rate_pct']}%** ({summary['pass_count']} 件)",
        f"- 平均教師スコア: **{summary['avg_score']}**" if summary["avg_score"] is not None else "- 平均教師スコア: N/A",
        (
            f"- 内訳: BUY={summary['verdict_counts']['BUY']}, WATCH={summary['verdict_counts']['WATCH']}, "
            f"PASS={summary['verdict_counts']['PASS']}, REJECT={summary['verdict_counts']['REJECT']}"
        ),
    ]
    if summary.get("avg_ml_to_teacher_price_ratio") is not None:
        lines.append(
            f"- ML予測価格 / 教師妥当価格 の平均倍率: **{summary['avg_ml_to_teacher_price_ratio']}x**"
        )

    lines.extend(["", "## 1.5 レーン別 KPI (A: 本番監査 / B: ニアミス / C: ランダム)"])
    for lane, stat in summary.get("by_lane", {}).items():
        lines.append(f"- `{lane}`: {stat['count']} 件 / 合格率 {stat['pass_rate_pct']}%")

    lines.extend(["", "## 2. 抽出元別 (pickup_source)"])
    for src, stat in summary.get("by_source", {}).items():
        lines.append(f"- `{src}`: {stat['count']} 件 / 合格率 {stat['pass_rate_pct']}%")

    lines.extend(["", "## 3. 頻出 NG / 評価タグ (Top 10)"])
    for tag, cnt in summary.get("top_reason_tags", [])[:10]:
        lines.append(f"- `{tag}`: {cnt} 件")

    lines.extend(["", "## 4. 原因レイヤー別 改善アクション提案"])
    if not summary.get("action_proposals"):
        lines.append("- 改善が必要な NG フィードバックはまだありません。")
    else:
        for prop in summary["action_proposals"]:
            lines.append(
                f"### {prop['failure_layer']} ({prop['count']} 件 / {prop['share_pct']}%)"
            )
            lines.append(f"- 方針: {prop['remediation_hint']}")
            for rule in prop.get("sample_suggested_rules", []):
                lines.append(f"  - 教師提案ルール: {rule}")

    return "\n".join(lines) + "\n"


def _detect_delimiter(path: Path) -> str:
    return "\t" if path.suffix.lower() == ".tsv" else ","


def write_rows_to_delimited_file(path: str | Path, rows: list[list[Any]]) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    delimiter = _detect_delimiter(target)
    with target.open("w", encoding="utf-8-sig", newline="") as fp:
        writer = csv.writer(fp, delimiter=delimiter)
        writer.writerows(rows)
    return target


def read_rows_from_delimited_file(path: str | Path) -> list[list[str]]:
    target = Path(path)
    delimiter = _detect_delimiter(target)
    with target.open("r", encoding="utf-8-sig", newline="") as fp:
        return list(csv.reader(fp, delimiter=delimiter))


class GoogleSheetsClient:
    """追加依存なしの Pure-Python Google Sheets API v4 軽量クライアント。"""

    def __init__(self, spreadsheet_id: str, credentials: Any | None = None) -> None:
        self.spreadsheet_id = spreadsheet_id.strip()
        self._credentials = credentials

    def _get_access_token(self) -> str:
        import google.auth
        from google.auth.transport.requests import Request

        creds = self._credentials
        if creds is None:
            creds, _ = google.auth.default(scopes=SHEETS_SCOPES)
            self._credentials = creds
        if not creds.valid or creds.expired:
            creds.refresh(Request())
        return str(creds.token)

    _RETRYABLE_HTTP_CODES: frozenset[int] = frozenset({429, 500, 502, 503, 504})

    def _is_retryable_request_error(self, exc: Exception) -> bool:
        if isinstance(exc, urllib.error.HTTPError):
            return exc.code in self._RETRYABLE_HTTP_CODES
        return isinstance(exc, urllib.error.URLError)

    def _request_json(self, method: str, url: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        max_attempts = 4
        for attempt in range(max_attempts):
            token = self._get_access_token()
            headers = {
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json; charset=utf-8",
            }
            req = urllib.request.Request(url, data=data, headers=headers, method=method)
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.URLError as exc:
                if not self._is_retryable_request_error(exc) or attempt == max_attempts - 1:
                    raise
                wait_sec = 1.0 * (2**attempt)
                logger.warning(
                    "Google Sheets API transient error (attempt %d/%d): %s; retrying in %.1fs",
                    attempt + 1,
                    max_attempts,
                    exc,
                    wait_sec,
                )
                time.sleep(wait_sec)
        raise RuntimeError("Google Sheets API retry loop exited unexpectedly")

    def read_values(self, range_a1: str, *, value_render_option: str | None = None) -> list[list[Any]]:
        encoded = urllib.parse.quote(range_a1, safe="!:'")
        url = f"{SHEETS_API_BASE_URL}/{self.spreadsheet_id}/values/{encoded}"
        if value_render_option:
            url = f"{url}?valueRenderOption={urllib.parse.quote(value_render_option)}"
        payload = self._request_json("GET", url)
        return list(payload.get("values") or [])

    def append_values(self, range_a1: str, rows: list[list[Any]]) -> dict[str, Any]:
        if not rows:
            return {"updatedRows": 0}
        encoded = urllib.parse.quote(range_a1, safe="!:'")
        url = (
            f"{SHEETS_API_BASE_URL}/{self.spreadsheet_id}/values/{encoded}:append"
            "?valueInputOption=USER_ENTERED&insertDataOption=INSERT_ROWS"
        )
        return self._request_json("POST", url, {"values": rows})

    def batch_update_sync_status(
        self,
        row_numbers: list[int],
        *,
        status: str = "IMPORTED",
        sheet_name: str = REVIEW_QUEUE_SHEET_NAME,
    ) -> dict[str, Any]:
        if not row_numbers:
            return {"totalUpdatedCells": 0}
        url = f"{SHEETS_API_BASE_URL}/{self.spreadsheet_id}/values:batchUpdate"
        data = [
            {
                "range": f"{sheet_name}!{_SYNC_STATUS_COL_LETTER}{row_num}",
                "values": [[status]],
            }
            for row_num in row_numbers
        ]
        return self._request_json("POST", url, {"valueInputOption": "RAW", "data": data})

    def get_spreadsheet_metadata(self, fields: str = "properties.title,sheets.properties") -> dict[str, Any]:
        """スプレッドシートのメタデータ（タブ名・sheetId・行数/列数）を取得する。"""
        encoded = urllib.parse.quote(fields, safe=",().")
        url = f"{SHEETS_API_BASE_URL}/{self.spreadsheet_id}?fields={encoded}"
        return self._request_json("GET", url)

    def ensure_sheet_tab(
        self,
        sheet_name: str,
        *,
        min_rows: int = 1000,
        min_cols: int = 34,
    ) -> int:
        """タブ未存在時は新規作成し、グリッドサイズ不足時は拡張して sheetId を返す。"""
        meta = self.get_spreadsheet_metadata()
        for sheet in meta.get("sheets") or []:
            props = sheet.get("properties") or {}
            if props.get("title") != sheet_name:
                continue
            sheet_id = int(props["sheetId"])
            grid = props.get("gridProperties") or {}
            cur_rows = int(grid.get("rowCount") or 0)
            cur_cols = int(grid.get("columnCount") or 0)
            if cur_rows < min_rows or cur_cols < min_cols:
                req = {
                    "updateSheetProperties": {
                        "properties": {
                            "sheetId": sheet_id,
                            "gridProperties": {
                                "rowCount": max(cur_rows, min_rows),
                                "columnCount": max(cur_cols, min_cols),
                            },
                        },
                        "fields": "gridProperties(rowCount,columnCount)",
                    }
                }
                self._request_json("POST", f"{SHEETS_API_BASE_URL}/{self.spreadsheet_id}:batchUpdate", {"requests": [req]})
            return sheet_id

        add_req = {
            "addSheet": {
                "properties": {
                    "title": sheet_name,
                    "gridProperties": {"rowCount": min_rows, "columnCount": min_cols},
                }
            }
        }
        resp = self._request_json(
            "POST", f"{SHEETS_API_BASE_URL}/{self.spreadsheet_id}:batchUpdate", {"requests": [add_req]}
        )
        replies = resp.get("replies") or [{}]
        return int((replies[0].get("addSheet") or {}).get("properties", {}).get("sheetId", 0))

    def batch_update_ranges(
        self,
        updates: list[tuple[str, list[list[Any]]]],
        *,
        value_input_option: str = "USER_ENTERED",
        chunk_size: int = 500,
    ) -> dict[str, Any]:
        """複数レンジの値を 500 件チャンク単位で batchUpdate する。"""
        if not updates:
            return {"totalUpdatedCells": 0}
        total_cells = 0
        url = f"{SHEETS_API_BASE_URL}/{self.spreadsheet_id}/values:batchUpdate"
        step = max(1, int(chunk_size))
        for start in range(0, len(updates), step):
            chunk = updates[start : start + step]
            data = [{"range": rng, "values": vals} for rng, vals in chunk]
            resp = self._request_json("POST", url, {"valueInputOption": value_input_option, "data": data})
            total_cells += int(resp.get("totalUpdatedCells") or 0)
        return {"totalUpdatedCells": total_cells}

