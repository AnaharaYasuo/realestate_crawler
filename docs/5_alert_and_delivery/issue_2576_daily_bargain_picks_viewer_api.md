# Issue #2576: Slack 日次割安ピックアップ配信日時・AI 多面鑑定レポートの Viewer API 連携仕様

## 1. 概要

Slack（`src/crawler/scripts/ops/send_recommendations.py`）で日次配信している割安物件を EstateScope `/triage` に日次更新の割安物件として届けるため、バックエンドのデータモデル・即時同期・Viewer API（`/api/viewer/properties`）を拡張する。

## 2. データモデル変更（Migration `0079_add_daily_recommendation_viewer_fields`）

- `PropertyEvaluation`:
  - `is_slack_notified`: `db_index=True` を付与
  - `slack_notified_at`: `DateTimeField(null=True, blank=True, db_index=True)` — Slack 日次配信日時（JST 日別グルーピングキー）
  - `recommendation_reason`: `CharField(max_length=255, blank=True, default="")` — 日次ピックアップ選定理由
- `ViewerPropertyIndex`:
  - `is_slack_notified`, `slack_notified_at`, `recommendation_reason` を追加
  - 複合インデックス `vpi_daily_picks_idx (is_published, is_anomaly, is_slack_notified, slack_notified_at)` を追加

## 3. 配信・同期フロー

- `send_recommendations._dispatch_single_recommendation`:
  - Slack 送信成功時に `is_slack_notified=True`, `slack_notified_at=timezone.now()`, `recommendation_reason` を永続化する。
  - 直後にベストエフォートで `ViewerPropertyIndex.objects.exists()` を確認し、**既にバックフィル済み（1 件以上存在）の場合のみ** `sync_viewer_index_for_evaluation(eval_rec, prop)` を呼び出して即時反映する（Issue #2579: 未バックフィル時に数件だけ部分同期してレガシーフォールバックが遮断されるのを防ぐ安全ガード）。
- 過去配信済みレコード（`is_slack_notified=True` かつ `slack_notified_at IS NULL`）については、`viewer_index_sync` およびレガシー API 経路で `analyzed_at` をフォールバック日時として扱う。

## 4. Viewer API 契約（`GET /api/viewer/properties`）

- クエリパラメータ:
  - `recommended_only=true` または `tab=daily_picks`: `is_slack_notified=True` の物件のみを `slack_notified_at DESC, id DESC` で返却する。
- レスポンス拡張:
  - 各アイテムに `isDailyPick`, `slackNotifiedAt`, `recommendationReason`, `aiReport`（`summary`, `areaEvaluation`, `stationEvaluation`, `hazardEvaluation`, `propertySpecEvaluation`, `mansionMarketEvaluation`, `highestAndBestUse`, `positivePoints`, `negativePoints`, `danchouComment`）を含める。
  - `summary` に `dailyPicksCount`, `todayDailyPicksCount`, `latestSlackNotifiedAt` を追加する。
- `docs/api/openapi.yaml` は `src/crawler/scripts/generate_swagger_spec.py` により同期する。

## 5. 高速バックフィル・バルク Upsert 仕様（Issue #2593）

- `package.ml.viewer_index_sync.bulk_sync_viewer_index`:
  - 1 件ずつの `update_or_create` を廃止し、`ViewerPropertyIndex.objects.bulk_create(..., update_conflicts=True, update_fields=...)` によりバッチ単位（デフォルト 500 件）の一括 Upsert を実行する。
  - DB バックエンドの `connection.features.supports_update_conflicts_with_target` を参照し、SQLite/PostgreSQL（`True`）では `unique_fields=["evaluation"]` を指定、MySQL（`False`）では省略して `ON DUPLICATE KEY UPDATE` を発行する。
  - 同一バッチ内の `evaluation.id` 重複は後勝ちで排除し、`synced_at` を明示的に最新 UTC 時刻で更新する。
- `scripts/maintenance/backfill_viewer_property_index.py`:
  - `--batch-size`（デフォルト 500）、レジューム用 `--start-id`、日次割安ピックアップ先行同期用 `--recommended-only` をサポートする。
  - 長時間バッチ規約（Issue #2530）に従い `PeriodicProgressReporter` で 30 分間隔の進捗報告を行う。
