# ジョブメトリクス空結果ガードおよび Playwright/ML 遅延インポート仕様 (#2137)

## 1. 背景
- `job_metrics.export_job_metrics` において、`mark_empty_result()` が呼ばれた後に物件処理件数（`total_cnt = detail_cnt + skipped_cnt`）が 1 件以上ある場合でも `is_empty_result` が `True` として出力される可能性があった。
- `mizuho_bypass.py` および `evaluation_routes.py` のトップレベルで Playwright や ML 推論モジュールを即時インポートしていたため、起動時メモリ消費とインポート時間が増加していた。

## 2. 仕様
- `package.utils.job_metrics.export_job_metrics`:
  - `final_empty = bool(raw_empty) and (total_cnt == 0)` とし、1 件以上処理されている場合は必ず `is_empty_result: False` とする。
- `package.utils.mizuho_bypass`:
  - `async_playwright()` ラッパー関数内で `playwright.async_api.async_playwright` を遅延インポートする（既存のアセットブロック機能 `_route_block_heavy_assets` は維持）。
- `routes.evaluation_routes`:
  - `evaluate_dcf_and_yields`, `_serialize_property`, `predict_both_stages`, `predict_first_stage_local`, `predict_second_stage_local` を遅延インポートラッパー化し、`DCFValuationResult` は `TYPE_CHECKING` ガード配下に移動する。
