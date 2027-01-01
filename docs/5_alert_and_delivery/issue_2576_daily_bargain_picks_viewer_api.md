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
  - **2層分離母集団（Issue #2696）**: `tab=daily_picks` / `pickup_track` 指定時は `is_slack_notified=True`（Slack 厳選・AI鑑定済）だけでなく、`site_pickup_selector.py` が付与したサイト用ピックアップ（`primary_pickup_track != ""`、絶対品質ライン × トラック内上位 `site_top_percentile`%・件数上限なし）も全件対象とする。
  - 各アイテムに `pickupTracks: string[]`、`primaryPickupTrack: string | null`、`isSlackNotified: boolean` を返却する（`isDailyPick` は `is_slack_notified || pickupTracks.length > 0`、`is_slack_notified=true` かつ `pickup_tracks` 未設定の過去データは `["asset_bargain"]` へ自動フォールバック）。
  - トラック別件数バッジはフロントエンド側で取得済みページ配列から直接算出するため、`summary.pickupTrackCounts`（全件集計）は Issue #2665 で廃止。
- `GET/PUT/PATCH /api/viewer/recommendation-filters`:
  - `config.tracks`（各トラックに `site_top_percentile` 既定 `5.0%` を含む）および `schema.tracks` / `schema.track_fields` を返却・保存対応する。

---

## 9. 未使用 `pickupTrackCounts` 全件集計廃止 ＆ 冗長単一 Boolean インデックス 3 本削除（Issue #2665）

2026-12-30 の本番タイムアウト調査（BFF 25 秒上限超過・API 56〜125 秒）の一次証跡に基づき、以下を最小変更で実施する（安易な新規インデックス追加・新テーブル追加は行わない）。

1. **未使用 `summary.pickupTrackCounts` および `_compute_pickup_track_counts()` の廃止**:
   - フロントエンド（`realestate_viewer`）はトラック別件数バッジを取得済みページ内配列から直接集計しており、`summary.pickupTrackCounts` を参照していない。
   - 過去累計 11,000 行の `pickup_tracks` JSON を毎回 DB から全件読み出していた `_compute_pickup_track_counts()` およびレスポンスの `summary.pickupTrackCounts` を完全廃止する（`docs/api/openapi.yaml` も同期）。
2. **冗長な単一カラム Boolean インデックス 3 本の削除（Migration `0081_drop_redundant_viewer_boolean_indexes`）**:
   - `ViewerPropertyIndex` の `is_published`, `is_anomaly`, `is_slack_notified` に付与されていた低カーディナリティ単一インデックス（`db_index=True`）を削除する。
   - これらが残ると MySQL 8.4 オプティマイザが既存複合インデックス（`vpi_daily_picks_idx` 等）を無視して `index_merge (Using intersect)` を誤爆し、テーブル行数の約 2 倍（56〜57 万行）を走査するため。
   - `SeparateDatabaseAndState` によりイントロスペクションで単一カラムインデックスのみを動的特定して冪等に `DROP INDEX` する。
3. **サマリーキャッシュの single-flight 排他制御 ＆ TTL 判定堅牢化**:
   - `_get_global_viewer_summary()` に `_SUMMARY_COMPUTE_LOCK` による Double-Checked Locking を導入し、並列リクエストのキャッシュミス重複実行（Thundering Herd）を防止する。
   - テスト自動バイパス判定を `"pytest" in sys.modules` から `os.environ.get("PYTEST_CURRENT_TEST")` へ変更し、本番環境で意図せず TTL が 0 秒に落ちる事故を防止する。

---

## 10. Expand-and-Contract 4 段階移行：`property_evaluation` SSOT 統合 ＆ 1 ヶ月ホットテーブル `viewer_active_property` 分離（Issue #2671〜）

経時的なデータ増加に耐え、フロントエンド API から肥大化する `property_evaluation`（永続履歴）および 105 個のサイト別原本テーブルへの直接参照を完全分離するため、以下の 4 段階で無停止移行する：

1. **Phase 1（Issue #2671 / 本仕様）**: `property_evaluation` を全社横断の永続マスター（SSOT）へ拡張。旧 `viewer_property_index` が単独で保持していた表示用属性および鮮度タイムスタンプ（`first_seen_at`, `latest_price_changed_at`）を追加・書き込み維持・安全バックフィルする。**旧 `viewer_property_index` および本番 API には一切触れない。**
2. **Phase 2**: フロント表示専用の新ホットテーブル **`viewer_active_property`** を最小インデックス 3 本（`PRIMARY(evaluation_id)`, `vap_daily_picks_idx`, `vap_score_idx`）で新設し、`property_evaluation` から「`is_published=1` かつ（`first_seen_at >= 30日前` OR `latest_price_changed_at >= 30日前`）」の行のみコピー（AI 鑑定レポートおよび `dcf_price_man` + `dcf_breakdown_json` ペア保存を含む）＋期限切れ自動 `DELETE`（仕分け済み含む）の並行同期を稼働。
3. **Phase 3**: フロント API（一覧・日次ピックアップ・件数シミュレーション・DCF 内訳）の参照先を `viewer_active_property` 単体へ切替（フラグで即時切り戻し可能）。
4. **Phase 4**: 本番安定確認後、旧 `viewer_property_index` テーブル・旧同期バッチ・旧コードを削除。

### 10.1 Phase 1: `PropertyEvaluation` SSOT 拡張仕様（Migration `0082_add_property_evaluation_ssot_fields`）
- **追加 28 カラム（新規インデックス追加ゼロ・MySQL 8.4 `ALGORITHM=INSTANT` 互換）**:
  - 鮮度タイムスタンプ（2 列）: `first_seen_at`（不変の初回取得日時）, `latest_price_changed_at`（最新価格変更日時）
  - 物件基本属性（17 列）: `property_name`, `price_man`, `prefecture`, `city`, `address`, `station_name`, `railway_line`, `walk_min`, `station_passenger_volume`, `structure`, `age_years`, `units`, `land_area_m2`, `building_area_m2`, `gross_yield_pct`, `annual_rent_man`, `current_status`
  - 派生評価・価格推移・異常/リスク属性（9 列）: `p10_discount_pct`, `land_sekisan_ratio_pct`, `days_on_market`, `price_drop_count`, `latest_price_drop_man`, `is_leasehold`, `is_anomaly`, `anomaly_reason`, `has_major_risk`
- **書き込み経路の維持（DRY 共通ヘルパー `package.ml.evaluation_ssot.populate_evaluation_ssot_fields`）**:
  - バルク ML 評価（`record_builder.py` / `persistence.py`）およびリアルタイム評価（`api.py`）で新 28 列を自動反映する。`first_seen_at` は既存値が存在する場合は上書きせず保持する。
  - `PropertyPriceHistory` 登録時（`api.py` および `run_ttl_expired_recrawl.py`）に該当 `PropertyEvaluation.latest_price_changed_at` を同時更新する。
- **既存データの安全バックフィル（`scripts/maintenance/backfill_property_evaluation_ssot.py`）**:
  - 旧 `viewer_property_index` は**読み取り専用**で参照し、チャンク単位（既定 1,000 件）で `property_evaluation` の新列へコピーする（`viewer_property_index` への書き込みは一切行わない）。
  - `property_price_history` から `latest_price_changed_at`・値下げ回数・直近値下げ額を補完し、`first_seen_at` が `NULL` の行は `days_on_market` 逆算・最古価格履歴・`analyzed_at` の優先順で補完する（30 分間隔 `PeriodicProgressReporter` 対応）。

### 10.2 Phase 2: 1 週間限定フロント専用テーブル `viewer_active_property` 新設 ＆ 並行同期仕様（Issue #2685, #2708 / Migration `0083_add_viewer_active_property`）
- **目的**: 経時的に増え続ける永続 SSOT（`property_evaluation`）からフロントエンド参照対象を切り離し、常に「公開中 かつ 初取得 1 週間（7 日）以内 OR 最新価格変更 1 週間（7 日）以内」のホットデータのみを保持する小規模・高速テーブルを運用する（Issue #2708 で 30 日 → 7 日へ絞り込み、アクティブ行数を約 64% 削減）。
- **抽出・保持ルール（厳格な行数有界化）**:
  - 対象条件: `is_published = 1 AND duplicate_of_id IS NULL AND (first_seen_at >= NOW() - 7d OR latest_price_changed_at >= NOW() - 7d)`（`ACTIVE_WINDOW_DAYS = 7`）
  - 削除条件: 1 週間（7 日）超過・掲載終了・重複統合となったレコードは仕分け状態に関わらず同期時に `DELETE` する（永続履歴は `property_evaluation` 側に恒久保持）。
- **保持カラム**:
  - `property_evaluation`（SSOT）からの表示属性・評価値・リスクフラグ・日次ピックアップ属性・鮮度タイムスタンプ（`first_seen_at`, `latest_price_changed_at`）をコピー保持。
  - **AI 鑑定レポート 10 列のコピー保持**: `ai_evaluation_summary` 〜 `danchou_comment` を内包し、Phase 3 以降フロント API が `property_evaluation` へ `JOIN`／直接参照しない構成を実現する。
  - **DCF 理論価格のコピー保持 ＆ 詳細内訳のオンデマンド算出（Issue #2756）**:
    - 一覧表示用の `dcf_price_man` のみ `PropertyEvaluation.dcf_theoretical_price` から軽量コピーし、4.5 KB/行（InnoDB LOB で最大 16 KB/行）の展開済み 10 年配列 `dcf_breakdown_json` はバッチ／即時同期で**事前生成・保存しない**（既定 `with_dcf_breakdown=False`、`dcf_breakdown_json=None`）。これにより `viewer_active_property` 容量を `651.67 MB → 約 30〜40 MB` へ約 1/18 に圧縮し、`db-f1-micro` の Buffer Pool（51 MB）に収まるホットテーブル構造を維持する。
- **最小インデックス設計（計 3 本厳守・単一カラム `db_index=True` 全面禁止）**:
  1. `PRIMARY (evaluation_id)`
  2. `vap_daily_picks_idx (is_anomaly, is_site_pickup, is_slack_notified, slack_notified_at, total_investment_score)`（Issue #2732 で `is_site_pickup` 等価検索＋ソート完全カバーへ最適化）
  3. `vap_score_idx (is_anomaly, total_investment_score)`
- **初回 ＆ 日次同期の高速化アーキテクチャ（Issue #2708, #2756）**:
  - **元サイトテーブル参照・DCF 一括再計算の完全廃止**: 既定同期（`with_dcf_breakdown=False`）では `PropertyEvaluation` からの純コピーのみを行い、元 105 テーブルへの参照・DCF 再計算・LOB 書き込みをゼロ化する。
  - **2-Pass 軽量 PK ウィンドウ差分スキャン**:
    1. Pass 1: 既存 `viewer_active_property` の軽量フィンガープリント（`evaluation_id`, `synced_at`, `price_man`, `dcf_price_man`, `is_slack_notified`, `is_anomaly`, `total_investment_score`, `has_ai_summary` — `dcf_breakdown_json` には一切触れない）を一括取得。
    2. Pass 2: `property_evaluation` を読み取り専用 PK ウィンドウ（`PK_SCAN_WINDOW_SIZE = 10,000`）で軽量列のみ走査し、未変更の既存行は全列取得・DB 書き込みを完全スキップ（`skipped_unchanged` 計上）。
    3. Pass 3: 差分発生行（`dirty_ids`）のみ PK 直接参照で `EVAL_DB_WRITE_BATCH_SIZE = 100` 件単位に Upsert。
    4. Pass 4: 対象外（7 日超過・非公開・重複）行を `100` 件単位でチャンク `DELETE` パージし、接続リフレッシュ＋MySQL 2006/2013 リトライ付きで `site_pickup_tracks` を再計算。
- **並行同期配線**:
  - 同期モジュール: `package.ml.viewer_active_sync`（`sync_viewer_active_properties`, `sync_viewer_active_property_for_evaluation`）
  - バッチ CLI: `scripts/maintenance/sync_viewer_active_properties.py`（既定で DCF 内訳事前生成なし、30 分間隔 `PeriodicProgressReporter` 準拠）
  - `run_ml_pipeline.py` では、フロント参照正本である `sync_viewer_active_properties.py`（Step 4.5a）を旧 `viewer_property_index` 同期（Step 4.5b）より**先に**実行し、3 時間ジョブ上限内での確実な完走を保証する。また `send_recommendations.py`（日次ピックアップ配信直後の即時同期）へも配線。
  - **DB 書き込みバッチサイズ統一規約（Issue #2691）**: `db-f1-micro`（RAM 614 MB / Buffer Pool 51 MB）上での過大な 1 SQL パケットおよびロック競合を防ぐため、`viewer_active_property` 同期・SSOT バックフィル・各種マスタ取込・メンテナンススクリプトの DB 一括書き込み（`bulk_create` / `bulk_update` / チャンク削除）は全ファイル共通で **`EVAL_DB_WRITE_BATCH_SIZE = 100`** を既定値とする。

### 10.3 Phase 3: フロント API の参照先切替 ＆ 即時ロールバック安全弁（Issue #2685, #2756 / `VIEWER_READ_SOURCE`）
- **参照先解決（`resolve_viewer_read_source()`）**:
  - `VIEWER_READ_SOURCE=auto`（既定）: `viewer_active_property` に 1 件以上存在すれば自動的に新テーブルを参照し、初回同期前の空状態の間だけ旧 `viewer_property_index` へ無停止フォールバックする。
  - `VIEWER_READ_SOURCE=active`: 新テーブル `viewer_active_property` を強制参照。
  - `VIEWER_READ_SOURCE=legacy`: 緊急時にコード再デプロイ不要で Cloud Run 環境変数のみで旧 `viewer_property_index` へ即時切り戻し。
- **`property_evaluation` への一覧時直接参照ゼロ化 ＆ 詳細 DCF 内訳のオンデマンド算出**:
  - `GET /api/viewer/properties`（一覧・日次ピックアップ・サマリー）および `POST /api/viewer/properties/count` は `ViewerActiveProperty` 単体を参照し、AI レポートもコピー済み列から直接返却する（`select_related("evaluation")` 廃止）。
  - `GET /api/viewer/properties/<id>/dcf-breakdown` は個別物件の詳細画面を開いたときだけオンデマンドで参照キャッシュ（`_preload_dcf_reference_caches`）＋`evaluate_dcf_with_breakdown()` を 1 件実行して決定論的な 10 年計算内訳を返却する（事前保存済み JSON がある場合は引き続きそのまま返却）。

### 10.4 ピックアップ検索の高速化（`is_site_pickup` フラグ）＆ むやみに `COUNT(*)` を発行しない設計（Issue #2732 / Migration `0086_add_viewer_active_is_site_pickup`）
2026-12-31 の本番タイムアウト障害（BFF 25 秒 504 / API 64〜258 秒 / MySQL 2013）の一次証跡（Cloud SQL `db-f1-micro` の `innodb_buffer_pool_size = 51 MB` に対し `viewer_active_property = 651.67 MB`）に基づき、以下の根本対策を恒久仕様とする：

1. **Boolean フラグ `is_site_pickup` の導入と `OR NOT (primary_pickup_track = '')` 撤廃**:
   - `ViewerActiveProperty` に `is_site_pickup = BooleanField(default=False)` を追加し、`viewer_active_sync.py` および `site_pickup_selector.py` で同期・ピックアップ更新時に必ず `is_site_pickup = bool(is_slack_notified or primary_pickup_track)` を維持する。
   - `vap_daily_picks_idx` を `(is_anomaly, is_site_pickup, is_slack_notified, slack_notified_at, total_investment_score)` へ張り替えることで（計 3 本のインデックス総数制約は維持）、`tab=daily_picks` / `recommended_only=true` クエリを `WHERE is_anomaly = 0 AND is_site_pickup = 1 ORDER BY is_slack_notified DESC, slack_notified_at DESC, total_investment_score DESC, evaluation_id DESC LIMIT N` の単純等価条件＋完全インデックススキャン（`Using filesort` ゼロ）とする。
   - 旧 `viewer_property_index` ロールバック経路のみ後方互換のため従来の `OR` 条件を保持する。
2. **一覧クエリでの巨大 LOB / JSON カラム `.defer()` 徹底**:
   - 一覧 API（`query_viewer_properties_indexed`）では常に `dcf_breakdown_json` を `.defer("dcf_breakdown_json")` で除外し、さらに通常一覧（`is_daily_picks_mode=False`）では AI 鑑定レポート 10 列も `.defer(...)` で除外する。
   - `count_properties_for_profile`（`POST /api/viewer/properties/count`）も判定に必要な軽量列のみ `.only(...)` で読み出し、巨大 JSON / TEXT 列の無駄な I/O を遮断する。
3. **むやみに `COUNT(*)` を発行しないアプリ設計（ゼロ `COUNT(*)` 原則）**:
   - フロントエンド（`realestate_viewer`）は件数バッジを取得済み `items` 配列からクライアント側で算出しているため、`GET /api/viewer/properties` 実行時に毎リクエスト 4 本の DB 集計クエリ（`_get_global_viewer_summary`）を走らせ `_SUMMARY_COMPUTE_LOCK` で並列リクエストをブロックする仕組みを既定で完全廃止する。
   - `query_viewer_properties_indexed` の `summary`（`unreviewedCount`, `priceDroppedCount`, `nearPassCount`, `quarantinedAnomalyCount`, `dailyPicksCount`, `todayDailyPicksCount`, `latestSlackNotifiedAt`）は **取得済みページ配列からメモリ内で O(N) 算出**し、`GET /api/viewer/properties` における DB `COUNT(*)` クエリ発行回数を **0 回** とする（レスポンス JSON 契約のキー・型は 100% 後方互換維持）。

### 10.5 `dcf_breakdown_json` 事前保存廃止によるテーブル 651 MB 肥大解消（Issue #2756）
- 2026-12-31 の本番 DB 実測で `viewer_active_property` が `651.67 MB`（平均行長 25,375 B、`dcf_breakdown_json` 平均 4,545 B/行）まで膨張し、Step 4.5a に 51.6 分を要していた問題を根治するため、`dcf_breakdown_json` のバッチ／即時事前生成を既定無効化（`None` 保存）し、詳細画面アクセス時のオンデマンド算出へ統一する。
- 既存本番レコードの `dcf_breakdown_json` は 100 件チャンクで `NULL` 化＋テーブル領域回収（オンラインリビルド）を行い、`viewer_active_property` を Buffer Pool（51 MB）に収まる本来の軽量サイズ（約 30〜40 MB）へ縮小する。

### 10.6 Phase 4: 旧 `viewer_property_index` の完全廃止 ＆ `viewer_active_property` 単一正本化（Issue #2775, #2783）
- **背景**: 2027-01-01 05:10 JST の本番 ML パイプラインで `Step 4.5a (ViewerActiveProperty 7d Sync)` が 66,557 件 Upsert＋ピックアップ再集計込みで 699 秒完走、直近 10 時間の API エラー 0 件（0.38〜1.00 秒）を確認。一方、旧 `Step 4.5b (ViewerPropertyIndex Sync)` が唯一の失敗要因であり、約 365.8 MB の DB 領域を不要占有していた。
- **ゼロダウンタイム 2 段階廃止**:
  1. **Step 1（Issue #2775 / PR #2779 / Deploy Run `53060517993` 完了: 参照・書き込みの完全撤去）**: `run_ml_pipeline.py`（Step 4.5b 削除）、`send_recommendations.py`（旧同期削除）、`viewer_service.py` / `site_pickup_selector.py`（`ViewerActiveProperty` 単一正本化）を本番反映し、全ランタイムの `viewer_property_index` アクセスをゼロ化。共通正規化ヘルパーは `package.ml.viewer_field_helpers` へ分離した。
  2. **Step 2（Issue #2783: モデル・旧スクリプト削除 ＆ `DROP TABLE viewer_property_index`）**:
     - `package/models/viewer.py` から `ViewerPropertyIndex` モデルを削除し、`viewer_index_sync.py` / `backfill_viewer_property_index.py` および専用テスト・`run_ml_pipeline.py` / `backfill_property_evaluation_ssot.py` の残存 VPI コードを完全削除。
     - `scripts/generate_swagger_spec.py` と `docs/api/openapi.yaml` の説明を `ViewerActiveProperty` 正本へ同期。
     - 冪等マイグレーション `package/migrations/0087_drop_viewer_property_index.py`（`atomic = False` / `SeparateDatabaseAndState(DeleteModel("ViewerPropertyIndex"))` + `DROP TABLE IF EXISTS viewer_property_index`）により本番 DB から旧テーブルを安全削除し、約 365.8 MB を解放する。
