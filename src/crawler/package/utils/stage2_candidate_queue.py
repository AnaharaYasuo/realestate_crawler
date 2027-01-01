"""Stage 2 画像取得・解析対象の GCS JSON 候補キュー管理モジュール (Issue #2846)。

property_evaluation テーブル（約 57 万行）への毎回の全件検索を回避するため、
Stage 1 通過物件および通常サンプル物件の evaluation_id リストを GCS JSON へ保存・読込する。
"""

from __future__ import annotations

import datetime
import json
import logging
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_STAGE2_CANDIDATE_QUEUE_KEY = "monitoring/stage2_candidate_queue.json"
_VALID_SCOPES: tuple[str, ...] = ("local", "cloud")


def _normalize_id_list(raw: Any) -> list[int]:
    """任意のシーケンスから重複を除いた正の整数 ID リストを順序維持で返す。"""
    if not isinstance(raw, list):
        return []
    seen: set[int] = set()
    out: list[int] = []
    for item in raw:
        try:
            val = int(item)
        except (TypeError, ValueError):
            continue
        if val > 0 and val not in seen:
            seen.add(val)
            out.append(val)
    return out


def build_candidate_queue_payload(
    stage1_ids_by_scope: dict[str, list[int]],
    normal_sample_ids_by_scope: dict[str, list[int]] | None = None,
    *,
    source: str = "per_company_backfill",
) -> dict[str, Any]:
    """GCS 保存用の候補キュー JSON ペイロードを構築する。"""
    normal_map = normal_sample_ids_by_scope or {}
    payload: dict[str, Any] = {
        "generated_at": datetime.datetime.now(datetime.UTC).isoformat(),
        "source": str(source or "unknown").strip(),
    }
    for scope in _VALID_SCOPES:
        stage1_ids = _normalize_id_list(stage1_ids_by_scope.get(scope, []))
        stage1_set = set(stage1_ids)
        normal_ids = [
            eid for eid in _normalize_id_list(normal_map.get(scope, [])) if eid not in stage1_set
        ]
        payload[scope] = {
            "stage1_ids": stage1_ids,
            "normal_sample_ids": normal_ids,
        }
    return payload


def save_candidate_queue(
    storage: Any,
    payload: dict[str, Any],
    *,
    gcs_key: str = DEFAULT_STAGE2_CANDIDATE_QUEUE_KEY,
) -> bool:
    """候補キュー JSON を GCS (または互換ストレージ) へアップロードする。"""
    serialized = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    return bool(storage.upload_bytes(serialized, gcs_key, content_type="application/json"))


def load_candidate_queue(
    storage: Any,
    *,
    gcs_key: str = DEFAULT_STAGE2_CANDIDATE_QUEUE_KEY,
) -> dict[str, Any] | None:
    """候補キュー JSON を GCS (または互換ストレージ) から読み込む。未存在・破損時は None。"""
    try:
        raw = storage.download_bytes(gcs_key)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed to download candidate queue (%s): %s", gcs_key, exc)
        return None
    if not raw:
        return None
    try:
        parsed = json.loads(raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else str(raw))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        logger.warning("Failed to parse candidate queue JSON (%s): %s", gcs_key, exc)
        return None
    return parsed if isinstance(parsed, dict) else None


def _append_unique_ids(target: list[int], seen: set[int], raw: Any, *, blocked: set[int] | None = None) -> None:
    for eid in _normalize_id_list(raw):
        if eid in seen or (blocked is not None and eid in blocked):
            continue
        seen.add(eid)
        target.append(eid)


def extract_scope_ids(
    queue_payload: dict[str, Any],
    site_scope: str,
    *,
    stage1_limit: int,
    normal_sample_limit: int,
) -> tuple[list[int], list[int]]:
    """候補キューから指定 site_scope (local / cloud / all) の ID リストを取り出す。"""
    scope = str(site_scope or "all").strip().lower()
    scopes = _VALID_SCOPES if scope == "all" else (scope,)
    stage1_ids: list[int] = []
    normal_ids: list[int] = []
    seen_stage1: set[int] = set()
    seen_normal: set[int] = set()
    for sc in scopes:
        bucket = queue_payload.get(sc)
        if not isinstance(bucket, dict):
            continue
        _append_unique_ids(stage1_ids, seen_stage1, bucket.get("stage1_ids", []))
        _append_unique_ids(normal_ids, seen_normal, bucket.get("normal_sample_ids", []), blocked=seen_stage1)
    capped_stage1 = stage1_ids[: max(0, int(stage1_limit))]
    capped_normal = normal_ids[: max(0, int(normal_sample_limit))]
    return capped_stage1, capped_normal
