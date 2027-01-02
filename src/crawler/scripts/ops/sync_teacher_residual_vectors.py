"""
教師ベンチマーク全件の最新推定再照合・意味的ズレベクトル (TreeSHAP 12軸 × Gemini Embedding 差分)
算出・クラスタリング・GCS永続化・Google Sheets (AB〜AG / residual_clusters) 自動同期 CLI (Issue #2940).

使用例:
  python src/crawler/scripts/ops/sync_teacher_residual_vectors.py --sheet-id <SHEET_ID> --sync-sheet --upload-gcs
  python src/crawler/scripts/ops/sync_teacher_residual_vectors.py --sheet-id <SHEET_ID> --sync-sheet --repair-sheet-bugs --upload-gcs
"""

from __future__ import annotations

import argparse
import datetime
import logging
import os
import sys
from typing import Any

import numpy as np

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

from package.ml.teacher_feedback import (
    REVIEW_QUEUE_SHEET_NAME,
    GoogleSheetsClient,
    _to_float_or_none,
    parse_teacher_feedback_rows,
)
from package.ml.teacher_residual_vector import (
    RESIDUAL_VECTOR_ARTIFACT_NAME,
    SEMANTIC_RESIDUAL_AXES,
    aggregate_shap_to_axis_vector,
    cluster_semantic_residuals,
    compare_axis_snapshots,
    compute_semantic_diff_embeddings,
    compute_semantic_residual_record,
    load_residual_vector_artifact,
    save_residual_vector_artifact,
    summarize_axis_residuals,
)
from package.ml.training.daily_feedback import normalize_ml_property_type
from package.utils.cloud_proxysql_ready import ensure_cloud_proxysql_ready

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
logger = logging.getLogger(__name__)

RESIDUAL_CLUSTERS_SHEET_NAME = "residual_clusters"
SYNC_HEADERS_AB_AG: list[str] = [
    "latest_eval_stage",
    "latest_ml_pred_man",
    "latest_p10_discount_pct",
    "latest_gap_vs_teacher_pct",
    "residual_vector_top_axes",
    "residual_cluster_and_weight",
]
_DEFAULT_MODEL_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "package",
    "ml",
    "models",
)


def _positive_float(val: Any) -> float | None:
    f = _to_float_or_none(val)
    return f if (f is not None and f > 0.0) else None


def _fetch_latest_eval_snapshots(eval_ids: list[int], chunk_size: int = 500) -> dict[int, dict[str, Any]]:
    """PropertyEvaluation と ViewerActiveProperty から最新有効推定値・割引率・価格変更日時を一括取得する。"""
    from package.models.evaluation import PropertyEvaluation
    from package.models.viewer import ViewerActiveProperty

    snapshots: dict[int, dict[str, Any]] = {}
    unique_ids = sorted({int(eid) for eid in eval_ids if eid is not None})
    step = max(1, int(chunk_size))
    for i in range(0, len(unique_ids), step):
        chunk = unique_ids[i : i + step]
        pe_rows = PropertyEvaluation.objects.filter(id__in=chunk).values(
            "id",
            "property_type",
            "price_man",
            "first_stage_predicted_price",
            "second_stage_predicted_price",
            "p10_discount_pct",
            "analysis_status",
            "analyzed_at",
            "latest_price_changed_at",
        )
        for row in pe_rows:
            p2 = _positive_float(row.get("second_stage_predicted_price"))
            is_s2 = str(row.get("analysis_status") or "").strip().lower() == "completed" and p2 is not None
            latest_pred = p2 if is_s2 else _positive_float(row.get("first_stage_predicted_price"))
            snapshots[int(row["id"])] = {
                "property_type": str(row.get("property_type") or ""),
                "pe_price_man": _positive_float(row.get("price_man")),
                "latest_ml_pred_man": latest_pred,
                "latest_eval_stage": "stage2" if is_s2 else "stage1",
                "latest_p10_discount_pct": _to_float_or_none(row.get("p10_discount_pct")),
                "analyzed_at": row.get("analyzed_at"),
                "latest_price_changed_at": row.get("latest_price_changed_at"),
            }

        vap_rows = ViewerActiveProperty.objects.filter(evaluation_id__in=chunk).values(
            "evaluation_id",
            "predicted_price_man",
            "p10_discount_pct",
        )
        for vrow in vap_rows:
            snap = snapshots.get(int(vrow["evaluation_id"]))
            if not snap:
                continue
            v_disc = _to_float_or_none(vrow.get("p10_discount_pct"))
            if v_disc is not None:
                snap["latest_p10_discount_pct"] = v_disc
    return snapshots


def _compute_lgbm_shap_axis_map(
    records: list[dict[str, Any]],
    model_dir: str,
) -> dict[int, np.ndarray]:
    """ローカル/キャッシュ済み LightGBM モデルが利用可能な場合のみ TreeSHAP 12 軸寄与を算出する。"""
    shap_map: dict[int, np.ndarray] = {}
    prev_geo = os.environ.get("ALLOW_ONDEMAND_OPEN_GEO")
    os.environ["ALLOW_ONDEMAND_OPEN_GEO"] = "0"
    try:
        from package.ml.features import FEATURE_SETS, build_features_batch
        from package.ml.inference.ensemble import align_features
        from package.ml.inference.model_registry import ModelRegistry
        from package.ml.inference.predictor import (
            _enrich_inference_df_with_location_encoder,
            attach_image_scores,
            prepare_df_features,
        )
        from package.models.evaluation import PropertyEvaluation
        from scripts.ops.send_recommendations import batch_resolve_properties

        reg = ModelRegistry(model_dir=model_dir)
        eids = [int(r["evaluation_id"]) for r in records if r.get("evaluation_id") is not None]
        eval_objs = list(PropertyEvaluation.objects.filter(id__in=eids))
        eval_by_eid = {int(e.id): e for e in eval_objs}
        prop_by_url = batch_resolve_properties(eval_objs) if eval_objs else {}
        if not prop_by_url:
            return shap_map

        by_group: dict[tuple[str, str], list[tuple[int, Any, Any]]] = {}
        for rec in records:
            eid = int(rec["evaluation_id"])
            ev = eval_by_eid.get(eid)
            url = (ev.property_url if ev else None) or rec.get("property_url") or ""
            prop = prop_by_url.get(url)
            if prop is None:
                continue
            norm_pt = normalize_ml_property_type(rec.get("property_type") or "")
            stage_key = "second" if rec.get("latest_eval_stage") == "stage2" else "first"
            by_group.setdefault((norm_pt, stage_key), []).append((eid, prop, ev))

        for (norm_pt, stage_key), pairs in by_group.items():
            _fill_group_shap(
                reg,
                norm_pt,
                stage_key,
                pairs,
                FEATURE_SETS,
                build_features_batch,
                _enrich_inference_df_with_location_encoder,
                attach_image_scores,
                prepare_df_features,
                align_features,
                shap_map,
            )
    except Exception as exc:  # noqa: BLE001
        logger.info("TreeSHAP axis extraction skipped (fallback to teacher axes): %s", exc)
    finally:
        if prev_geo is None:
            os.environ.pop("ALLOW_ONDEMAND_OPEN_GEO", None)
        else:
            os.environ["ALLOW_ONDEMAND_OPEN_GEO"] = prev_geo
    return shap_map


def _fill_group_shap(
    reg: Any,
    norm_pt: str,
    stage_key: str,
    pairs: list[tuple[int, Any, Any]],
    feature_sets: dict[str, Any],
    build_features_batch: Any,
    enrich_loc_fn: Any,
    attach_image_scores_fn: Any,
    prepare_df_features: Any,
    align_features_fn: Any,
    shap_map: dict[int, np.ndarray],
) -> None:
    models = reg.models(norm_pt, f"{stage_key}_stage")
    lgb_model = (models or {}).get("lgb")
    fcols = feature_sets.get(norm_pt, {}).get(stage_key, [])
    if lgb_model is None or not fcols:
        return
    raw_base = getattr(lgb_model, "base_estimator", None)
    base_est = raw_base if raw_base is not None else lgb_model
    props = [p for _, p, _ in pairs]
    feats = build_features_batch(props, norm_pt, mkt_comparison_master=reg.market_master())
    if stage_key == "second":
        interior_scores = [getattr(ev, "interior_score", None) for _, _, ev in pairs]
        layout_scores = [getattr(ev, "layout_score", None) for _, _, ev in pairs]
        attach_image_scores_fn(feats, list(range(len(pairs))), interior_scores, layout_scores)
    loc_enc = reg.location_encoder(norm_pt, f"{stage_key}_stage")
    raw_df = enrich_loc_fn(feats, norm_pt, loc_enc)
    df = prepare_df_features(raw_df, fcols)
    df_aligned = align_features_fn(df, lgb_model)
    if df_aligned is None or len(df_aligned.columns) == 0:
        df_aligned = align_features_fn(df, base_est)
    used_cols = list(df_aligned.columns)
    contribs = np.asarray(base_est.predict(df_aligned, pred_contrib=True), dtype=np.float64)
    for idx, (eid, _prop, _ev) in enumerate(pairs):
        row_vals = contribs[idx, : len(used_cols)]
        shap_map[eid] = aggregate_shap_to_axis_vector(used_cols, row_vals)


def _load_records_from_sheet(client: GoogleSheetsClient) -> tuple[list[dict[str, Any]], list[list[Any]]]:
    raw_rows = client.read_values(f"{REVIEW_QUEUE_SHEET_NAME}!A1:AG")
    parsed, warnings = parse_teacher_feedback_rows(raw_rows, skip_imported=False)
    for w in warnings[:5]:
        logger.warning("[ResidualSync] %s", w)
    records = [r.to_dict() for r in parsed]
    return records, raw_rows


def _load_records_from_db() -> list[dict[str, Any]]:
    from package.models.evaluation import PickupTeacherFeedback

    rows = list(PickupTeacherFeedback.objects.all().values())
    for row in rows:
        row["sheet_row_number"] = None
    return rows


def _enrich_records_with_snapshots(
    records: list[dict[str, Any]],
    snapshots: dict[int, dict[str, Any]],
) -> None:
    for rec in records:
        snap = snapshots.get(int(rec["evaluation_id"]))
        if not snap:
            continue
        rec["latest_ml_predicted_price_man"] = snap["latest_ml_pred_man"]
        rec["latest_eval_stage"] = snap["latest_eval_stage"]
        rec["latest_p10_discount_pct"] = snap["latest_p10_discount_pct"]


def _build_ab_ag_updates(
    items: list[dict[str, Any]],
    sheet_rows_by_eid: dict[int, int],
    eval_to_cluster: dict[int, str],
) -> list[tuple[str, list[list[Any]]]]:
    updates: list[tuple[str, list[list[Any]]]] = [(f"{REVIEW_QUEUE_SHEET_NAME}!AB1:AG1", [SYNC_HEADERS_AB_AG])]
    for item in items:
        eid = int(item["evaluation_id"])
        row_num = sheet_rows_by_eid.get(eid)
        if row_num is None:
            continue
        pred_val = round(item["latest_ml_predicted_price_man"]) if item.get("latest_ml_predicted_price_man") else ""
        disc_val = round(float(item["latest_p10_discount_pct"]), 1) if item.get("latest_p10_discount_pct") is not None else ""
        gap_val = item["gap_vs_teacher_pct"] if item.get("gap_vs_teacher_pct") is not None else ""
        cluster_lbl = eval_to_cluster.get(eid, "small_residual")
        cluster_cell = f"{cluster_lbl} (w={item['clean_ml_weight']:.2f})"
        updates.append(
            (
                f"{REVIEW_QUEUE_SHEET_NAME}!AB{row_num}:AG{row_num}",
                [[item["latest_eval_stage"], pred_val, disc_val, gap_val, item["top_axes_text"], cluster_cell]],
            )
        )
    return updates


def _build_bug_repair_updates(
    records: list[dict[str, Any]],
    snapshots: dict[int, dict[str, Any]],
) -> tuple[list[tuple[str, list[list[Any]]]], int, int]:
    """#2920 由来の破損セル（ml_pred<=0 の J/K 列・価格改定ズレの K 列）のみ安全に修復する。"""
    updates: list[tuple[str, list[list[Any]]]] = []
    repaired_pred = 0
    repaired_disc = 0
    for rec in records:
        row_num = rec.get("sheet_row_number")
        if not row_num:
            continue
        snap = snapshots.get(int(rec["evaluation_id"]))
        if not snap:
            continue
        sheet_ask = _positive_float(rec.get("asking_price_man"))
        sheet_pred = _positive_float(rec.get("ml_predicted_price_man"))
        sheet_disc = _to_float_or_none(rec.get("p10_discount_pct"))
        db_pred = snap.get("latest_ml_pred_man")
        db_disc = snap.get("latest_p10_discount_pct")

        if sheet_pred is None and db_pred is not None:
            disc_cell = round(db_disc, 1) if db_disc is not None else ""
            updates.append((f"{REVIEW_QUEUE_SHEET_NAME}!J{row_num}:K{row_num}", [[round(db_pred), disc_cell]]))
            repaired_pred += 1
            continue

        if _is_price_revision_disc_stale(sheet_ask, sheet_pred, sheet_disc, snap):
            updates.append((f"{REVIEW_QUEUE_SHEET_NAME}!K{row_num}", [[round(float(db_disc), 1)]]))
            repaired_disc += 1
    return updates, repaired_pred, repaired_disc


def _is_price_revision_disc_stale(
    sheet_ask: float | None,
    sheet_pred: float | None,
    sheet_disc: float | None,
    snap: dict[str, Any],
) -> bool:
    db_ask = snap.get("pe_price_man")
    db_pred = snap.get("latest_ml_pred_man")
    db_disc = snap.get("latest_p10_discount_pct")
    analyzed_at = snap.get("analyzed_at")
    price_changed_at = snap.get("latest_price_changed_at")
    if None in (sheet_ask, sheet_pred, db_ask, db_pred, db_disc, analyzed_at, price_changed_at):
        return False
    if price_changed_at <= analyzed_at:
        return False
    if abs(sheet_ask - db_ask) >= 1.0 or abs(sheet_pred - db_pred) >= 2.0:
        return False
    return sheet_disc is None or abs(sheet_disc - db_disc) >= 0.5


_RESIDUAL_SUMMARY_HEADER = "最新モデル残差サマリー (AB〜AG同期)"
_MEDIAN_GAP_FORMULA = '=IFERROR(MEDIAN(ARRAYFORMULA(IF(ISNUMBER(review_queue!AE2:AE),ABS(review_queue!AE2:AE),""))),0)'
_OVER20_COUNT_FORMULA = '=COUNTIF(review_queue!AE2:AE,">20")'


def _build_summary_kpi_repair_updates(client: GoogleSheetsClient) -> list[tuple[str, list[list[Any]]]]:
    """summary_kpi の抽出元別行と最新残差 KPI 数式（AL2:AL 等へのシフト含む）を修復する。"""
    existing = client.read_values("summary_kpi!A1:D40", value_render_option="FORMULA")
    existing_labels = {str(r[0]).strip() for r in existing if r}
    rows_to_add: list[tuple[str, list[list[Any]]]] = []

    missing_sources = [s for s in ("stage1", "stage1_near_miss", "random_sample") if s not in existing_labels]
    next_row = 22
    for src in missing_sources:
        while next_row - 1 < len(existing) and any(str(x).strip() for x in existing[next_row - 1]):
            next_row += 1
        rows_to_add.append(
            (
                f"summary_kpi!A{next_row}:D{next_row}",
                [[
                    src,
                    f'=COUNTIFS(review_queue!C2:C,"{src}",review_queue!R2:R,"<>")',
                    f'=COUNTIFS(review_queue!C2:C,"{src}",review_queue!R2:R,"BUY")+COUNTIFS(review_queue!C2:C,"{src}",review_queue!R2:R,"WATCH")',
                    f"=IF(B{next_row}=0,0,C{next_row}/B{next_row})",
                ]],
            )
        )
        next_row += 1

    hdr_row = next(
        (idx for idx, r in enumerate(existing, start=1) if r and str(r[0]).strip() == _RESIDUAL_SUMMARY_HEADER),
        None,
    )
    if hdr_row is None:
        start = max(next_row + 1, len(existing) + 2)
        rows_to_add.append(
            (
                f"summary_kpi!A{start}:C{start+2}",
                [
                    [_RESIDUAL_SUMMARY_HEADER, "値", "備考"],
                    ["最新乖離率 中央値 (%)", _MEDIAN_GAP_FORMULA, "ABS(latest_gap_vs_teacher_pct)"],
                    ["最新過大予測件数 (>+20%)", _OVER20_COUNT_FORMULA, "再評価後も+20%超の物件数"],
                ],
            )
        )
    else:
        b_median = str(existing[hdr_row][1]).strip() if (hdr_row < len(existing) and len(existing[hdr_row]) > 1) else ""
        b_over20 = str(existing[hdr_row + 1][1]).strip() if (hdr_row + 1 < len(existing) and len(existing[hdr_row + 1]) > 1) else ""
        if b_median != _MEDIAN_GAP_FORMULA or b_over20 != _OVER20_COUNT_FORMULA:
            rows_to_add.append(
                (
                    f"summary_kpi!B{hdr_row+1}:B{hdr_row+2}",
                    [[_MEDIAN_GAP_FORMULA], [_OVER20_COUNT_FORMULA]],
                )
            )
    return rows_to_add


def _build_residual_clusters_sheet_rows(
    axis_diff_rows: list[dict[str, Any]],
    clusters: list[dict[str, Any]],
    updated_jst: str,
) -> list[list[Any]]:
    rows: list[list[Any]] = [
        [f"EstateScope 意味的ズレベクトル診断 (更新: {updated_jst})"],
        [],
        ["【1】12 ドメイン意味軸 残差エネルギー推移 (前回比)"],
        ["axis", "count", "prev_energy", "curr_energy", "delta_energy", "mean_signed", "status"],
    ]
    for r in axis_diff_rows:
        rows.append([
            r["axis"],
            r["count"],
            r["prev_energy"],
            r["curr_energy"],
            r["delta_energy"],
            r["mean_signed"],
            r["status"],
        ])
    rows.extend([
        [],
        ["【2】自動発見された意味的ズレクラスタ (残差エネルギー降順)"],
        [
            "cluster_label",
            "dominant_axis",
            "direction",
            "count",
            "residual_energy",
            "mean_gap_pct",
            "mean_clean_weight",
            "top_axes_text",
            "sample_eval_ids",
            "representative_summary",
        ],
    ])
    for c in clusters:
        rows.append([
            c["cluster_label"],
            c["dominant_axis"],
            c["direction"],
            c["count"],
            c["residual_energy"],
            c["mean_gap_pct"],
            c["mean_clean_weight"],
            c["top_axes_text"],
            ",".join(str(x) for x in c["sample_eval_ids"]),
            c["representative_summary"],
        ])
    return rows


def _upload_artifact_to_gcs(local_path: str) -> None:
    try:
        from package.utils.storage import get_storage_manager

        storage = get_storage_manager()
        storage.upload_file(local_path, f"ml_models/{RESIDUAL_VECTOR_ARTIFACT_NAME}")
        logger.info("Uploaded %s to GCS ml_models/%s", local_path, RESIDUAL_VECTOR_ARTIFACT_NAME)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed to upload residual vector artifact to GCS: %s", exc)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="意味的ズレベクトルを再評価し GCS/Google Sheets へ同期する")
    parser.add_argument("--sheet-id", default=os.getenv("TEACHER_FEEDBACK_SHEET_ID", ""), help="Google スプレッドシート ID")
    parser.add_argument("--model-dir", default=_DEFAULT_MODEL_DIR, help="モデル・アーティファクト保存先ディレクトリ")
    parser.add_argument("--sync-sheet", action="store_true", help="review_queue AB〜AG 列と residual_clusters タブを更新")
    parser.add_argument("--repair-sheet-bugs", action="store_true", help="旧 #2920 破損セル (J/K) と summary_kpi 漏れを修復")
    parser.add_argument("--skip-embeddings", action="store_true", help="Gemini 差分埋め込み計算をスキップ")
    parser.add_argument("--max-new-embeddings", type=int, default=90, help="1回あたり新規埋め込み上限件数 (0で無制限、Free Tier 100件/分対策)")
    parser.add_argument("--embedding-batch-interval-sec", type=float, default=62.0, help="45件(90テキスト)チャンク間の待機秒数")
    parser.add_argument("--upload-gcs", action="store_true", help="アーティファクトを GCS ml_models/ へアップロード")
    parser.add_argument("--dry-run", action="store_true", help="書き込みを行わず集計結果のみログ出力")
    return parser.parse_args(argv)


def _maybe_presync_residual_artifact(model_dir: str, upload_gcs: bool) -> None:
    if not upload_gcs or os.path.exists(os.path.join(model_dir, RESIDUAL_VECTOR_ARTIFACT_NAME)):
        return
    try:
        from package.ml.training.artifacts import sync_daily_feedback_metadata_from_storage

        sync_daily_feedback_metadata_from_storage(model_dir)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Pre-sync residual vector artifact skipped: %s", exc)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    ensure_cloud_proxysql_ready(dry_run=args.dry_run)

    client = GoogleSheetsClient(args.sheet_id) if args.sheet_id else None
    if client is not None:
        records, _raw_rows = _load_records_from_sheet(client)
    else:
        records = _load_records_from_db()

    if not records:
        logger.info("No teacher feedback records found; nothing to sync.")
        return 0

    eval_ids = [int(r["evaluation_id"]) for r in records if r.get("evaluation_id") is not None]
    snapshots = _fetch_latest_eval_snapshots(eval_ids)
    _enrich_records_with_snapshots(records, snapshots)
    shap_map = _compute_lgbm_shap_axis_map(records, args.model_dir)

    items: list[dict[str, Any]] = []
    for rec in records:
        item = compute_semantic_residual_record(rec, model_axis_contrib=shap_map.get(int(rec["evaluation_id"])))
        item["latest_p10_discount_pct"] = rec.get("latest_p10_discount_pct")
        items.append(item)

    axis_matrix = np.vstack([it["axis_vector"] for it in items])
    _maybe_presync_residual_artifact(args.model_dir, args.upload_gcs)
    prev_artifact = load_residual_vector_artifact(args.model_dir)
    prev_axes = prev_artifact.get("axis_summary")
    prev_cache = prev_artifact.get("unit_diff_cache")

    sem_vectors: np.ndarray | None = None
    unit_diff_cache: dict[str, np.ndarray] = dict(prev_cache or {})
    if not args.skip_embeddings:
        max_new = args.max_new_embeddings if args.max_new_embeddings > 0 else None
        sem_vectors, unit_diff_cache = compute_semantic_diff_embeddings(
            [it["model_view_text"] for it in items],
            [it["teacher_view_text"] for it in items],
            [it["log_residual"] for it in items],
            cache_keys=[it["embedding_cache_key"] for it in items],
            existing_unit_diff_cache=unit_diff_cache,
            max_new_items=max_new,
            batch_interval_sec=args.embedding_batch_interval_sec,
        )

    sem_cached = sum(1 for it in items if it["embedding_cache_key"] in unit_diff_cache)
    clusters, eval_to_cluster = cluster_semantic_residuals(items, axis_matrix, sem_vectors=sem_vectors)
    curr_axes = summarize_axis_residuals(axis_matrix)
    axis_diff_rows = compare_axis_snapshots(prev_axes, curr_axes)

    logger.info(
        "Computed residual vectors for %d records (shap=%d, sem=%s, sem_cached=%d/%d, clusters=%d)",
        len(items),
        len(shap_map),
        "enabled" if sem_vectors is not None else "skipped",
        sem_cached,
        len(items),
        len(clusters),
    )
    for cl in clusters[:5]:
        logger.info("  Top cluster %s: n=%d energy=%.2f mean_gap=%.1f%% w=%.2f", cl["cluster_label"], cl["count"], cl["residual_energy"], cl["mean_gap_pct"], cl["mean_clean_weight"])

    if args.dry_run:
        return 0

    artifact = {
        "axes": list(SEMANTIC_RESIDUAL_AXES),
        "axis_summary": curr_axes,
        "axis_diff": axis_diff_rows,
        "clusters": clusters,
        "eval_ids": [it["evaluation_id"] for it in items],
        "axis_vectors": axis_matrix.astype(np.float32),
        "sem_vectors": sem_vectors.astype(np.float32) if sem_vectors is not None else None,
        "unit_diff_cache": unit_diff_cache,
        "metadata": [
            {
                "evaluation_id": it["evaluation_id"],
                "property_type": it["property_type"],
                "property_url": it["property_url"],
                "log_residual": it["log_residual"],
                "clean_ml_weight": it["clean_ml_weight"],
                "cluster_label": eval_to_cluster.get(it["evaluation_id"], "small_residual"),
                "top_axes_text": it["top_axes_text"],
            }
            for it in items
        ],
    }
    local_path = save_residual_vector_artifact(args.model_dir, artifact)
    if args.upload_gcs:
        _upload_artifact_to_gcs(local_path)

    if client is not None and (args.sync_sheet or args.repair_sheet_bugs):
        _apply_sheet_updates(client, records, snapshots, items, eval_to_cluster, axis_diff_rows, clusters, args)

    return 0


def _apply_sheet_updates(
    client: GoogleSheetsClient,
    records: list[dict[str, Any]],
    snapshots: dict[int, dict[str, Any]],
    items: list[dict[str, Any]],
    eval_to_cluster: dict[int, str],
    axis_diff_rows: list[dict[str, Any]],
    clusters: list[dict[str, Any]],
    args: argparse.Namespace,
) -> None:
    if args.sync_sheet or args.repair_sheet_bugs:
        # summary_kpi の AE2:AE 数式が列拡張で AL2:AL へシフトしないよう先に列数を拡張する
        client.ensure_sheet_tab(REVIEW_QUEUE_SHEET_NAME, min_rows=max(1200, len(records) + 100), min_cols=34)

    if args.repair_sheet_bugs:
        repair_updates, n_pred, n_disc = _build_bug_repair_updates(records, snapshots)
        kpi_updates = _build_summary_kpi_repair_updates(client)
        res = client.batch_update_ranges(repair_updates + kpi_updates, value_input_option="USER_ENTERED")
        logger.info("Repaired sheet bugs: pred_fixed=%d disc_fixed=%d kpi_ops=%d result=%s", n_pred, n_disc, len(kpi_updates), res)

    if args.sync_sheet:
        sheet_rows_by_eid = {
            int(r["evaluation_id"]): int(r["sheet_row_number"])
            for r in records
            if r.get("sheet_row_number") is not None
        }
        ab_ag_updates = _build_ab_ag_updates(items, sheet_rows_by_eid, eval_to_cluster)
        res_rq = client.batch_update_ranges(ab_ag_updates, value_input_option="USER_ENTERED")

        client.ensure_sheet_tab(RESIDUAL_CLUSTERS_SHEET_NAME, min_rows=max(200, len(clusters) + 40), min_cols=12)
        updated_jst = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=9))).strftime("%Y-%m-%d %H:%M JST")
        cluster_rows = _build_residual_clusters_sheet_rows(axis_diff_rows, clusters, updated_jst)
        res_cl = client.batch_update_ranges(
            [(f"{RESIDUAL_CLUSTERS_SHEET_NAME}!A1:J{len(cluster_rows)}", cluster_rows)],
            value_input_option="RAW",
        )
        logger.info("Synced review_queue AB~AG (%s) and residual_clusters (%s)", res_rq, res_cl)


if __name__ == "__main__":
    raise SystemExit(main())
