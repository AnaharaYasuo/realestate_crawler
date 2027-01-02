"""
Stage 2 画像取得（クラウド可能サイト）＋無料枠優先解析＋Gemini Batch API (50% OFF) 統一実行 CLI (Issue #2812)。

使用例:
  # Google Cloud Run Job 日次スケジュール（全自動: 前回Batch回収 -> クラウド画像取得 -> 無料枠優先 -> 溢れ分Batch投入）
  python src/crawler/scripts/ops/run_stage2_image_batch.py --mode pipeline --site-scope cloud

  # 個別ステップ実行
  python src/crawler/scripts/ops/run_stage2_image_batch.py --mode collect
  python src/crawler/scripts/ops/run_stage2_image_batch.py --mode free-tier --free-tier-daily-limit 850
  python src/crawler/scripts/ops/run_stage2_image_batch.py --mode submit --batch-limit 1000
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from typing import Any

_cur = os.path.abspath(__file__)
while True:
    _parent = os.path.dirname(_cur)
    if _parent == _cur:
        break
    if os.path.exists(os.path.join(_parent, "setup_env.py")):
        if _parent not in sys.path:
            sys.path.insert(0, _parent)
        import setup_env  # noqa: F401
        break
    _cur = _parent

from django.db.models import Exists, OuterRef
from package.ml.evaluation.stage2_inference import (
    resolve_land_area_m2_for_evaluation,
    run_second_stage_prediction_for_evaluations,
)
from package.models.evaluation import PropertyEvaluation, PropertyImage
from package.utils.batch_image_pipeline import (
    BATCH_STATE_GCS_KEY,
    DEFAULT_BATCH_MODEL,
    DEFAULT_FREE_TIER_DAILY_LIMIT,
    DEFAULT_FREE_TIER_MIN_INTERVAL_SEC,
    DEFAULT_FREE_TIER_MODEL,
    DEFAULT_MAX_IMAGES_PER_PROPERTY,
    apply_stage2_combined_result,
    build_batch_request_entry,
    build_gcs_uri,
    parse_batch_output_jsonl,
    run_free_tier_stage2_analysis,
    submit_gemini_batch_job,
)
from package.utils.cloud_proxysql_ready import ensure_cloud_proxysql_ready
from package.utils.stage2_candidate_queue import DEFAULT_STAGE2_CANDIDATE_QUEUE_KEY
from package.utils.storage import get_image_storage_manager, get_storage_manager
from scripts.ops.fetch_stage2_property_images import (
    DEFAULT_NORMAL_SAMPLE_LIMIT,
    DEFAULT_STAGE1_LIMIT,
    fetch_and_store_images_for_evaluation,
    resolve_target_evaluations_with_queue,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
logger = logging.getLogger(__name__)

_COMPLETED_JOB_STATES: frozenset[str] = frozenset({"JOB_STATE_SUCCEEDED", "SUCCEEDED"})
_FAILED_JOB_STATES: frozenset[str] = frozenset(
    {
        "JOB_STATE_FAILED",
        "JOB_STATE_CANCELLED",
        "JOB_STATE_EXPIRED",
        "FAILED",
        "CANCELLED",
        "EXPIRED",
    }
)


def _get_image_storage_path(img: Any) -> str:
    return str(getattr(img, "local_path", "") or getattr(img, "storage_path", "") or "").strip()


def _load_pending_evaluations_with_images(
    limit: int,
    *,
    exclude_eval_ids: set[int] | None = None,
) -> list[tuple[PropertyEvaluation, list[PropertyImage]]]:
    """GCS 保存済み画像を持つ未完了 PropertyEvaluation 一覧を Exists サブクエリで取得する。"""
    saved_image_exists = PropertyImage.objects.filter(evaluation_id=OuterRef("pk")).exclude(
        local_path=""
    )
    qs = (
        PropertyEvaluation.objects.filter(
            is_published=True,
            is_anomaly=False,
            duplicate_of__isnull=True,
            analysis_status="pending",
        )
        .annotate(_has_saved_image=Exists(saved_image_exists))
        .filter(_has_saved_image=True)
    )
    if exclude_eval_ids:
        qs = qs.exclude(id__in=exclude_eval_ids)
    evals = list(qs.order_by("-is_first_stage_passed", "-p10_discount_pct", "-id")[:limit])
    result: list[tuple[PropertyEvaluation, list[PropertyImage]]] = []
    for ev in evals:
        imgs = list(
            PropertyImage.objects.filter(evaluation_id=ev.id)
            .exclude(local_path="")
            .order_by("id")[:DEFAULT_MAX_IMAGES_PER_PROPERTY]
        )
        if imgs:
            result.append((ev, imgs))
    return result


def _download_images_bytes(image_storage: Any, images: list[PropertyImage]) -> list[bytes]:
    out: list[bytes] = []
    for img in images:
        path = _get_image_storage_path(img)
        raw = image_storage.download_bytes(path) if path else b""
        out.append(raw or b"")
    return out


def _resolve_property_map_for_evals(evals: list[PropertyEvaluation]) -> dict[str, Any]:
    if not evals:
        return {}
    try:
        from scripts.ops.send_recommendations import batch_resolve_properties

        return batch_resolve_properties(evals)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed to batch resolve property records for Stage 2 land_area_m2: %s", exc)
        return {}


def _sync_updated_evals_to_viewer_active(eval_ids: list[int]) -> int:
    if not eval_ids:
        return 0
    try:
        from package.ml.viewer_active_sync import sync_evaluations_to_viewer_active

        synced = sync_evaluations_to_viewer_active(eval_ids)
        logger.info("Stage 2 ViewerActiveProperty sync updated %d / %d rows.", synced, len(eval_ids))
        return synced
    except Exception as exc:  # noqa: BLE001
        logger.warning("Stage 2 ViewerActiveProperty sync skipped due to error: %s", exc)
        return 0


def _apply_results_to_db(
    texts_by_eval_id: dict[int, str],
    *,
    image_storage: Any,
    model_name: str,
    property_map: dict[str, Any] | None = None,
    stage2_predictor_fn: Any = None,
    bytes_by_eval_id: dict[int, list[bytes]] | None = None,
) -> int:
    eval_objs = list(PropertyEvaluation.objects.filter(id__in=list(texts_by_eval_id.keys())))
    if not eval_objs:
        return 0
    eval_by_id = {ev.id: ev for ev in eval_objs}
    resolved_props = property_map if property_map is not None else _resolve_property_map_for_evals(eval_objs)

    applied_eval_ids: list[int] = []
    stage2_pairs: list[tuple[PropertyEvaluation, Any]] = []
    for eval_id, resp_text in texts_by_eval_id.items():
        ev = eval_by_id.get(eval_id)
        if ev is None:
            continue
        imgs = list(
            PropertyImage.objects.filter(evaluation_id=ev.id)
            .exclude(local_path="")
            .order_by("id")[:DEFAULT_MAX_IMAGES_PER_PROPERTY]
        )
        if not imgs:
            continue
        prop_obj = resolved_props.get(ev.property_url)
        land_area_m2 = resolve_land_area_m2_for_evaluation(ev, prop_obj)
        cached_bytes = bytes_by_eval_id.get(eval_id) if bytes_by_eval_id else None
        img_bytes = cached_bytes if cached_bytes is not None else _download_images_bytes(image_storage, imgs)
        res = apply_stage2_combined_result(
            ev,
            imgs,
            resp_text,
            image_bytes_list=img_bytes,
            land_area_m2=land_area_m2,
            model_name=model_name,
        )
        if res.get("analysis_status") != "completed":
            continue
        if prop_obj is not None:
            stage2_pairs.append((ev, prop_obj))
        applied_eval_ids.append(int(ev.id))

    if stage2_pairs:
        pred_updated = run_second_stage_prediction_for_evaluations(
            stage2_pairs,
            predictor_fn=stage2_predictor_fn,
            save=True,
        )
        logger.info("Stage 2 ML prediction updated %d / %d properties after image analysis.", pred_updated, len(stage2_pairs))
    if applied_eval_ids:
        _sync_updated_evals_to_viewer_active(applied_eval_ids)
    return len(applied_eval_ids)


def _load_inflight_batch_state(artifact_storage: Any) -> tuple[bool, set[int]]:
    raw_state = artifact_storage.download_bytes(BATCH_STATE_GCS_KEY)
    if not raw_state:
        return False, set()
    try:
        state = json.loads(raw_state.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return False, set()
    if str(state.get("status") or "").upper() != "SUBMITTED":
        return False, set()
    if not str(state.get("job_name") or "").strip():
        return False, set()
    raw_ids = state.get("submitted_eval_ids") or []
    submitted_ids = {int(eid) for eid in raw_ids if str(eid).isdigit()}
    return True, submitted_ids


def run_collect_step(*, artifact_storage: Any, image_storage: Any, dry_run: bool = False) -> int:
    """前回の Gemini Batch API ジョブが完了していれば結果を回収し DB へ反映する。"""
    raw_state = artifact_storage.download_bytes(BATCH_STATE_GCS_KEY)
    if not raw_state:
        logger.info("No pending Stage 2 batch state found in GCS.")
        return 0
    state = json.loads(raw_state.decode("utf-8"))
    job_name = str(state.get("job_name") or "").strip()
    if not job_name or state.get("status") in ("COLLECTED", "FAILED"):
        logger.info("Stage 2 batch state already terminal or empty (job=%s, status=%s).", job_name, state.get("status"))
        return 0

    from google import genai

    api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    if not api_key:
        logger.warning("GEMINI_API_KEY not set; skipping batch collect.")
        return 0

    client = genai.Client(api_key=api_key)
    job = client.batches.get(name=job_name)
    job_state = str(getattr(job, "state", "") or "").upper()
    if any(failed in job_state for failed in _FAILED_JOB_STATES):
        state["status"] = "FAILED"
        state["error"] = str(getattr(job, "error", "") or job_state)[:500]
        artifact_storage.upload_bytes(
            json.dumps(state, ensure_ascii=False, indent=2).encode("utf-8"),
            BATCH_STATE_GCS_KEY,
            content_type="application/json",
        )
        logger.warning("Batch job %s reached terminal failure state (%s).", job_name, job_state)
        return 0
    if not any(done in job_state for done in _COMPLETED_JOB_STATES):
        logger.info("Batch job %s is not finished yet (state=%s).", job_name, job_state)
        return 0

    dest = getattr(job, "dest", None)
    result_file = getattr(dest, "file_name", None) if dest is not None else None
    if not result_file:
        logger.warning("Batch job %s succeeded but has no dest.file_name.", job_name)
        return 0

    raw_output = client.files.download(file=result_file)
    lines = raw_output.decode("utf-8", errors="replace").splitlines() if isinstance(raw_output, bytes) else str(raw_output).splitlines()
    parsed = parse_batch_output_jsonl(lines)
    if dry_run:
        logger.info("[dry-run] Would apply %d batch results from %s", len(parsed), job_name)
        return len(parsed)

    applied = _apply_results_to_db(
        parsed,
        image_storage=image_storage,
        model_name=str(state.get("model") or DEFAULT_BATCH_MODEL),
    )
    state["status"] = "COLLECTED"
    state["applied_count"] = applied
    artifact_storage.upload_bytes(
        json.dumps(state, ensure_ascii=False, indent=2).encode("utf-8"),
        BATCH_STATE_GCS_KEY,
        content_type="application/json",
    )
    logger.info("Collected and applied %d properties from batch job %s.", applied, job_name)
    return applied


def run_fetch_step(
    args: argparse.Namespace,
    *,
    artifact_storage: Any = None,
    image_storage: Any,
) -> int:
    targets = resolve_target_evaluations_with_queue(
        site_scope=args.site_scope,
        stage1_limit=args.fetch_limit,
        normal_sample_limit=args.normal_sample_limit,
        use_queue=bool(getattr(args, "use_queue", True)),
        storage=artifact_storage,
        queue_gcs_key=str(getattr(args, "queue_gcs_key", DEFAULT_STAGE2_CANDIDATE_QUEUE_KEY)),
    )
    saved_images = 0
    for ev in targets:
        saved_images += fetch_and_store_images_for_evaluation(
            ev,
            image_storage=image_storage,
            dry_run=args.dry_run,
        )
    logger.info("Cloud/Scope image fetch finished: scope=%s, properties=%d, images=%d", args.site_scope, len(targets), saved_images)
    return saved_images


def _build_batch_entries(
    remaining_items: list[dict[str, Any]],
    *,
    image_storage: Any,
    dry_run: bool,
) -> list[dict[str, Any]]:
    bucket_name = getattr(image_storage, "bucket_name", "")
    entries: list[dict[str, Any]] = []
    for item in remaining_items:
        if dry_run:
            uris = [build_gcs_uri(bucket_name, _get_image_storage_path(img)) for img in item["images"]]
            uris = [u for u in uris if u]
            if uris:
                entries.append(build_batch_request_entry(int(item["evaluation_id"]), uris))
        else:
            img_bytes = item.get("image_bytes_list") or _download_images_bytes(image_storage, item["images"])
            valid_bytes = [b for b in img_bytes if b]
            if valid_bytes:
                entries.append(
                    build_batch_request_entry(
                        int(item["evaluation_id"]),
                        image_bytes_list=valid_bytes,
                    )
                )
    return entries


def _to_stage2_item(ev: Any, imgs: list[Any], image_bytes_list: list[bytes]) -> dict[str, Any]:
    return {
        "evaluation_id": ev.id,
        "eval_obj": ev,
        "images": imgs,
        "image_bytes_list": image_bytes_list,
    }


def run_free_tier_and_submit_step(
    args: argparse.Namespace,
    *,
    artifact_storage: Any,
    image_storage: Any,
) -> dict[str, Any]:
    is_inflight, inflight_ids = _load_inflight_batch_state(artifact_storage)
    pending_pairs = _load_pending_evaluations_with_images(
        args.batch_limit,
        exclude_eval_ids=inflight_ids or None,
    )
    if not pending_pairs:
        logger.info("No pending evaluations with downloaded images.")
        return {"free_tier_applied": 0, "batch_submitted": 0}

    free_tier_cap = max(0, int(args.free_tier_daily_limit))
    should_download_for_free = args.mode in ("pipeline", "free-tier") and not args.dry_run
    free_applied = 0
    if should_download_for_free:
        free_slice = pending_pairs[:free_tier_cap]
        overflow_slice = pending_pairs[free_tier_cap:]
        free_tier_items = [
            _to_stage2_item(ev, imgs, _download_images_bytes(image_storage, imgs))
            for ev, imgs in free_slice
        ]
        overflow_items = [_to_stage2_item(ev, imgs, []) for ev, imgs in overflow_slice]
        bytes_by_eval_id = {
            int(item["evaluation_id"]): item["image_bytes_list"]
            for item in free_tier_items
            if item["image_bytes_list"]
        }
        completed_texts, free_remaining, reason = run_free_tier_stage2_analysis(
            free_tier_items,
            daily_limit=free_tier_cap,
            min_interval_sec=args.free_tier_min_interval_sec,
            model=DEFAULT_FREE_TIER_MODEL,
        )
        free_applied = _apply_results_to_db(
            completed_texts,
            image_storage=image_storage,
            model_name=DEFAULT_FREE_TIER_MODEL,
            bytes_by_eval_id=bytes_by_eval_id,
        )
        remaining_items = list(free_remaining) + overflow_items
        logger.info(
            "Free-tier step finished: applied=%d, remaining=%d, reason=%s",
            free_applied,
            len(remaining_items),
            reason,
        )
    else:
        remaining_items = [_to_stage2_item(ev, imgs, []) for ev, imgs in pending_pairs]

    batch_submitted = 0
    if args.mode in ("pipeline", "submit") and remaining_items:
        if is_inflight:
            logger.info("Skipping batch submit: an existing SUBMITTED batch job is still in flight.")
            return {"free_tier_applied": free_applied, "batch_submitted": 0}
        entries = _build_batch_entries(
            remaining_items,
            image_storage=image_storage,
            dry_run=args.dry_run,
        )
        if args.dry_run:
            logger.info("[dry-run] Would submit %d requests to Gemini Batch API (50%% OFF).", len(entries))
            batch_submitted = len(entries)
        elif entries:
            res = submit_gemini_batch_job(entries, storage_manager=artifact_storage, model=DEFAULT_BATCH_MODEL)
            batch_submitted = int(res.get("count", 0))
            logger.info("Submitted %d requests to Gemini Batch API: job=%s", batch_submitted, res.get("job_name"))

    return {"free_tier_applied": free_applied, "batch_submitted": batch_submitted}


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Stage 2 画像取得・無料枠優先解析・Batch API 統一パイプライン")
    parser.add_argument(
        "--mode",
        choices=("pipeline", "collect", "fetch", "free-tier", "submit"),
        default="pipeline",
        help="実行モード (default: pipeline = collect -> fetch -> free-tier -> submit)",
    )
    parser.add_argument("--site-scope", choices=("cloud", "local", "all"), default="cloud")
    parser.add_argument("--fetch-limit", type=int, default=DEFAULT_STAGE1_LIMIT)
    parser.add_argument("--normal-sample-limit", type=int, default=DEFAULT_NORMAL_SAMPLE_LIMIT)
    parser.add_argument("--free-tier-daily-limit", type=int, default=DEFAULT_FREE_TIER_DAILY_LIMIT)
    parser.add_argument("--free-tier-min-interval-sec", type=float, default=DEFAULT_FREE_TIER_MIN_INTERVAL_SEC)
    parser.add_argument("--batch-limit", type=int, default=1000)
    parser.add_argument(
        "--use-queue",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="GCS JSON 候補キューを使用（未存在時は会社別分割クエリへ自動フォールバック）",
    )
    parser.add_argument("--queue-gcs-key", default=DEFAULT_STAGE2_CANDIDATE_QUEUE_KEY)
    parser.add_argument("--dry-run", action="store_true")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    ensure_cloud_proxysql_ready(dry_run=args.dry_run)
    artifact_storage = get_storage_manager()
    image_storage = get_image_storage_manager()

    if args.mode in ("pipeline", "collect"):
        run_collect_step(artifact_storage=artifact_storage, image_storage=image_storage, dry_run=args.dry_run)
    if args.mode in ("pipeline", "fetch"):
        run_fetch_step(args, artifact_storage=artifact_storage, image_storage=image_storage)
    if args.mode in ("pipeline", "free-tier", "submit"):
        run_free_tier_and_submit_step(args, artifact_storage=artifact_storage, image_storage=image_storage)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
