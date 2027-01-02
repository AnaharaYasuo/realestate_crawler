"""
無料枠優先（Free Tier）＋溢れ分 Gemini Batch API (50% OFF) 統一 Stage 2 画像パイプライン (Issue #2812)。

設計原則:
- 1 物件 = 1 AI リクエスト（複数物件のまとめ送信は混線防止のため禁止）。
- 1 回のリクエストで 10 カテゴリ画像ラベル（image_labels）＋既存 14 項目＋新規 14 視覚属性を JSON 同時出力。
- GEMINI_FREE_TIER_API_KEY が設定されている場合は無料枠を上限・レート内で優先消化し、
  429 / RPD 上限に到達したら即座に停止して残余をすべて Gemini Batch API (50% OFF) へフォールバック投入する。
- plot_plan と判定された画像のみ実土地面積（land_area_m2）スケール補正で OpenCV 幾何解析を実行する。
- analysis_status == "completed" を「画像取得・精緻推論が完了した配信可能状態」と定義する。
"""

from __future__ import annotations

import base64
import datetime
import io
import json
import logging
import os
import tempfile
import time
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from package.utils.image_handler import (
    STRICT_VISION_ANALYSIS_PROMPT,
    _default_image_analysis_result,
    _fuse_opencv_and_gemini_results,
    _parse_gemini_analysis_response,
)
from package.utils.image_labeler import (
    DEFAULT_THUMBNAIL_MAX_SIDE,
    VALID_IMAGE_AI_LABELS,
    prepare_thumbnail_image,
)
from package.utils.opencv_image_analyzer import analyze_pil_images_with_opencv
from PIL import Image

logger = logging.getLogger(__name__)

DEFAULT_BATCH_MODEL = "gemini-3.5-flash-lite"
DEFAULT_FREE_TIER_MODEL = "gemini-3.5-flash-lite"
DEFAULT_FREE_TIER_FALLBACK_MODEL = "gemini-3.1-flash-lite"
DEFAULT_FREE_TIER_DAILY_LIMIT = 850
DEFAULT_FREE_TIER_MIN_INTERVAL_SEC = 5.0
DEFAULT_MAX_IMAGES_PER_PROPERTY = 10
BATCH_STATE_GCS_KEY = "monitoring/stage2_image_batch_state.json"
DELIVERABLE_ANALYSIS_STATUS = "completed"
_JSON_MIME_TYPE = "application/json"

_VALID_LABEL_SET: frozenset[str] = frozenset(VALID_IMAGE_AI_LABELS)
_QUOTA_ERROR_MARKERS: tuple[str, ...] = (
    "429",
    "resource_exhausted",
    "quota",
    "rate limit",
    "too many requests",
)

_IMAGE_LABELS_INSTRUCTION = """
【追加タスク: 添付画像の 10 カテゴリ分類 (image_labels)】
添付された {count} 枚の画像を順番通り（index: 0 〜 {last_index}）に判定し、
必ず出力 JSON のトップレベルに `"image_labels"` 配列を含めてください:
"image_labels": [{{"index": 0, "label": "plot_plan", "confidence": 0.95}}, ...]
許可ラベル（これ以外の文字列は禁止）:
plot_plan, floor_plan, exterior_building, front_road_and_access, retaining_wall_or_slope,
common_area, interior_living, interior_water, view_or_balcony, noise_or_surroundings
"""


def is_deliverable_stage2_evaluation(eval_or_row: Any) -> bool:
    """Stage 2 画像取得・精緻推論が完了し配信可能状態にあるかを判定する。"""
    status = str(getattr(eval_or_row, "analysis_status", "") or "").strip().lower()
    return status == DELIVERABLE_ANALYSIS_STATUS


def build_combined_stage2_prompt(image_count: int) -> str:
    """1 物件 1 リクエストで画像 10 分類＋全視覚属性を同時取得するプロンプトを生成する。"""
    safe_count = max(1, int(image_count))
    extra = _IMAGE_LABELS_INSTRUCTION.format(count=safe_count, last_index=safe_count - 1)
    return f"{STRICT_VISION_ANALYSIS_PROMPT.rstrip()}\n{extra}"


def _extract_json_object_dict(text: str) -> dict[str, Any]:
    cleaned = (text or "").strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start == -1 or end == -1 or end < start:
        return {}
    try:
        parsed = json.loads(cleaned[start : end + 1])
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        return {}


def _clamp_confidence(raw: Any) -> float | None:
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    return round(min(1.0, max(0.0, val)), 4)


def _extract_validated_labels(raw_labels: Any, expected_image_count: int) -> list[dict[str, Any]]:
    count = max(0, int(expected_image_count))
    results: list[dict[str, Any]] = [
        {"index": idx, "label": "", "confidence": None} for idx in range(count)
    ]
    if not isinstance(raw_labels, list) or count == 0:
        return results
    for entry in raw_labels:
        if not isinstance(entry, dict):
            continue
        idx = entry.get("index")
        if not isinstance(idx, int) or idx < 0 or idx >= count:
            continue
        label = str(entry.get("label") or "").strip()
        if label not in _VALID_LABEL_SET:
            continue
        results[idx] = {
            "index": idx,
            "label": label,
            "confidence": _clamp_confidence(entry.get("confidence")),
        }
    return results


def parse_combined_stage2_response(
    text: str,
    expected_image_count: int,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """統合 JSON 出力から (image_labels, normalized_visual_analysis) を厳格パースする。"""
    default_res = _default_image_analysis_result()
    analysis = _parse_gemini_analysis_response(text or "", default_res)
    raw_dict = _extract_json_object_dict(text or "")
    labels = _extract_validated_labels(raw_dict.get("image_labels"), expected_image_count)
    return labels, analysis


def build_gcs_uri(bucket_name: str, storage_path: str) -> str:
    """バケット名とオブジェクトキーから gs:// URI を組み立てる。"""
    clean_bucket = str(bucket_name or "").strip().strip("/")
    clean_key = str(storage_path or "").strip().lstrip("/")
    if not clean_bucket or not clean_key:
        return ""
    return f"gs://{clean_bucket}/{clean_key}"


def _encode_jpeg_thumbnail_b64(raw_bytes: bytes, max_side: int = DEFAULT_THUMBNAIL_MAX_SIDE) -> str:
    thumb = prepare_thumbnail_image(raw_bytes, max_side=max_side)
    if thumb is not None:
        buf = io.BytesIO()
        thumb.convert("RGB").save(buf, format="JPEG", quality=80)
        return base64.b64encode(buf.getvalue()).decode("ascii")
    return base64.b64encode(raw_bytes).decode("ascii") if raw_bytes else ""


def _build_batch_media_parts(
    gcs_uris: Sequence[str],
    image_bytes_list: Sequence[bytes] | None,
    mime_type: str,
    max_side: int,
) -> list[dict[str, Any]]:
    if image_bytes_list:
        parts: list[dict[str, Any]] = []
        for raw in image_bytes_list:
            b64 = _encode_jpeg_thumbnail_b64(raw, max_side=max_side) if raw else ""
            if b64:
                parts.append({"inlineData": {"mimeType": mime_type, "data": b64}})
        return parts
    return [
        {"fileData": {"fileUri": uri, "mimeType": mime_type}}
        for uri in gcs_uris
        if isinstance(uri, str) and uri.startswith("gs://")
    ]


def build_batch_request_entry(
    evaluation_id: int,
    gcs_uris: Sequence[str] = (),
    *,
    image_bytes_list: Sequence[bytes] | None = None,
    prompt: str | None = None,
    mime_type: str = "image/jpeg",
    max_side: int = DEFAULT_THUMBNAIL_MAX_SIDE,
) -> dict[str, Any]:
    """Gemini Batch API (50% OFF) 用の 1 物件 = 1 リクエスト JSONL エントリを生成する。"""
    media_parts = _build_batch_media_parts(gcs_uris, image_bytes_list, mime_type, max_side)
    prompt_text = prompt or build_combined_stage2_prompt(len(media_parts))
    parts: list[dict[str, Any]] = [{"text": prompt_text}, *media_parts]
    return {
        "key": f"eval-{int(evaluation_id)}",
        "request": {
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {"responseMimeType": _JSON_MIME_TYPE},
        },
    }


def write_batch_jsonl(entries: Sequence[dict[str, Any]], output_path: str | Path) -> int:
    """Batch API 入力 JSONL を UTF-8 LF で書き出し、件数を返す。"""
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(entry, ensure_ascii=False) for entry in entries]
    payload = ("\n".join(lines) + "\n") if lines else ""
    path.write_bytes(payload.encode("utf-8"))
    return len(lines)


def _extract_text_from_batch_response(response_obj: Any) -> str:
    if not isinstance(response_obj, dict):
        return ""
    candidates = response_obj.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        return ""
    first = candidates[0] if isinstance(candidates[0], dict) else {}
    raw_content = first.get("content")
    content = raw_content if isinstance(raw_content, dict) else {}
    parts = content.get("parts")
    if not isinstance(parts, list):
        return ""
    chunks = [str(p.get("text")) for p in parts if isinstance(p, dict) and p.get("text")]
    return "\n".join(chunks).strip()


def _parse_eval_id_from_key(raw_key: Any) -> int | None:
    key = str(raw_key or "").strip()
    key = key.removeprefix("eval-")
    try:
        return int(key)
    except ValueError:
        return None


def parse_batch_output_jsonl(lines: Iterable[str]) -> dict[int, str]:
    """Gemini Batch API の出力 JSONL 行群から {evaluation_id: response_text} を抽出する。"""
    parsed: dict[int, str] = {}
    for raw_line in lines:
        line = (raw_line or "").strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        eval_id = _parse_eval_id_from_key(obj.get("key"))
        if eval_id is None:
            continue
        text = _extract_text_from_batch_response(obj.get("response"))
        if text:
            parsed[eval_id] = text
    return parsed


def is_quota_exhausted_error(exc: Exception) -> bool:
    """無料枠 429 / RESOURCE_EXHAUSTED / RPD 上限エラーかを判定する。"""
    msg = f"{type(exc).__name__}: {exc}".lower()
    return any(marker in msg for marker in _QUOTA_ERROR_MARKERS)


def _decode_pil_thumbnails(
    image_bytes_list: Sequence[bytes],
    max_side: int = DEFAULT_THUMBNAIL_MAX_SIDE,
) -> list[tuple[int, Image.Image]]:
    pairs: list[tuple[int, Image.Image]] = []
    for idx, raw in enumerate(image_bytes_list):
        thumb = prepare_thumbnail_image(raw, max_side=max_side)
        if thumb is not None:
            pairs.append((idx, thumb))
    return pairs


def _build_free_tier_client(api_key: str) -> Any:
    from google import genai

    return genai.Client(api_key=api_key)


def _is_model_not_found_error(exc: Exception) -> bool:
    msg = f"{type(exc).__name__}: {exc}".lower()
    return "404" in msg or "not_found" in msg or "is not found" in msg


def _call_generate_content_json(genai_client: Any, model: str, contents: list[Any]) -> Any:
    try:
        return genai_client.models.generate_content(
            model=model,
            contents=contents,
            config={"response_mime_type": _JSON_MIME_TYPE},
        )
    except TypeError:
        return genai_client.models.generate_content(model=model, contents=contents)


def _invoke_free_tier_single_item(
    genai_client: Any,
    model: str,
    item: dict[str, Any],
    pairs: Sequence[tuple[int, Image.Image]],
) -> tuple[str, bool, bool]:
    """
    1 物件分の無料枠呼び出しを実行する。
    Returns:
        (response_text, called_api, quota_exhausted)
    """
    prompt = build_combined_stage2_prompt(len(pairs))
    contents: list[Any] = [prompt, *(img for _, img in pairs)]
    try:
        response = _call_generate_content_json(genai_client, model, contents)
        return str(getattr(response, "text", "") or "").strip(), True, False
    except Exception as exc:  # noqa: BLE001
        if is_quota_exhausted_error(exc):
            return "", False, True
        if _is_model_not_found_error(exc) and model != DEFAULT_FREE_TIER_FALLBACK_MODEL:
            logger.warning(
                "Free-tier model %s not found for eval_id=%s; retrying with %s",
                model,
                item.get("evaluation_id"),
                DEFAULT_FREE_TIER_FALLBACK_MODEL,
            )
            try:
                response = _call_generate_content_json(
                    genai_client, DEFAULT_FREE_TIER_FALLBACK_MODEL, contents
                )
                return str(getattr(response, "text", "") or "").strip(), True, False
            except Exception as fb_exc:  # noqa: BLE001
                if is_quota_exhausted_error(fb_exc):
                    return "", False, True
                logger.warning(
                    "Free-tier fallback call failed for eval_id=%s: %s",
                    item.get("evaluation_id"),
                    fb_exc,
                )
                return "", False, False
        logger.warning("Free-tier call failed for eval_id=%s: %s", item.get("evaluation_id"), exc)
        return "", False, False


def _resolve_free_tier_client(api_key: str | None, client: Any) -> Any:
    if client is not None:
        return client
    resolved_key = (api_key if api_key is not None else os.getenv("GEMINI_FREE_TIER_API_KEY", "")).strip()
    return _build_free_tier_client(resolved_key) if resolved_key else None


def _process_free_tier_batch(
    genai_client: Any,
    items: Sequence[dict[str, Any]],
    *,
    model: str,
    daily_limit: int,
    min_interval_sec: float,
    sleep_fn: Any,
) -> tuple[dict[int, str], list[dict[str, Any]], str]:
    completed: dict[int, str] = {}
    remaining: list[dict[str, Any]] = []
    processed_calls = 0

    for idx, item in enumerate(items):
        if processed_calls >= daily_limit:
            return completed, remaining + list(items[idx:]), "daily_limit_reached"
        pairs = _decode_pil_thumbnails(item.get("image_bytes_list") or [])
        if not pairs:
            continue
        if processed_calls > 0 and min_interval_sec > 0:
            sleep_fn(min_interval_sec)
        text, called, quota_hit = _invoke_free_tier_single_item(genai_client, model, item, pairs)
        if quota_hit:
            logger.info("Free-tier quota exhausted after %d calls; spilling remaining to Batch API.", processed_calls)
            return completed, remaining + list(items[idx:]), "quota_exhausted"
        if not called:
            remaining.append(item)
            continue
        processed_calls += 1
        if text:
            completed[int(item["evaluation_id"])] = text

    return completed, remaining, "completed_all"


def run_free_tier_stage2_analysis(
    items: Sequence[dict[str, Any]],
    *,
    api_key: str | None = None,
    client: Any = None,
    model: str = DEFAULT_FREE_TIER_MODEL,
    daily_limit: int = DEFAULT_FREE_TIER_DAILY_LIMIT,
    min_interval_sec: float = DEFAULT_FREE_TIER_MIN_INTERVAL_SEC,
    sleep_fn: Any = time.sleep,
) -> tuple[dict[int, str], list[dict[str, Any]], str]:
    """
    無料枠 API キー（GEMINI_FREE_TIER_API_KEY）で上限・レート内で 1 物件 = 1 リクエスト解析を実行する。
    429 / RPD 上限到達または daily_limit 到達時点で安全に打ち切り、未処理残余を Batch API 用に返す。

    Returns:
        (completed_texts_by_eval_id, remaining_items, stop_reason)
    """
    genai_client = _resolve_free_tier_client(api_key, client)
    if genai_client is None:
        return {}, list(items), "no_free_tier_key"
    if daily_limit <= 0 or not items:
        return {}, list(items), "limit_zero_or_empty"
    return _process_free_tier_batch(
        genai_client,
        items,
        model=model,
        daily_limit=daily_limit,
        min_interval_sec=min_interval_sec,
        sleep_fn=sleep_fn,
    )


def _run_plot_plan_opencv(
    image_bytes_list: Sequence[bytes],
    labels: Sequence[dict[str, Any]],
    *,
    land_area_m2: float | None = None,
) -> dict[str, Any]:
    """ai_label == 'plot_plan' と判定された画像のみ実土地面積スケール補正で OpenCV 幾何解析する。"""
    plot_images: list[tuple[str, Image.Image]] = []
    for entry in labels:
        if entry.get("label") != "plot_plan":
            continue
        idx = entry.get("index")
        if not isinstance(idx, int) or idx < 0 or idx >= len(image_bytes_list):
            continue
        try:
            with Image.open(io.BytesIO(image_bytes_list[idx])) as img:
                plot_images.append(("exterior", img.convert("RGB").copy()))
        except Exception as exc:  # noqa: BLE001
            logger.debug("Skipping undecodable plot_plan image idx=%s: %s", idx, exc)
            continue
    if not plot_images:
        return {}
    return analyze_pil_images_with_opencv(plot_images, land_area_m2=land_area_m2)


def _update_property_image_labels(
    property_images: Sequence[Any],
    labels: Sequence[dict[str, Any]],
    *,
    model_name: str,
    now_dt: datetime.datetime,
) -> int:
    updated = 0
    for entry in labels:
        label = str(entry.get("label") or "").strip()
        idx = entry.get("index")
        if not label or not isinstance(idx, int) or idx < 0 or idx >= len(property_images):
            continue
        img_obj = property_images[idx]
        img_obj.ai_label = label
        img_obj.ai_label_confidence = entry.get("confidence")
        img_obj.ai_labeled_at = now_dt
        img_obj.ai_label_model = model_name[:64]
        if hasattr(img_obj, "save"):
            img_obj.save(
                update_fields=["ai_label", "ai_label_confidence", "ai_labeled_at", "ai_label_model"]
            )
        updated += 1
    return updated


def apply_stage2_combined_result(
    eval_record: Any,
    property_images: Sequence[Any],
    response_text: str,
    *,
    image_bytes_list: Sequence[bytes] | None = None,
    land_area_m2: float | None = None,
    model_name: str = DEFAULT_BATCH_MODEL,
    now_dt: datetime.datetime | None = None,
) -> dict[str, Any]:
    """
    1 物件分の統合解析 JSON を PropertyImage（ai_label*）と PropertyEvaluation（全28項目＋analysis_status='completed'）
    へ反映する。plot_plan 画像がある場合は実土地面積スケール補正の OpenCV 幾何解析も融合する。
    """
    raw_dict = _extract_json_object_dict(response_text or "")
    if not raw_dict:
        logger.warning(
            "Skipping Stage 2 apply for eval_id=%s: empty or unparseable JSON response",
            getattr(eval_record, "id", None),
        )
        return {
            "evaluation_id": getattr(eval_record, "id", None),
            "labeled_images": 0,
            "analysis_status": getattr(eval_record, "analysis_status", "pending"),
            "analysis": {},
        }

    labels, gemini_analysis = parse_combined_stage2_response(response_text, len(property_images))
    timestamp = now_dt or datetime.datetime.now(datetime.UTC)
    labeled_count = _update_property_image_labels(
        property_images, labels, model_name=model_name, now_dt=timestamp
    )

    merged_analysis = gemini_analysis
    if image_bytes_list:
        cv_res = _run_plot_plan_opencv(image_bytes_list, labels, land_area_m2=land_area_m2)
        if cv_res:
            merged_analysis = _fuse_opencv_and_gemini_results(
                _default_image_analysis_result(), cv_res, gemini_analysis
            )

    if hasattr(eval_record, "apply_image_analysis"):
        eval_record.apply_image_analysis(merged_analysis)
    eval_record.analysis_status = DELIVERABLE_ANALYSIS_STATUS
    if hasattr(eval_record, "analyzed_at"):
        eval_record.analyzed_at = timestamp
    if hasattr(eval_record, "save"):
        eval_record.save()

    return {
        "evaluation_id": getattr(eval_record, "id", None),
        "labeled_images": labeled_count,
        "analysis_status": eval_record.analysis_status,
        "analysis": merged_analysis,
    }


def _upload_batch_jsonl_to_gemini_files(genai_client: Any, jsonl_bytes: bytes, tag: str) -> str:
    tmp_path = ""
    try:
        with tempfile.NamedTemporaryFile(mode="wb", suffix=".jsonl", delete=False) as tf:
            tf.write(jsonl_bytes)
            tmp_path = tf.name
        display_name = f"estatescope-stage2-{tag}"
        try:
            uploaded = genai_client.files.upload(
                file=tmp_path,
                config={"mime_type": "application/jsonl", "display_name": display_name},
            )
        except Exception as exc:
            if "mime" not in str(exc).lower():
                raise
            logger.warning("files.upload rejected application/jsonl (%s); retrying with text/plain", exc)
            uploaded = genai_client.files.upload(
                file=tmp_path,
                config={"mime_type": "text/plain", "display_name": display_name},
            )
        file_name = str(getattr(uploaded, "name", "") or "").strip()
        if not file_name:
            raise RuntimeError("Gemini Files API upload returned empty file name")
        return file_name
    finally:
        if tmp_path:
            Path(tmp_path).unlink(missing_ok=True)


def submit_gemini_batch_job(
    entries: Sequence[dict[str, Any]],
    *,
    storage_manager: Any,
    client: Any = None,
    model: str = DEFAULT_BATCH_MODEL,
    run_tag: str | None = None,
) -> dict[str, Any]:
    """
    Batch JSONL をアーティファクト GCS バケットへ保存し、Gemini Batch API (50% OFF) ジョブを投入する。
    Gemini Developer API は gs:// 非対応のため Files API へアップロードした file_name を src に渡す。
    """
    if not entries:
        return {"submitted": False, "count": 0, "job_name": ""}

    tag = run_tag or datetime.datetime.now(datetime.UTC).strftime("%Y%m%dT%H%M%SZ")
    input_key = f"monitoring/stage2_batch_inputs/batch_{tag}.jsonl"
    jsonl_bytes = ("\n".join(json.dumps(e, ensure_ascii=False) for e in entries) + "\n").encode("utf-8")
    storage_manager.upload_bytes(jsonl_bytes, input_key, content_type="application/jsonl")

    bucket_name = getattr(storage_manager, "bucket_name", "")
    input_uri = build_gcs_uri(bucket_name, input_key)

    genai_client = client
    if genai_client is None:
        from google import genai

        api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
        if not api_key:
            raise RuntimeError("GEMINI_API_KEY is not configured for paid Batch API submission")
        genai_client = genai.Client(api_key=api_key)

    if getattr(genai_client, "vertexai", False):
        batch_src = input_uri
        input_file_name = ""
    else:
        input_file_name = _upload_batch_jsonl_to_gemini_files(genai_client, jsonl_bytes, tag)
        batch_src = input_file_name

    batch_job = genai_client.batches.create(
        model=model,
        src=batch_src,
        config={"display_name": f"estatescope-stage2-{tag}"},
    )
    job_name = str(getattr(batch_job, "name", "") or "")
    submitted_eval_ids = [
        eid
        for entry in entries
        if (eid := _parse_eval_id_from_key(entry.get("key"))) is not None
    ]
    state_payload = {
        "job_name": job_name,
        "model": model,
        "input_gcs_uri": input_uri,
        "input_file_name": input_file_name,
        "request_count": len(entries),
        "submitted_eval_ids": submitted_eval_ids,
        "submitted_at_utc": tag,
        "status": "SUBMITTED",
    }
    storage_manager.upload_bytes(
        json.dumps(state_payload, ensure_ascii=False, indent=2).encode("utf-8"),
        BATCH_STATE_GCS_KEY,
        content_type=_JSON_MIME_TYPE,
    )
    return {
        "submitted": True,
        "count": len(entries),
        "job_name": job_name,
        "input_gcs_uri": input_uri,
        "input_file_name": input_file_name,
    }
