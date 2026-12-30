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

---

## 8. 4大投資家ペルソナ・マルチトラック日次目玉ピックアップ拡張仕様（Issue #2653）

従来の「市場予測価格比の資産割安（`asset_bargain`）」単一軸を、日本の不動産投資家のボリュームゾーン 4 戦略に対応する **マルチトラック日次ピックアップ** へ拡張する。

### 8.1 データモデル変更（Migration `0080_add_multi_track_pickup_fields`, Issue #2653 / #2656）
- `PropertyEvaluation`:
  - `pickup_tracks`: `JSONField(default=list, blank=True, null=True)` — 該当ピックアップトラックID一覧（例: `["asset_bargain", "high_cf"]`）。MySQL 8.0 の大規模テーブル（約 30 万行）で `ALGORITHM=INSTANT` を有効化するため `JSON NULL` とし、読み出し側で `None` を空配列へ正規化する。
  - `primary_pickup_track`: `CharField(max_length=32, blank=True, default="", db_index=True)` — 最優先トラックID
- `ViewerPropertyIndex`:
  - `pickup_tracks`: `JSONField(default=list, blank=True, null=True)`
  - `primary_pickup_track`: `CharField(max_length=32, blank=True, default="", db_index=True)`
  - 複合インデックス `vpi_daily_track_idx (is_published, is_anomaly, is_slack_notified, primary_pickup_track, slack_notified_at)`
- マイグレーション冪等性・タイムアウト保護（Issue #2656）:
  - `0080_add_multi_track_pickup_fields` は `SeparateDatabaseAndState` による既存カラム／インデックス存在確認付きの完全冪等 DDL として実装し、途中切断後の再実行でも安全に完走する。
  - `manage.py migrate` 実行時は `realestateSettings.py` で MySQL `read_timeout` / `write_timeout` を `600` 秒（`DB_MIGRATE_QUERY_TIMEOUT_SEC`）へ引き上げ、通常ランタイムクエリは引き続き `120` 秒を維持する。

### 8.2 動的フィルタ設定 (`recommendation_filter_config.py` `tracks` セクション)
- 既存 `common` / `categories` に並列で `tracks` セクションを追加（DB 既存レコードに `tracks` が未保存でもビルトインデフォルトへ安全マージする後方互換設計）。
- 4 トラック定義（順序固定: `asset_bargain`, `high_cf`, `sekisan_over`, `price_drop`）:
  - `asset_bargain`（💎 資産割安）: 現行のカテゴリ別 `stage1_quota` / `stage2_quota` および `common.min_discount_pct` を適用。
  - `high_cf`（💰 高CF・高利回り）: 既定 `enabled=True, stage1_quota=20, stage2_quota=2`, `min_net_yield_apartment_pct=7.5`, `min_net_yield_kodate_pct=9.0`, `max_realistic_net_yield_pct=35.0`, `min_dscr=1.30`, `min_dcf_discount_pct=15.0`。投資用物件限定・サブリース/心理的瑕疵除外。
  - `sekisan_over`（🏦 積算オーバー）: 既定 `enabled=True, stage1_quota=20, stage2_quota=2`, `min_sekisan_ratio_pct=100.0`, `exclude_flagpole=True`。区分マンション除外・法的/地形リスク除外。
  - `price_drop`（📉 値下げ・指値チャンス）: 既定 `enabled=True, stage1_quota=20, stage2_quota=2`, `min_price_drop_count=2`, `min_latest_drop_pct=5.0`, `min_latest_drop_man=200`, `min_days_on_market=0`, `hypothetical_bid_discount_pct=10.0`, `min_hypothetical_discount_pct=10.0`, `min_hypothetical_net_yield_pct=6.5`, `min_hypothetical_dscr=1.20`。重大リスク除外。

### 8.3 配信・重複統合・Viewer API 契約
- `send_recommendations.py`:
  - 候補 URL 群の `PropertyPriceHistory` 値下げ統計を 1 クエリでバッチプリフェッチ（N+1 回避）。
  - 4 トラック並列評価後に URL 単位で重複統合し、複数トラック該当物件は `pickup_tracks` に全該当トラックを保持した上で 1 回だけ AI 多面鑑定＆Slack 配信する。
  - Slack メッセージにトラックバッジ（例: `【💎資産割安】【💰高CF・高利回り】`）を明示し、DB 保存直後に `sync_viewer_index_for_evaluation` へ即時同期する。
- `GET /api/viewer/properties`:
  - クエリパラメータ `pickup_track`（`asset_bargain | high_cf | sekisan_over | price_drop`）で日次ピックアップを戦略トラック別に絞り込み可能（複数タグを持つ物件も該当トラック指定時にヒットする）。
  - 各アイテムに `pickupTracks: string[]` と `primaryPickupTrack: string | null` を追加（`isDailyPick=true` かつ `pickup_tracks` 未設定の過去データは `["asset_bargain"]` へ自動フォールバック）。
  - `summary` に `pickupTrackCounts: {"asset_bargain": int, "high_cf": int, "sekisan_over": int, "price_drop": int}` を追加。
- `GET/PUT/PATCH /api/viewer/recommendation-filters`:
  - `config.tracks` および `schema.tracks` / `schema.track_fields` を返却・保存対応する。

---

## 9. `ViewerPropertyIndex` インデックス最適化・事前計算サマリースナップショット・single-flight キャッシュ仕様（Issue #2665）

2026-12-30 の本番タイムアウト調査（BFF 25 秒上限超過・API 56〜125 秒）で判明した MySQL 8.4 `index_merge` 誤爆・デフォルト一覧用複合インデックス欠如・リクエスト時 11,000 行 JSON 全件集計による I/O 枯渇を根本解消する。

### 9.1 `ViewerPropertyIndex` インデックス最適化（Migration `0081_optimize_viewer_indexes_and_summary_snapshot`）
- **冗長な単一カラム Boolean インデックスの削除**:
  - `is_published`, `is_anomaly`, `is_slack_notified` の単一カラム `db_index=True` を廃止する（すべてのクエリが `is_published=True` を先頭とする複合条件であり、単一 Boolean インデックスが残ると MySQL 8.4 が複合インデックスを無視して `index_merge (Using intersect)` + `Using filesort` でテーブル行数の約 2 倍を走査する）。
- **デフォルト全種別一覧用の複合インデックス追加**:
  - `vpi_pub_anom_score_idx (is_published, is_anomaly, total_investment_score)` を追加する（InnoDB の PK 暗黙付与により `(is_published, is_anomaly, total_investment_score, evaluation_id)` として機能し、`ORDER BY total_investment_score DESC, evaluation_id DESC LIMIT 201` を Backward Index Scan で filesort ゼロ・先頭 201 行のみ走査可能にする）。
  - 既存の種別絞り込み用 `vpi_pub_anom_type_score_idx (is_published, is_anomaly, property_type, total_investment_score)` および日次ピックアップ用 `vpi_daily_picks_idx` / `vpi_daily_track_idx` は維持する。
- **完全冪等マイグレーション**:
  - `SeparateDatabaseAndState` により、イントロスペクションで単一カラムインデックスのみを動的特定して `DROP INDEX` し、`vpi_pub_anom_score_idx` と `viewer_summary_snapshot` テーブルを冪等に作成する。

### 9.2 事前計算サマリー 1 行テーブル（`ViewerSummarySnapshot`）
- `db-f1-micro`（InnoDB Buffer Pool 51 MB）へのリクエスト時オンデマンド集計負荷を排除するため、サマリー集計結果を保持するシングルトン 1 行テーブル `viewer_summary_snapshot`（`id = 1` 固定）を導入する。
  - カラム: `quarantined_count`, `daily_picks_count`, `today_daily_picks_count`, `latest_notified_at`, `pickup_track_counts_json`, `snapshot_jst_date` (`YYYY-MM-DD`), `updated_at`。
- **JST 日付跨ぎ自動補正**:
  - 読み出し時に `snapshot_jst_date != 現在 JST 日付` の場合は、追加 DB クエリを発行せず `today_daily_picks_count = 0` として返却する。
- **バッチ更新時の自動リフレッシュ (`package.ml.viewer_service.refresh_viewer_summary_snapshot`)**:
  - `backfill_viewer_property_index.py`（日次差分同期 `run_daily_delta_sync` およびフルバックフィル完了時）および `send_recommendations.py`（日次配信で 1 件以上同期されたバッチ完了時）から `refresh_viewer_summary_snapshot()` を呼び出し、1 行スナップショットを最新化する。

### 9.3 Single-flight 排他制御 ＆ TTL キャッシュ判定の堅牢化
- `_get_global_viewer_summary()` にキャッシュ取得ロック（`_SUMMARY_CACHE_LOCK`）とは別の single-flight 計算ロック（`_SUMMARY_COMPUTE_LOCK`）による Double-Checked Locking を導入し、フロントエンドの並列リクエスト（`?recommended_only=true&limit=100` と `?limit=200`）がキャッシュミス時に同一集計を二重実行する Thundering Herd を防止する。
- `ViewerSummarySnapshot` が存在する場合は PK 1 行 `SELECT`（< 1ms）のみで返却し、未作成時のみフォールバック計算を行う（非テスト環境ではフォールバック計算結果を自動で `ViewerSummarySnapshot` に永続化して次回以降を 1 行 `SELECT` 化する）。
- `_get_summary_cache_ttl_seconds()` のテスト自動バイパス判定を `"pytest" in sys.modules` から `os.environ.get("PYTEST_CURRENT_TEST")` ベースへ変更し、本番環境で依存ライブラリの間接 import 等により意図せず TTL が 0 秒へ落ちる事故を防止する。



