# スケジュール実行ジョブ一覧・依存関係・衝突整理

本ドキュメントは、本リポジトリで稼働している**すべての定期実行ジョブ**（Google Cloud / ローカル端末 Sidecar / GitHub Actions）の実行時刻・実行環境・依存関係・および発見された依存関係／時間衝突とその是正方針をまとめた正本（SSOT）です。

---

## 1. 日次処理フロー・依存関係図（JST）

```mermaid
flowchart TD
    subgraph CloudNight["Google Cloud (深夜〜早朝)"]
        C1["01:00 JST<br/>realestate-crawler-daily-prod<br/>(Cloud Workflows → crawler_pipeline_job)"]
        C2["05:10 JST<br/>realestate-ml-pipeline-daily-prod<br/>(train.py / Stage1・Stage2 推論 / リコメンド)"]
        C3["07:30 JST<br/>教師シート出力 (export_pickups_to_sheet.py)<br/>上位200件 → EstateScope_Pickup_Teacher_Loop"]
        C4["07:40 JST<br/>stage2_image_batch_job<br/>(Cloudサイト画像取得 + Gemini 無料枠/Batch API解析)"]
        C5["毎時 :00<br/>realestate-safety-net-daily-prod<br/>(ProxySQL / NAT 停止監視)"]
        C6["5分毎<br/>realestate-api-healthcheck-prod<br/>(/health OIDC監視)"]
    end

    subgraph LocalPC["ローカル端末 (Sidecar Automation)"]
        L1["07:00 JST<br/>daily-local-stage2-image-fetch<br/>(ローカル必須サイト画像取得 → GCS保存)"]
        L2["09:00 JST<br/>daily-pickup-teacher-loop<br/>(教師フィードバック参照・コード改善)"]
        L3["15:00 JST (〜17:45)<br/>daily-ttl-expired-recrawl<br/>(14日TTL経過物件再クロール)"]
        L4["18:00 JST<br/>daily-kenbiya-crawl<br/>(健美家・athome 等ローカルクロール)"]
        L5["08:30 JST<br/>daily-auto-heal-issue-solver<br/>(Issue/Cloud Logging 自動修復)"]
    end

    subgraph GHA["GitHub Actions (CI / 監査)"]
        G1["07:15 / 08:20 JST<br/>sync-auto-heal-issues.yml"]
        G2["09:00 JST (日次)<br/>snyk.yml / dependabot-automerge.yml"]
        G3["3時間毎 :23<br/>auto-release-pr.yml"]
        G4["月曜 09:00 JST<br/>prowler-gcp-audit.yml"]
        G5["日曜 18:00 UTC (月曜 03:00 JST)<br/>codeql.yml"]
    end

    C1 -->|"新着・更新データ"| C2
    C2 -->|"Stage 1 通過・Stage 2 推論済"| C3
    C2 -->|"is_first_stage_passed"| L1
    C2 -->|"is_first_stage_passed"| C4
    L1 -->|"GCS 画像保存済"| C4
    C4 -.->|"翌日反映 (DB保存済画像特徴量)"| C2
    C3 -->|"review_queue 更新"| L2
    C2 -->|"ログ・異常検知"| G1
    G1 -->|"auto-heal Issue"| L5
```

---

## 2. 定期実行ジョブ一覧表

### 2.1 Google Cloud（Cloud Scheduler / Workflows / Cloud Run Jobs）

| 実行時刻 (JST) | Cron (UTC / TZ) | ジョブ名 / 定義箇所 | 実行環境 | 主な役割 | 前提・依存先 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **01:00** | `0 16 * * *` (UTC) | `realestate-crawler-daily-prod` (`terraform/scheduler.tf`) | Cloud Workflows → Cloud Run Job | 日次クロール（クラウド可能サイト） | ProxySQL 起動 |
| **05:10** | `10 20 * * *` (UTC) | `realestate-ml-pipeline-daily-prod` (`terraform/scheduler.tf`) | Cloud Run Job (`ml_pipeline_job`) | 学習 (`train.py`)・Stage 1/2 バルク推論 (`bulk_predict_second_stage` 配線済)・Stage 2 完了ゲート付きリコメンド配信・Stage 2 GCS 候補キュー日次生成 (`--build-queue`) | 01:00 クロール完了（最大4h上限） |
| **07:30** | `30 22 * * *` (UTC) | `realestate-teacher-sheet-export-daily-prod` (`terraform/scheduler.tf`) | Cloud Run Job (`teacher_sheet_export_job`) | Stage 1 通過上位200件（`--slack-limit 40 --site-limit 160`、Stage 2 完了優先）を `review_queue` へ出力（ProxySQL オンデマンド起動対応） | 05:10 `ml_pipeline_job` 完了（実測 〜07:13 JST） |
| **07:40** | `40 22 * * *` (UTC) | `realestate-stage2-image-batch-daily-prod` (`terraform/scheduler.tf`) | Cloud Run Job (`stage2_image_batch_job`) | Cloud サイト画像取得（GCS 候補キュー＋会社別分割フォールバック）+ Gemini 無料枠優先 & Batch API (50% OFF) 解析 + 実土地面積 OpenCV 補正 + `bulk_predict_second_stage` 推論反映（ProxySQL オンデマンド起動対応） | 05:10 Stage 1 確定・キュー生成 / 07:00 ローカル画像保存 / 07:30 教師出力 |
| **毎時 :00** | `0 * * * *` (UTC) | `realestate-safety-net-daily-prod` (`terraform/scheduler.tf`) | Cloud Run Job | 無稼働時の ProxySQL / NAT 自動停止 | 常時監視 |
| **5分毎** | `*/5 * * * *` (Asia/Tokyo) | `realestate-api-healthcheck-prod` (`terraform/scheduler.tf`) | Cloud Run Service (`/health`) | `realestate-api` の OIDC 死活監視 | なし |

### 2.2 ローカル端末（Antigravity Sidecar Automations）

| 実行時刻 (JST) | Cron (`Asia/Tokyo`) | Sidecar 名 | 対応スキル（`.agents/skills/`） | 状態 | 主な役割 | 前提・依存先 |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **07:00** | `0 7 * * *` | `daily-local-stage2-image-fetch` | `local-stage2-image-fetch` *(新規)* | ON | ローカル必須 10 社（`kenbiya`, `athome`, `homes`, `smtrc`, `keikyu`, `reguide`, `ietan`, `haseko`, `adcast`, `toho`）の画像取得 → 512px JPEG 圧縮 → GCS 保存 | 05:10 Stage 1 確定 |
| **08:30** | `30 8 * * *` | `daily-auto-heal-issue-solver` | `local-auto-heal-issue-solver` *(新規 / `auto-healing` 連携)* | ON | auto-heal Issue・Cloud Logging エラーの一括修復 & `production` マージ | `sync-auto-heal-issues.yml`（08:20 パス完了後） |
| **09:00** | `0 9 * * *` | `daily-pickup-teacher-loop` | `pickup-teacher-loop` *(既存再利用)* | STOPPED | 教師スプレッドシートのフィードバック参照・改善サイクル | 教師シート出力（07:30 完了後） |
| **15:00** (〜17:45) | `0 15 * * *` | `daily-ttl-expired-recrawl` | `daily-ttl-recrawl` *(クラウド用スキル再利用)* | OFF | 14日 TTL 経過物件のローカル本番再クロール（完了後 ProxySQL 停止） | ProxySQL 空き |
| **18:00** | `0 18 * * *` | `daily-kenbiya-crawl` | `local-daily-crawlers` *(新規)* | ON | Phase 2（健美家 TTL 再クロール）+ Phase 3（`homes`/`smtrc`/`keikyu`/`reguide`）並列、続けて Phase 3a（`athome`）・Phase 1（健美家 5 種別並列） | ProxySQL / PPPoE 空き |

> 備考: 2027-01-02 調査時点で、Windows タスクスケジューラ（非 Microsoft 系）および WSL cron に本リポジトリの運用スケジュールは 0 件。

### 2.3 GitHub Actions（`.github/workflows/`）

| 実行時刻 (JST) | Cron (UTC) | ワークフロー | 主な役割 |
| :--- | :--- | :--- | :--- |
| **07:15 / 08:20** | `15 22 * * *`, `20 23 * * *` | `sync-auto-heal-issues.yml` | 05:10 ML パイプライン後の異常同期（Issue 起票） |
| **09:00** | `0 0 * * *` | `snyk.yml` | 日次脆弱性スキャン |
| **09:00** | `0 0 * * *` | `dependabot-automerge.yml` | Dependabot PR 自動マージ |
| **3時間毎 :23** | `23 */3 * * *` | `auto-release-pr.yml` | `master` → `production` リリース PR 自動作成 |
| **月曜 03:00** | `0 18 * * 0` | `codeql.yml` | 週次 CodeQL セキュリティ解析 |
| **月曜 09:00** | `0 0 * * 1` | `prowler-gcp-audit.yml` | 週次 GCP セキュリティ監査 |

---

## 3. 発見された依存関係・時間衝突と推奨修正

| # | 問題点 | 影響 | 推奨される修正 |
| :--- | :--- | :--- | :--- |
| **1** | **教師シート出力（`export_pickups_to_sheet.py`）に定期スケジュールが未登録** | `09:00 JST` の `daily-pickup-teacher-loop` が古いシートを参照してしまう | **是正済**: Cloud Scheduler `realestate-teacher-sheet-export-daily-prod` を **06:00 JST**（`0 21 * * *` UTC）で追加 |
| **2** | **`daily-ttl-expired-recrawl`（15:00〜18:30 JST）と `daily-kenbiya-crawl`（18:00 JST）が 30 分重複** | ProxySQL の停止・起動やローカル回線／PPPoE の衝突リスク | **是正済**: `daily-ttl-expired-recrawl` の終了上限（`--stop-at-jst`）を **`17:45`** に前倒し |
| **3** | **`daily-auto-heal-issue-solver`（03:30 / 07:30 JST）のタイミングが上流と噛み合っていない** | `03:30` はクロール中・`07:30` は `sync-auto-heal-issues.yml`（08:20 パス）より前、`07:00`/`07:30` 画像バッチとも重複 | **是正済**: **`08:30 JST`**（`CRON_TZ=Asia/Tokyo 30 8 * * *`）の 1 回実行へ集約 |
| **4** | **`stage2_image_batch_job` に `GEMINI_FREE_TIER_API_KEY` が未配線** | 無料枠優先でなく有料枠へ落ちる恐れ | **是正済**: Issue `#2817` にて Secret Manager (`realestate-gemini-free-tier-api-key-prod`) を Terraform で配線 |


---

## 4. Gemini API キー優先利用・指数バックオフ・自動フォールバック（Issue #2820）

- 共通ヘルパー: `src/crawler/package/utils/gemini_client.py`
- 挙動:
  1. `GEMINI_FREE_TIER_API_KEY` が設定されている場合は優先的に利用
  2. HTTP `429` / `RESOURCE_EXHAUSTED` / `quota exceeded` 発生時は、即座に有料キーへ切替せず**指数バックオフ（`1s → 2s → 4s`…）**で同一キーをリトライ（既定 3 回）
  3. リトライ上限を超過した場合のみ `GEMINI_API_KEY` へ自動フォールバック
  4. レート制限以外のエラーは即座に送出


---

## 5. 全36サイト画像 URL 抽出契約・統一配線（Issue #2831）

- **基底契約**: `src/crawler/package/parser/baseParser.py` の `ParserBase` に以下を定義。
  - `@abstractmethod def _parseImageUrls(self, response: BeautifulSoup, page_url: str = "") -> list[dict[str, str]]`
  - `def _extract_scoped_image_urls(...)`: `response.select()` で指定ギャラリーコンテナ内のみ走査（未一致時は全体フォールバックせず空配列を返却し、他物件サムネイルやバナー混入を防止）
  - `def parse_image_urls(self, response: BeautifulSoup, page_url: str = "") -> list[dict[str, str]]`: URL 正規化・重複除去済み配列を返却
- **対象**: `baseParser.py` を除く全 36 サイト（156 クラスすべてで実装・継承済み）。
- **共用箇所**:
  1. **通常クロール時**: `api.py` (`_cache_property_image_urls`) → `extract_clean_image_candidates(..., parser=parser)` → `PropertyImageSource` 保存
  2. **Stage 2 後追い取得時**: `fetch_stage2_property_images.py` (`resolve_image_candidates_for_evaluation`) → キャッシュ未登録時のみ詳細 HTML を取得 → 同一の `parser.parse_image_urls()` で抽出 → `PropertyImageSource` 保存 → 画像取得・512px JPEG 圧縮・GCS 保存
- **GCS バケット import 補正（Issue #2833）**: `terraform/storage.tf` に既存バケット `artifacts` / `property_images_dedicated` の `import` ブロックを追加し、`Deploy Production` の 409 conflict を解消。

---

## 6. Stage 2 画像取得・解析バッチの対象絞り込み仕様（Issue #2841）

- **対象抽出条件（SQL 側で必須適用）**:
  - `is_published = True`（公開終了物件を除外し、404 取得や解析枠の浪費を防止）
  - `duplicate_of__isnull = True`（名寄せ重複レコードの二重取得・二重解析を防止）
  - `analysis_status = 'pending'`（`failed` / `skipped_by_budget` の無制限再試行を防止）
  - `site_scope` に応じた `company__in` / `exclude(company__in=...)` を SQL 側へ適用（`LIMIT` 後の取りこぼしを防止）
  - `PropertyImage` の取得済み除外はメモリ上 ID セットの `NOT IN` ではなく `NOT EXISTS`（`Exists` / `OuterRef`）を使用
- **全カラム `filesort` 回避**:
  - `fetch_stage2_property_images.py` の `select_target_evaluations()` は、`values_list("id", flat=True)` で対象 ID のみを先行確定させてからレコード本体を `id__in` で取得する二段階取得を行う。
  - `run_stage2_image_batch.py` の `_load_pending_evaluations_with_images()` でも `is_published=True` / `duplicate_of__isnull=True` / `analysis_status='pending'` を適用する。

---

## 7. Stage 2 候補キュー外部化（GCS JSON）と会社別分割バックフィル（Issue #2846）

- **保存先**: `monitoring/stage2_candidate_queue.json`（既存 `STORAGE_BUCKET` = `realestate-artifacts-sumifu-prod`）
- **管理モジュール**: `src/crawler/package/utils/stage2_candidate_queue.py`
  - `local` / `cloud` スコープ別に `stage1_ids` / `normal_sample_ids` を保持し、重複除外と上限カットを行う。
- **CLI オプション (`fetch_stage2_property_images.py`)**:
  - `--build-queue`: 既存インデックスの `index_merge (company, duplicate_of_id, is_published)` を活かす**会社別分割クエリ**で候補 ID を抽出し、GCS JSON キューを作成・保存（初回バックフィル用。実測: ローカル 10 社合計 18.41 秒、タイムアウトなし）。
  - `--use-queue`: GCS JSON 候補キューから対象 ID を読み込み、DB は `id__in` のみで取得（キュー未存在時は会社別分割クエリへ自動フォールバック）。
  - `--queue-gcs-key`: キューの GCS キーを指定（既定: `monitoring/stage2_candidate_queue.json`）。

---

## 8. Stage 2 画像取得の HTTP ステータス別ハンドリング（Issue #2857）

- `fetch_stage2_property_images.py` の `_http_get_result()` は通常のブラウザ互換 `User-Agent` を使用し、HTTP 4xx/5xx・タイムアウト等の取得失敗を `logger.warning()` で記録する。
- **HTTP `404` / `410`（掲載終了）**: `no_images` 完了にせず、`is_published=False` / `delisted_at` 更新（`image_fetch_status='delisted'`）へ遷移させる。
- **HTTP `403` / `429` / `503` / タイムアウト等（取得失敗・WAF ブロック）**: `analysis_status='completed'` にせず、`image_fetch_status='fetch_failed'` として `pending` を維持する。
- **`no_images` 完了遷移**: 正常応答（HTTP 200）で実際に取得可能な画像が 0 枚と確定した場合のみに限定する。

---

## 9. 健美家画像取得のクローラー共通化とボット認証画面検知（Issue #2862）

- **健美家の取得経路共通化**: `fetch_stage2_property_images.py` の `_fetch_kenbiya_html_via_parser()` が `KenbiyaParserBase._getContent()` を直接共用する。
  - プロキシルーティング（`KENBIYA_LIST_PROXY` / `KENBIYA_DETAIL_PROXY`）・PPPoE IP ローテーション・レート制御（`resolve_min_interval_sec` / `kenbiya_rate_limit.json`）・Playwright WAF Cookie 再利用・`curl_cffi` TLS インパーソネーション・429/503 リカバリーをクローリング側と同一コードで共有する。
  - `ListingEndedException` → `404`、`RateLimitedException` → `429`、`ServerBusyException` → `503` にマッピングする。
  - `_async_fetch_kenbiya_via_parser()` は 1 URL あたり `120s` のタイムアウト上限を設け、`finally:` で `KenbiyaParserBase.close_shared_cffi_sessions()` を呼び出して `curl_cffi` ソケットリークを防止する（Issue #2877）。
- **ボット認証画面の誤完了防止**: `is_bot_challenge_html()` で `【アットホーム】認証中` / `Click to verify` 等を検知した場合、`no_images` 完了にせず `image_fetch_status='fetch_failed'`（`bot_challenge_detected`、`pending` 維持）とする。

---

## 10. `athome` / `homes` / `smtrc` のキャッシュ優先方針（Issue #2868）

- **SSOT**: `crawl_jobs.py` の `CACHE_ONLY_IMAGE_FETCH_COMPANIES = frozenset({"athome", "homes", "smtrc"})`
- **挙動**:
  - `fetch_stage2_property_images.py` は上記 3 社について `PropertyImageSource` にキャッシュがあれば従来どおり画像を取得・512px JPEG 圧縮・GCS 保存する。
  - キャッシュ未登録の場合は、ボット認証・JS 描画・503 回避のため直 HTTP HTML 取得を行わず、`image_fetch_status='awaiting_cache'` として `analysis_status='pending'` を維持する。
  - `--playwright-fallback` を指定した場合のみ、キャッシュ未登録時に Playwright でオンデマンド HTML 取得 → `PropertyImageSource` 保存 → 画像保存を実行する。
  - ローカル通常クロール（`api.py` の `_cache_property_image_urls`）で Playwright 等が詳細ページを開いた際に `PropertyImageSource` へキャッシュが保存され、次回 Stage 2 画像取得バッチで自動的に画像保存へ進む。

---

## 8. Gemini v1 API 互換化・Batch Files API 化および Cloud Run 再クロール WAF 除外（Issue #2849, #2850）

- **`realestate-stage2-image-batch-prod`（Issue #2849）**:
  - `google-genai>=3.0` のデフォルト API バージョン `v1` に対応するため、`DEFAULT_FREE_TIER_MODEL` および `DEFAULT_BATCH_MODEL` を `gemini-3.5-flash-lite`（404 フォールバック: `gemini-3.1-flash-lite`）へ統一する。
  - Gemini Developer API (`genai.Client(api_key=...)`) では `batches.create(src="gs://...")` および private GCS `fileData.fileUri` が非対応のため、Batch 用 JSONL はリサイズ済み JPEG の base64 `inlineData` 形式で生成し、GCS へアーカイブ保存した上で Gemini Files API (`client.files.upload`) へアップロードし、返却された `uploaded_file.name` を `batches.create(src=...)` へ渡す（Vertex AI 利用時のみ `gs://` URI を直接渡す）。
- **`realestate-recrawl-anomalies-prod`（Issue #2850）**:
  - Cloud Run 実行時（`CLOUD_RUN_JOB` / `CLOUD_RUN_EXECUTION` 設定かつ `--company`・`--urls`・`--model` 未指定時）は、GCP IP から WAF ブロックとなるローカル専用サイト群（`LOCAL_IMAGE_FETCH_COMPANIES`: `PORTAL_COMPANIES | LOCAL_PHASE3_WAF_SITES | UNCRAWLED_COMPANIES`）を自動除外し、ローカル端末側の再クロールバッチに委譲する。

---

## 9. 教師シート出力ジョブ本番配線・ProxySQL オンデマンド起動・Stage 2 候補キュー日次自動生成（Issue #2856）

- **`realestate-teacher-sheet-export-prod` 本番稼働要件の完全配線**:
  - `.github/workflows/deploy-production.yml` に `realestate-teacher-sheet-export-prod` のイメージ・コマンド更新（`--slack-limit 40 --site-limit 160`）を追加。
  - `terraform/cloud_run_job.tf` から未定義引数 `--limit 200` を排除し、`TEACHER_FEEDBACK_SHEET_ID`・`PROXYSQL_INSTANCE_NAME`・`PROXYSQL_ZONE` を設定。
  - `terraform/iam.tf` / `terraform/scheduler.tf` に `google_cloud_run_v2_job_iam_member.teacher_sheet_export_run_invoker`（`roles/run.invoker`）を追加し、`terraform/main.tf` の `enabled_services` に `sheets.googleapis.com` を追加。
  - 対象スプレッドシート（`EstateScope_Pickup_Teacher_Loop`）へ `crawler-runner-prod@sumifu.iam.gserviceaccount.com` の編集者（`writer`）権限を付与。
- **06:00 / 07:30 JST ジョブの ProxySQL オンデマンド起動保証**:
  - `package/utils/cloud_proxysql_ready.py` に `ensure_cloud_proxysql_ready()` を追加し、`export_pickups_to_sheet.py` および `run_stage2_image_batch.py` の Cloud Run 実行時に ProxySQL が停止していても自動で起動・疎通待機してから DB クエリを開始する。
- **Stage 2 GCS 候補キュー（`monitoring/stage2_candidate_queue.json`）の日次自動生成・実ジョブ接続**:
  - `run_ml_pipeline.py` の日次パイプライン内で `fetch_stage2_property_images.py --build-queue` を耐障害ステップとして自動実行する。
  - `run_stage2_image_batch.py` の `run_fetch_step()` は既定で GCS 候補キューを読み込み、キュー未存在時も全社一括クエリではなく会社別分割クエリへフォールバックする。
  - ローカル Sidecar `daily-local-stage2-image-fetch` も `--use-queue` を指定して同キューを共有する。
- **残 4 サイト実 HTML 確認状況（2027-01-02 時点）**:
  - `keio` / `smtrc` / `sumai1` / `mizuho` は 2027-01-02 時点でサイト側年末年始メンテナンス画面または 503 応答であることを Playwright 含め一次証跡で確認済み（メンテナンス解除後に実 URL 再検証対象）。

---

## 10. Stage 2 バッチ耐障害化・Gemini v1 統一・スケジュール衝突解消（Issue #2864）

- **スケジュール再配置**:
  - `realestate-teacher-sheet-export-daily-prod`: `06:00 JST` → **`07:30 JST`（`30 22 * * *` UTC）**（実測 〜07:13 JST 完了の `ml_pipeline_job` の後段に配置）。
  - `realestate-stage2-image-batch-daily-prod`: `07:30 JST` → **`07:40 JST`（`40 22 * * *` UTC）**（ローカル 07:00 取得・07:30 教師出力の後段）。
- **Terraform `ignore_changes` 補強**:
  - `crawler_pipeline_job` / `resource_safety_net_job` / `recrawl_anomalies_job` / `stage2_image_batch_job` / `teacher_sheet_export_job` の `lifecycle.ignore_changes` に `template[0].template[0].containers[0].args` を追加し、デプロイ時の引数ドリフトを防止。
- **Gemini v1 プライマリモデル統一**:
  - `gemini_rate_limiter.py` / `image_labeler.py` の既定モデルを `gemini-3.5-flash-lite`（フォールバック: `gemini-3.1-flash-lite`, `gemini-3.8-flash`）へ統一し、v1 API で 404 となる `gemini-flash-lite-latest` / `gemini-flash-latest` を既定チェーンから除外。
- **Stage 2 画像バッチ・取得の耐障害化**:
  - `run_stage2_image_batch.py`: `JOB_STATE_FAILED` / `JOB_STATE_CANCELLED` / `JOB_STATE_EXPIRED` を終端失敗 (`status="FAILED"`) として状態更新し詰まりを解消。進行中 `SUBMITTED` バッチの `submitted_eval_ids` を除外し重複投入・状態上書きを防止。`_load_pending_evaluations_with_images()` を `Exists(OuterRef("pk"))` 化し、無料枠で取得済みの画像バイト列を `_apply_results_to_db()` へ再利用して二重ダウンロードを排除。
  - `batch_image_pipeline.py`: `apply_stage2_combined_result()` で空/不正 JSON の誤完了を防止し `analyzed_at` を更新。`submit_gemini_batch_job()` で `submitted_eval_ids` を保存。
  - `models/evaluation.py`: `PropertyEvaluation.update_from_gemini()` で非 NULL 文字列保証・Decimal 範囲クランプ・`visual_extended_attributes` 既存キーマージ保護を実装。
  - `fetch_stage2_property_images.py`: 画像ダウンロード時に `Referer` ヘッダを付与。キャッシュ画像が全件 404/410 の場合は元詳細 URL の生存確認を行い、404/410 なら `delisted`（`is_published=False`）へ遷移。`mark_evaluation_no_images_completed()` は `analyzed_at` を更新する。

---

## 11. Safety-Net DB/バケット配線・異常再クロール種別不一致隔離・`scikit-learn 1.10.0` 統一（Issue #2883）

- **Safety-Net (`realestate-safety-net-prod`) の VPC / DB / アーティファクトバケット配線**:
  - `terraform/cloud_run_job.tf` の `resource_safety_net_job` に `vpc_access`（`PRIVATE_RANGES_ONLY`）、`DB_HOST`・`DB_NAME`・`DB_USER`・`DB_PORT=6033`・`CONN_MAX_AGE=0`・`DB_PASSWORD`（Secret Manager）・`STORAGE_BACKEND=gcs`・`STORAGE_BUCKET=google_storage_bucket.artifacts.name` および依存 `depends_on` を追加し、DB 接続数チェックおよび監視 JSON 読込を有効化する。
  - `src/crawler/scripts/ensure_resources_stopped.py` の `DEFAULT_GCS_BUCKET` を旧バケット `realestate-images-sumifu-prod` から `realestate-artifacts-sumifu-prod` へ統一する。
- **`recrawl_anomalies.py` の `IncompatiblePropertyTypeException` 隔離**:
  - 通常クロール（`ParseDetailPageAsyncBase._classify_fetch_exception`）の挙動は維持したまま、`AnomalyDetailRunner` 内 `DirectDetailProc` で `IncompatiblePropertyTypeException` を捕捉して `incompatible_reason` を記録し `(None, True, None)` を返す。
  - `_evaluate_post_recrawl_state()` は `incompatible_reason` が存在する場合、`_isolate_incompatible_evaluation()` により `is_published=False`・`delisted_at` 設定・`needs_parser_fix=False`・`needs_recrawl=False`・`heal_status="source_data_invalid"`・`last_recrawled_at` 更新を保存して `"delisted"` を返す（`Item is None` 誤報および無限 `sys.exit(1)` を防止）。
- **`scikit-learn 1.10.0` 統一**:
  - `src/crawler/pyproject.toml` を `requires-python = ">=3.12,<4.0"`・`scikit-learn (>=1.10.0)` へ更新し、`poetry.lock` / `requirements.txt` を同期する（Python 3.12〜3.14 間で RF モデルの ABI 整合を確保）。



---

## 12. 日次スケジュール4種のスキル化 ＆ `athomeParser` 遷移中エラーリトライ（Issue #2924）

- **日次スケジュールタスク4種のスキル外出し（`.agents/skills/*/SKILL.md`）**:
  - スケジュールトリガーへの長文直書きを解消し、各トリガーからはスキル名を指定して呼び出す簡潔な運用へ統一できるよう以下4スキルを追加した：
    - `daily-dependency-update`（毎日 `08:00 JST`）：`realestate_crawler` / `realestate_viewer` の依存ライブラリ最新化。
    - `daily-snyk-remediation`（毎日 `09:30 JST`）：日次 Snyk スキャン確認・ignore 禁止・根本修正〜`production` マージ・再スキャン確認。
    - `daily-cloud-crawlers`（毎日 `10:00 JST`）：クラウド対応全社の本番日次クローラー実行・フェイルクローズ安全停止検証。
    - `daily-ttl-recrawl`（毎日 `15:00 JST`）：14日TTL超過物件の全件日次再クロール＋**Step 4: 分析＋実対処（軽量プローブ・低並列再実行・コード/設定修正・PR→`production` マージ・解消確認）**＋フェイルクローズ安全停止検証。
- **`athomeParser.py` の `page.content()` 遷移中エラー耐性強化**:
  - `_athome_read_content_with_retry()` を追加し、`page.goto` タイムアウト直後などに発生する `Page.content: Unable to retrieve content because the page is navigating and changing the content.` に対して `domcontentloaded` 待機付きで最大 3 回リトライするよう改善した。

---

## 13. ローカル端末定期スケジュール5種のスキル化（Issue #2930）

- クラウド用 4 スキル（`daily-dependency-update`, `daily-snyk-remediation`, `daily-cloud-crawlers`, `daily-ttl-recrawl`）と重複しない形で、ローカル端末（Antigravity Sidecar Automations 全 5 件。Windows タスクスケジューラ・WSL cron は運用ジョブ 0 件）のスケジュール手順を `.agents/skills/*/SKILL.md` へ集約・外出しした。
  - **新規作成（ローカル専用 3 スキル）**:
    - `local-daily-crawlers`（`daily-kenbiya-crawl`, 毎日 `18:00 JST`）：Phase 2（`kenbiya` 14日TTL超過再クロール、`wan_pp2` 15s）と Phase 3（`homes`/`smtrc`/`keikyu`/`reguide`）の並列実行 → Phase 3a（`athome`、`wan_pp2` 排他）→ Phase 1（`kenbiya` 5種別並列、list=`wan_pp2` 15s / detail=`wan_pp1` 600s）、途中再開・5種別一括再起動ルール、プローブ・低並列再実行・根本修正〜`production` マージ、`ensure_router_pppoe_disconnected()` と ProxySQL フェイルクローズ安全停止検証を網羅。
    - `local-stage2-image-fetch`（`daily-local-stage2-image-fetch`, 毎日 `07:00 JST`）：ローカル必須 10 社の画像取得・512px JPEG 圧縮・GCS 保存、失敗時のプローブ・低並列再実行・根本修正〜`production` マージ、ProxySQL フェイルクローズ安全停止検証を網羅。
    - `local-auto-heal-issue-solver`（`daily-auto-heal-issue-solver`, 毎日 `08:30 JST`）：`auto-healing` スキルと連携した `auto-heal` Issue ＆ Cloud Logging エラー全件バッチ修復、自動エスカレーション禁止、`production` マージ・`Deploy Production` 成功確認まで網羅。
  - **既存再利用（2 件）**:
    - `pickup-teacher-loop`（`daily-pickup-teacher-loop`, 毎日 `09:00 JST`, 現在 `STOPPED`）
    - `daily-ttl-recrawl`（`daily-ttl-expired-recrawl`, 毎日 `15:00 JST`, 現在 `OFF` / クラウド用スキルで置き換え済み）
- 各ローカル Sidecar から上記スキルを呼び出す短いプロンプトへの切り替えにより、長文直書きのドリフトを解消し運用 SSOT をリポジトリ側に一本化する。
