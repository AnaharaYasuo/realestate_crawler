# Issue #1579: 差分クエリのDB切断(MySQL 2013)自動再接続および完了待機ワーカータイムアウト適正化 仕様書

## 1. 概要 (Overview)
クローリング実行において、以下の2点の異常終了パターンが発生していた。
1. **差分チェック時の DB 切断 (MySQL 2013 / 2006)**:
   長時間の Playwright 探索等でアイドル状態となった DB コネクションに対して差分クエリ（`_query_existing_records_sync`）を実行した際、ProxySQL または Cloud SQL のアイドルタイムアウトにより `django.db.utils.OperationalError: (2013, 'Lost connection to server during query')` が発生し、プロセス全体がクラッシュ（Exit Code: 1）する。
2. **完了待機ワーカータイムアウトによる 2 時間（7200秒）ハング**:
   全物件のクロール・DB保存がほぼ完了した後の最終待機処理（`_wait_for_active_fire_and_forget_threads`）において、残存 1〜2 本の Future/Thread がネットワーク待ちや Playwright ナビゲーション等でスタックした際、固定の 7200 秒（2時間）までブロックされ、親プロセスが `TimeoutError`（Exit Code 1 / hung_timeout）で異常終了する。

本仕様書は、上記2点に対する自動復旧機構および安全なタイムアウトドレイン機構を定義する。

---

## 2. 差分クエリ DB 自動再接続仕様 (DB Auto-Reconnect on Query)

### 2.1 対象箇所
- `src/crawler/package/api/differential.py`
  - `_query_existing_records_sync(model_class, urls)`

### 2.2 再接続・リトライロジック
- `_query_existing_records_sync` の実行処理を保護し、`django.db.OperationalError` や `django.db.DatabaseError` が発生した際、エラーメッセージに `2013`, `2006`, `lost connection`, `server has gone away` 等の一時切断コードが含まれているかを判定。
- 一時切断と判定された場合：
  1. `django.db.connection.close()` を呼び出して切断された既存コネクションを破棄。
  2. 警告ログを出力（`[Differential Crawl] DB connection lost (MySQL 2013/2006). Reconnecting and retrying once...`）。
  3. 1 回のみ同一クエリを再試行する。
  4. 再試行でも失敗した場合は、原則 1.1 に則り例外を再送出（安全のためフルクロールへのフォールバックは禁止）。

---

## 3. 完了待機ワーカータイムアウト適正化仕様 (Adaptive Worker Drain Timeout)

### 3.1 対象箇所
- `src/crawler/package/api/api.py`
  - `_get_fire_and_forget_drain_timeout()`
  - `_wait_for_active_fire_and_forget_threads(timeout=None)`

### 3.2 ドレインタイムアウト設計
- 通常時の最大待機時間は環境変数 `CRAWLER_FIRE_AND_FORGET_WAIT_TIMEOUT`（デフォルト `0.0` 秒＝無制限、Issue #2009 で経過時間ハード上限を撤廃）とする。進捗が継続している大規模クロール（健美家マンション・戸建等）を総経過時間だけで強制終了しないため。
- 新たに **ドレイン待機タイムアウト** `CRAWLER_FIRE_AND_FORGET_DRAIN_TIMEOUT`（デフォルト **300.0 秒 / 5分**）を導入する。
  - 親プロセス（キュー投入側）の探索処理が全て終了し、未完了の残存ワーカー数が設定値以下（例: `len(alive) <= 5` かつ進捗が一定時間変化しない場合、または残存数が減少しないまま `DRAIN_TIMEOUT` 秒経過した場合）に、不要な 2 時間のスタックを防止して未開始タスクをキャンセルし、安全に終了させる。
  - これにより、1,700件等の大量データ保存が完了した後の極小数のスタックによるジョブ全体の異常終了・2時間遅延を撲滅する。

---

## 4. テスト計画 (TDD)
1. `src/crawler/tests/unit/test_differential_db_reconnect_1579.py`:
   - `_query_existing_records_sync` が最初の実行で `OperationalError(2013, 'Lost connection')` を発生させた際、`connection.close()` が呼ばれ、再試行されて正常な結果が返ること。
   - 2 回連続で失敗した場合は `OperationalError` が再送出されること。
2. `src/crawler/tests/unit/test_fire_and_forget_drain_timeout_1579.py`:
   - ドレインタイムアウト設定値の読み取りテスト。
   - 残存タスクがスタックした場合に、長時間の 7200 秒ではなくドレイン猶予時間で安全に終了すること。

---

## 5. 関連ポリシー永続化
- `.agents/policies/crawler_and_parser_policy.md` に原則 2.8（差分判定時のDB切断自動再接続）および 2.9（探索完了後の残存ワーカードレインタイムアウト）として明文化。

---

## 6. Issue #2032 拡張: ProxySQL 9001 / MySQL 2027 段階的リトライおよび 0件検索ページ誤エラー抑制
- **DB自動再接続拡張 (`src/crawler/package/api/differential.py`)**:
  - Cloud SQL 定期メンテナンス再起動時に発生する `2027 (Received malformed packet)` および ProxySQL の `9001 (Max connect timeout reached while reaching hostgroup 0)`・`2002` を `_DB_RECONNECT_KEYWORDS` に追加。
  - `_query_existing_records_sync` のリトライを 1回即時リトライから **段階的バックオフ（5s → 15s → 30s → 60s、計最大5回試行）** に拡張し、数十秒のメンテナンス再起動を跨いで安全に継続できるようにする。
- **0件検索ページの誤エラー抑制 (`src/crawler/package/api/api.py`)**:
  - 中間ページのパース結果が 0件の場合、HTML 本文に明示的な 0件検索マーカー（`見つかりませんでした` / `該当する物件はありません` 等）が含まれていれば正常な 0件ページとして `info` ログのみ出力し、`FetchOrParseError` テレメトリとして誤記録しない。




## `DbLivenessMonitor` への ProxySQL IAP トンネル自動復旧の汎用化（Issue #2115）
- 健美家クローラー向けに導入されていた `_ensure_proxysql_tunnel_ready()`（`proxysql-instance-prod` 起動および `127.0.0.1:6033` IAP トンネル自動再構築）を、`src/crawler/scripts/ops/run_all_crawlers.py` の `DbLivenessMonitor` にも汎用適用する。
- ローカル ProxySQL エンドポイント（`127.0.0.1:6033` / `localhost:6033`）で連続疎通失敗が閾値に達した際、即座に全クローラーを Fast-Fail 停止する前に自動復旧を1回試行し、再疎通に成功すれば `consecutive_failures` をリセットして全社のバッチ実行を継続する。復旧後も疎通不可の場合のみ従来通り Fast-Fail 停止する。


---

## ProxySQL VM 起動時の `ZONE_RESOURCE_POOL_EXHAUSTED` フォールバック仕様 (Issue #2159)

GCE `proxysql-instance-prod`（`asia-northeast1-a`）の起動時にゾーンリソース枯渇（`ZONE_RESOURCE_POOL_EXHAUSTED`）が発生した場合、以下の共通フォールバックを適用する。

- **対象箇所**:
  - `src/crawler/package/utils/gcp_resources.py` (`_execute_instance_action` / `_set_instance_machine_type`)
  - `src/crawler/package/api/kenbiya.py` (`_start_proxysql_vm_if_needed`)
  - `src/crawler/scripts/ops/run_ttl_expired_recrawl.py` (`LocalProdInfraContext._ensure_proxysql_running`)
- **動作**:
  1. `start` 実行結果に `ZONE_RESOURCE_POOL_EXHAUSTED` が含まれる場合、マシンタイプを `e2-small`（`zones/<zone>/machineTypes/e2-small`）へ切り替える。
  2. マシンタイプ切替成功後、起動を **1回だけ** 再試行する。
  3. `e2-small` でも枯渇（または起動失敗）した場合は、それ以上リトライせずエラー終了（`False` 返却 / `RuntimeError` 送出 / 復帰中断）とする。


---

## `validate_data.py` の `PropertyEvaluation` 保存時 MySQL ロック競合（1205 / 1213）耐性強化仕様 (Issue #2202 / #1884)

Cloud Run の定期メンテナンス（pause / resume）直後や並列クローラーとの競合により、`src/crawler/scripts/maintenance/validate_data.py` の `_save_eval_with_retry()` で `django.db.utils.OperationalError: (1205, 'Lock wait timeout exceeded; try restarting transaction')` が発生し、`Step 1/5: Scraping Data Validation & Automated Cleansing` および後続の ML パイプライン・割安物件通知配信全体が停止する事象を防ぐため、以下の仕様を適用する。

- **対象箇所**:
  - `src/crawler/scripts/maintenance/validate_data.py` (`_safe_reset_connection`, `_is_lock_contention_error`, `_save_eval_with_retry`, `validate_data`)
- **動作**:
  1. `OperationalError` 発生時は `close_old_connections()` に加えて `connection.close()` を明示実行し、残留セッションや不整合トランザクションを確実に破棄して再接続する。
  2. `_save_eval_with_retry` の既定リトライ回数を `max_retries=5` とし、MySQL ロック競合（`1205` / `1213` / `lock wait timeout` / `deadlock`）時は指数バックオフ（`min(1.0 * (2 ** attempt), 16.0)` 秒）、その他の一時エラーは `0.5 * (attempt + 1)` 秒で再試行する。
  3. `validate_data()` の結果保存ループにおいて、リトライ上限を超えた単一レコードの保存失敗（`OperationalError`）では即座にパイプライン全体を停止せず、エラーログを出力して残りのレコード保存および後続ステップ（ML推論・割安物件通知配信）を継続する。
  4. DB 全体障害を黙殺しないよう、連続保存失敗数が閾値（`MAX_CONSECUTIVE_SAVE_ERRORS = 10`）に達した場合は `OperationalError` を再送出して停止する。


---

## `run_ml_pipeline.py` の `gh` CLI 不在環境における `sync_auto_heal_issues.py` 安全スキップ仕様 (Issue #2206)

Cloud Run コンテナ実行環境には GitHub CLI (`gh`) が導入されていないため、`run_ml_pipeline.py` から `sync_auto_heal_issues.py` を無条件に実行すると毎回 `FileNotFoundError: [Errno 2] No such file or directory: 'gh'`（`Exit Code: 1`）が Cloud Logging に `ERROR` として出力される。

- **対象箇所**: `src/crawler/scripts/ops/run_ml_pipeline.py` (`_can_sync_github_issues`)
- **動作**: `shutil.which("gh")` が `None` の場合は `sync_auto_heal_issues.py` の実行を `INFO` ログ出力の上でスキップし、不要な `ERROR` ログおよび `Exit Code: 1` を抑止する（GitHub Issue 同期は `gh` CLI が存在するローカル／CI 側の Daily Auto-Heal Issue Solver が GCS 最新テレメトリから実行する）。

---

## `recrawl_anomalies.py` の DB 一時切断（MySQL 2013/2006）自動再接続リトライ仕様 (Issue #2329)

Cloud Run Job `realestate-recrawl-anomalies-prod` の起動直後や ProxySQL/Cloud SQL の瞬間切断により、`src/crawler/scripts/maintenance/recrawl_anomalies.py` の `fetch_assigned_targets()` で `MySQLdb.OperationalError: (2013, 'Lost connection to server during query')` が発生してジョブ全体がクラッシュし、修復済みパーサーの異常物件再クロールが完了しない事象を防ぐため、以下の仕様を適用する。

---

## `package/ml/training/data_loader.py` の DB 一時切断（MySQL 2013/2006）自動再接続リトライ仕様 (Issue #2702)

Cloud Run Job `realestate-ml-pipeline-prod` の `Step 2/5: ML Model Re-Training` 実行中に、ProxySQL / Cloud SQL の瞬間切断により `MySQLdb.OperationalError: (2013, 'Lost connection to server during query')` が発生し、`train.py` が Exit Code 1 で失敗する事象を防ぐため、以下の仕様を適用する。

- **対象箇所**: `src/crawler/package/ml/training/data_loader.py`（`_execute_with_db_retry`, `get_evaluation_and_duplicate_caches`, `_collect_records_from_single_model`, `_process_model_chunk`）
- **動作**:
  1. DB クエリ実行時に `OperationalError` / `InterfaceError` が発生した場合、`close_old_connections()` および `connection.close()` で破損コネクションを破棄する。
  2. 指数バックオフ（`base_delay * (2 ** attempt)`、既定最大 3 回試行）を挟んでクエリを再試行する。
  3. 最大試行回数を超過した場合は例外を再送出する。

---

## `validate_data.py` の Dirty Check ＆ `bulk_update` 高速化および `--skip-validate` 仕様 (Issue #2713)

`validate_data.py` が 50,000 件超の `PropertyEvaluation` を 1 件ずつ直列 `save()` することで約 70 分を要していたボトルネックを解消するため、以下の仕様を適用する。

- **対象箇所**:
  - `src/crawler/scripts/maintenance/validate_data.py`（`_has_eval_changed`, `_bulk_update_evals_with_fallback`, `validate_data`）
  - `src/crawler/scripts/ops/run_ml_pipeline.py`（`--skip-validate` オプション）
- **動作**:
  1. **Dirty Check**: バリデーション前後の対象フィールド（`is_published`, `delisted_at`, `needs_recrawl`, `needs_parser_fix`, `data_quality_issue`, `heal_status`, `first_stage_predicted_price`, `second_stage_predicted_price`, `dcf_theoretical_price`, `is_first_stage_passed`）を比較し、値が変わっていない既存レコードは DB 保存を完全にスキップする。
  2. **一括更新 (`bulk_update`)**: 変更があった既存レコードは共通定数 `EVAL_DB_WRITE_BATCH_SIZE`（`package.ml.constants`、原則 `100`）のチャンク単位で `PropertyEvaluation.objects.bulk_update(..., batch_size=EVAL_DB_WRITE_BATCH_SIZE)` を実行する。チャンク単位で `OperationalError` が発生した場合のみ、該当チャンクを個別の `_save_eval_with_retry()` へフォールバックする。
  3. **`--skip-validate`**: `run_ml_pipeline.py --skip-validate` 指定時は Step 1/5（データ検証）をスキップし、Step 2/5（ML モデル再学習）から迅速に開始できる。

---

## `data_loader.py` の `PropertyEvaluation` キーセットページネーション単一走査化 (Issue #2722)

`get_evaluation_and_duplicate_caches()` 内の `_load_invalid_urls()` が 4 条件 `OR` の単一 SQL で `PropertyEvaluation` 全件をフルスキャンし、ProxySQL のクエリタイムアウト（`MySQL 2013: Lost connection to server during query`）で毎回失敗していた問題を解消するため、以下の仕様を適用する。

- **対象箇所**: `src/crawler/package/ml/training/data_loader.py`（`get_evaluation_and_duplicate_caches`, `_fetch_eval_cache_chunk`）
- **動作**:
  1. `eval_map`・`duplicate_urls`・`invalid_urls` の 3 回の独立スキャンを、`pk__gt=last_pk` によるキーセットページネーション（`EVAL_CACHE_CHUNK_SIZE = 50_000` 件単位）の **1 回の PK 順走査**に統合する。
  2. `property_types` 指定時は `property_type__in=property_types` で絞り込み、各チャンクを `_execute_with_db_retry()` で保護する。

---

## `backfill_viewer_property_index.py` の JOIN+OR 分割および DB 一時切断リトライ仕様 (Issue #2753)

`Step 4.5b/5: ViewerPropertyIndex Sync (Daily 3-Tier Delta Sync)` 実行中に `MySQLdb.OperationalError: (2013, 'Lost connection to server during query')` が発生して失敗する事象を防ぐため、以下の仕様を適用する。

- **対象箇所**: `src/crawler/scripts/maintenance/backfill_viewer_property_index.py`（`_execute_with_db_retry`, `reconcile_delisted_viewer_index`, `_sync_queryset_in_chunks`, `increment_stale_days_on_market`）
- **動作**:
  1. `reconcile_delisted_viewer_index()` の `Q(evaluation__is_published=False) | Q(evaluation__duplicate_of__isnull=False)` を 2 つの個別条件クエリに分割して実行し、JOIN+OR フルスキャンによるタイムアウトを防止する。
  2. チャンク取得・更新クエリを `_execute_with_db_retry()` で保護し、`OperationalError` / `InterfaceError` 発生時は `close_old_connections()` + `connection.close()` 後に指数バックオフ（最大 3 回）で自動再試行する。

- **対象箇所**: `src/crawler/scripts/maintenance/recrawl_anomalies.py` (`fetch_assigned_targets`)
- **動作**:
  1. `django.db.utils.OperationalError` / `InterfaceError` 発生時、`close_old_connections()` および `connection.close()` を実行して切断済みセッションを破棄する。
  2. 最大 3 回（初回 + リトライ 2 回）まで指数バックオフ（1s, 2s）でクエリを再試行し、一時切断から自動復旧する。
  3. 上限超過時は原則 1.1 に則り例外を再送出する。
