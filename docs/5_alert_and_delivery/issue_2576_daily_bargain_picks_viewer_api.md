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
- `package.ml.viewer_service.query_viewer_properties_indexed`（Issue #2612）:
  - フロントエンド側で取得ページから再集計している `price_dropped_count` / `unreviewed_count` について、約 28 万件全件を走査する `COUNT(*)` クエリを廃止し、取得済み `matched` から算出する。
  - インデックスで高速集計できる `quarantined_count` と日次ピックアップ件数のみを 300 秒 TTL キャッシュ付きで取得する。

## 6. クエリ負荷軽減 ＆ サマリー集計 TTL キャッシュ仕様（Issue #2607）

- **MySQL インデックス活用ソート (`package.ml.viewer_service._order_by_desc_nulls_last`)**:
  - DB スキーマ変更を行わず、MySQL バックエンドでは `F(...).desc(nulls_last=True)` による `IS NULL` filesort を回避し、直接 `ORDER BY <field> DESC, evaluation_id DESC` を発行する（MySQL の `DESC` では `NULL` が末尾となる）。SQLite 等のテスト環境では `nulls_last=True` を維持する。
- **日次ピックアップ最新日時取得の最適化 (`_compute_daily_picks_summary`)**:
  - `slack_notified_at__isnull=False` を明示して `-slack_notified_at` で先頭 1 件を取得し、既存インデックス `vpi_daily_picks_idx` を活用する。
- **全体サマリー集計のプロセス内 TTL キャッシュ (`_get_global_viewer_summary`)**:
  - 毎リクエスト実行される公開中件数・隔離件数・値下げ件数・日次ピックアップ件数の `COUNT(*)` 集計にデフォルト 30 秒のプロセス内 TTL キャッシュ（環境変数 `VIEWER_SUMMARY_CACHE_TTL_SECONDS` で調整可能、`pytest` 実行時は 0 秒で自動バイパス）を導入し、並列リクエスト時の Cloud SQL ディスク I/O 負荷を軽減する。

## 7. 日次 3 段自動差分同期 ＆ 週次フルリコンサイル仕様（Issue #2615）

`ViewerPropertyIndex`（マテリアライズドビュー相当）と元テーブル群の鮮度・整合性を漏れゼロで維持するため、`run_ml_pipeline.py` の独立ステップ（`Step 4.5/5`: 前段の成否に関わらず毎日実行）として以下を組み込む：

1. **状態・存在の完全突合（月〜土・日曜共通）**:
   - `reconcile_delisted_viewer_index`: `PropertyEvaluation` で `is_published=False` または `duplicate_of IS NOT NULL` となった行を SQL 1 本で `ViewerPropertyIndex.is_published=False` へ一括反映。
   - `sync_missing_or_revived_viewer_index`: `PropertyEvaluation` で公開中かつ非重複なのに `ViewerPropertyIndex` に未登録または `is_published=False` の行（新着・オンデマンド評価・名寄せ昇格・前日失敗分）を `LEFT JOIN` で全件回収。
2. **4 条件の複合差分 Upsert（月〜土 `--mode delta --lookback-hours 36`）**:
   - `analyzed_at` / `last_recrawled_at` / `slack_notified_at` / `PropertyPriceHistory.recorded_at` のいずれかが直近 36 時間以内に更新された公開中レコードを一括 `bulk_create(update_conflicts=True)`。
3. **時間経過・外部マスタ吸収**:
   - `increment_stale_days_on_market`: 当日 JST 未同期（`synced_at < start_of_today_jst`）の公開中レコードに対して冪等に `days_on_market` を +1 加算。
   - 日曜 JST は自動で `--mode full --batch-size 1000`（週次フルリコンサイル）を実行し、`StationPotential` マスタ更新・年またぎ `age_years`・手動メンテナンス変更を最終的に吸収する。

