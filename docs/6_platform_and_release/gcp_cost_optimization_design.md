# GCP コスト最適化・オンデマンドライフサイクル制御 内部設計書 (GCP Cost Optimization Internal Design)

## 1. 目的・背景
本設計書は、Google Cloud Platform 上で稼働する不動産クローラーシステムの運用固定費を最小化（月額1万円以内）し、夜間バッチ実行時のみリソースを安全にオンデマンド稼働させ、かつゾンビ課金を物理的に防ぐセーフティネットの内部構造を定義する。

---

## 2. オンデマンド起動・安全停止ライフサイクル

### 2.1 E2E シーケンス
```mermaid
sequenceDiagram
    autonumber
    actor Cron1 as Cloud Scheduler (00:55 JST)
    actor Cron2 as Cloud Scheduler (05:00 JST / Safety Net)
    participant Coord as Cloud Run Crawler Pipeline
    participant Proxy as ProxySQL Instance (e2-micro)
    participant NAT as Cloud NAT
    participant Slack as Slack Alert (#property_alert)

    Note over Cron1,Coord: [夜間バッチ実行フェーズ]
    Cron1->>Coord: 日次バッチ実行トリガー
    Coord->>Proxy: インスタンス起動 (start)
    Coord->>NAT: NAT 有効化
    Coord->>Coord: Direct VPC経由でクローリング & ML推論実行
    Coord->>Proxy: 完了後 インスタンス停止 (stop)
    Coord->>NAT: 完了後 NAT 無効化

    Note over Cron2,Slack: [朝05:00 セーフティネット検査フェーズ]
    Cron2->>Coord: ensure_resources_stopped 実行
    alt リソースが RUNNING または NAT有効のまま放置
        Coord->>Proxy: 強制停止 (stop)
        Coord->>NAT: 強制無効化
        Coord->>Slack: ⚠️ 停止漏れ検知 & 強制停止アラート送信
    else 正常に停止済み (TERMINATED)
        Coord->>Coord: 正常終了 (通知なし/監査ログのみ)
    end
```

---

## 3. ゾンビ課金防止スクリプト (`ensure_resources_stopped.py`)

### 3.1 役割と責務
- Cloud Scheduler 経由で定期実行（深夜帯 `0 17-21 * * *` 等）およびオンデマンドでキックされる、ゾンビ課金防止セーフティネット。
- **因果関係駆動・Cloud Run Job 状態連動**: 単に ProxySQL の稼働状態だけを見て機械的に停止するのではなく、親リソースである Cloud Run Job（`realestate-crawler-pipeline-*`, `realestate-migrate-*`）の Execution 稼働状態と実行経過時間を確認して停止要否を動的判定。
- **起動直後レースコンディション防止 (Grace Period: 15分 / 900秒)**:
  - ProxySQL のインスタンス作成日時または起動更新から 15分以内の場合は、起動・初期化シーケンス中と判断して停止をスキップ（Issue #518 で 10分から延長し、処理完了直後の早期停止による再起動ループを防止）。
- **完全停止戦略 (Dual Hard-Kill on Hang)**:
  - Cloud Run Job Execution がタイムアウト上限（最長ジョブのクローラー 7200秒 + バッファ 600秒）を超過してハングしている場合、Cloud Run Job Execution をキャンセル（`executions.cancel`）し、その上で ProxySQL を停止。
- **親不在時の安全停止**:
  - 関連する Cloud Run Job Execution が RUNNING でない（存在しない）かつ Grace Period を超過している場合は、直ちに ProxySQL を停止して停止漏れを解消。
- **安全側に倒すエラーハンドリング (Fail-Safe)**:
  - API 通信エラー、404 Not Found、認証エラー等が発生した場合、決して「正常停止中」と偽装せず、緊急 Slack アラート（`:rotating_light:`）を発報し非ゼロ（Exit Code 1）で終了。

### 3.2 判定アルゴリズム & フロー
```mermaid
flowchart TD
    Start["ensure_resources_stopped 起動"] --> CheckMIG["ProxySQL MIG target_size 取得"]
    CheckMIG -->|target_size == 0| SafeEnd["正常停止中 (何もしない / Exit 0)"]
    CheckMIG -->|target_size > 0| CheckGrace["起動から Grace Period (15分) 以内か?"]
    CheckGrace -->|Yes (起動直後)| SkipGrace["[Grace Period] 停止スキップ / Slack通知なし / Exit 0"]
    CheckGrace -->|No (15分超過)| CheckExec["Cloud Run Job Execution 取得 (crawler / migrate)"]
    
    CheckExec -->|RUNNING ジョブあり| CheckTimeout["実行経過時間 <= 許容タイムアウト上限か?"]
    CheckTimeout -->|Yes (正常実行中)| SkipRunning["[正常稼働中] 停止スキップ / Slack通知 / Exit 0"]
    CheckTimeout -->|No (ハング超過)| HardKill["[真のゾンビ検知]\n1. Cloud Run Job Execution をキャンセル\n2. ProxySQL MIG を size=0 に停止\n3. 警告 Slack 発報 / Exit 0"]
    
    CheckExec -->|RUNNING ジョブなし (親不在)| StopOrphan["[停止漏れ検知]\n1. ProxySQL MIG を size=0 に停止\n2. 警告 Slack 発報 / Exit 0"]
```

### 3.3 入力引数
- `--project-id`: GCP プロジェクトID（デフォルト: 環境変数 `GCP_PROJECT` または `sumifu`）
- `--region`: リージョン（デフォルト: `asia-northeast1`）
- `--mig-name`: MIG 名（デフォルト: `proxysql-mig-prod`）
- `--job-prefixes`: 監視対象 Cloud Run Job 名接頭辞（デフォルト: `realestate-crawler-pipeline,realestate-migrate`）
- `--grace-period-sec`: 起動直後の執行猶予秒数（デフォルト: `900` 秒 / 15分）
- `--timeout-threshold-sec`: ジョブタイムアウト許容上限秒数（デフォルト: `7800` 秒 / 130分 = クローラーのタスクタイムアウト 7200s + 600s。Issue #550）
- `--dry-run`: 判定のみ行い停止しないフラグ

### 3.4 パイプライン異常時・タイムアウト時クリーンアップ (`run_pipeline.py`)
- **多重防壁1: SIGTERM / SIGINT シグナルハンドラ**:
  - Cloud Run がタスクタイムアウトや強制終了時にコンテナへ送出する `SIGTERM`（および `SIGINT`）を捕捉するシグナルハンドラを `run_pipeline.py` 冒頭で登録。
  - シグナル受信時、実行中の子プロセス（クローラーや後続処理）があれば即座に終了させ、同一プロセス内で直接 `scale_proxysql_mig(target_size=0)` をインライン呼び出しし、ProxySQL MIG を確実に 0 台へ縮退させる。
  - `atexit.register(...)` にもセーフティネット teardown を二重登録し、プロセスの不慮の終了時でも停止シーケンスを保証。
- **多重防壁2: 自律的早期シャットダウン (Self Graceful Shutdown before Timeout)**:
  - ジョブ全体の最大許容実行時間（`PIPELINE_MAX_DURATION_SEC`、環境変数 `CLOUD_RUN_JOB_TIMEOUT_SEC`（Terraform `crawler_timeout` から導出してクローラージョブに渡す 7200 秒。未設定時のデフォルト `DEFAULT_TIMEOUT_SEC` も 7200 秒）から安全バッファ `SAFE_SHUTDOWN_BUFFER_SEC = 300` 秒を差し引いた 6900 秒。Issue #550）を管理。
  - 各ステップ開始前および実行中、残り時間が安全停止猶予（300秒）を下回った場合、後続ステップをスキップし、自律的に安全停止シーケンス（インライン teardown + Slack へのタイムアウト警告通知）へ移行して正常終了させる。
  - これにより、Cloud Run 側からの不意の強制終了（SIGKILL等）を受ける前に、確実に ProxySQL MIG を 0 台に縮退させる。
- **多重防壁3: 他タスク待機（`wait_for_all_tasks`）の動的タイムアウト制約**:
  - `_run_crawler_step` 内の Coordinator による他タスク完了待機タイムアウトを、固定の 10800 秒（3時間）ではなく、パイプライン全体の残り許容時間に基づく動的タイムアウト（`min(10800, remaining_time)`）として制御する。
- **多重防壁4: インライン teardown によるオーバーヘッド排除**:
  - `_execute_safety_teardown` において、サブプロセス（`ensure_resources_stopped.py`）の起動に依存せず、同一プロセス内で直接 `scale_proxysql_mig(target_size=0)` を発行し、10秒以内の緊急時でも最短時間で API コールを完了させる。
- `scale_proxysql_mig` は `compute_v1`（`google-cloud-compute`）および REST API フォールバックを採用し、コンテナ内での `gcloud` 不在による `FileNotFoundError` を防止。

### 3.4 パイプライン起動時オンデマンド起動・起動チェック (`run_pipeline.py`)
- **実行条件**: クラウド環境（`IS_CLOUD=true` 等）かつ Coordinator（または単一ジョブ実行）時、Step 0.4 (`wait_for_db.py`) の直前に実行。
- **起動シーケンス**:
  1. `scale_proxysql_mig(target_size=1)` を呼び出し、ProxySQL MIG を 0 台から 1 台へスケールアウト。
     - **Autoscaler 連携制御**: MIG が Autoscaler 管理下にある場合、GCP API 制約（直接 `resize` 禁止で HTTP 400 エラー）を自動回避し、`patch_proxysql_autoscaler` を通じて `min_replicas=1, max_replicas=2` を更新して安全にスケールアウトをトリガーする。Autoscaler が存在しない場合のみ直接 `resize` を呼び出す。
  2. `check_cloud_sql_status` により Cloud SQL インスタンスが `RUNNABLE` 稼働中であるかを事前点検。停止中や異常時は即座に警告ログを記録。
  3. `wait_for_proxysql_health(host=DB_HOST, port=DB_PORT, timeout_sec=240)` を実行し、ポート 6033 へのソケット接続確立をポーリング検証（起動チェック）。Debian VM ブート・初期パッケージ導入・ILB ヘルスチェック通過所要時間を考慮し、240 秒の安全マージンを確保。
  4. タイムアウト（240秒）内に応答が得られない場合は例外を送出し、後続の DB 接続ハングを未然に防止。
  5. Worker タスク（Task Index > 0）は Coordinator による ProxySQL 起動および DB マイグレーションの完了を待機。

### 3.5 DB 待機 Fail-Fast 制御 (`wait_for_db.py`)
- **問題**: DB ホストが未起動またはネットワーク不通の場合、Django の `connection.ensure_connection()` は OS の TCP SYN タイムアウト（約 130 秒）までブロックされ、40 回リトライで 1 時間以上ハングする。
- **設計**:
  1. `connection.ensure_connection()` 呼び出し前に、`socket.create_connection((host, port), timeout=3.0)` による軽量ソケット疎通事前チェックを実施。
  2. ソケット不通時は 3 秒で即座に検知し、短周期（例: 2秒）でリトライ。
  3. 最大リトライ時間（例: 60〜120秒）を経過しても不通の場合は、即座に Exit Code 1 で Fail-Fast 終了。Cloud Run のタスクタイムアウト（1時間）まで無駄に浪費することを防止する。

---

## 4. Terraform リソース設計

### 4.1 ProxySQL MIG および Autoscaler のオンデマンド定義 (`proxysql.tf`)
- `proxysql_min_replicas = 0`
- `proxysql_max_replicas = 2`
- 通常時の `target_size` を 0 とし、バッチ稼働時のみサイズ変更を許容する `lifecycle { ignore_changes = [target_size] }` の維持。
- Autoscaler (`google_compute_region_autoscaler.proxysql_autoscaler`) において、デプロイ時の `terraform apply` がバッチ停止時や `ensure_resources_stopped.py` で設定した縮退状態（`min=0, max=0`）を上書きして日中に不要インスタンスを自動起動することを防ぐため、`lifecycle { ignore_changes = [autoscaling_policy[0].min_replicas, autoscaling_policy[0].max_replicas] }` を明示設定。

### 4.2 Direct VPC Egress 構成 (`cloud_run_job.tf`, `cloud_run_service.tf`, `cloud_run_api_service.tf`)
- `vpc_access` の `connector` を廃止し、Direct VPC Egress (`network_interfaces`) によるサブネット直接接続への切り替え。
- 常時稼働する VPC Access Connector (e2-micro 2台) の固定費（約 \$16/月）を削減。

### 4.3 日中帯稼働監視アラート (`alerting.tf`) — 廃止 (#2563)
- `proxysql_zombie_running_alert` (`compute.googleapis.com/instance/uptime > 0`, `duration = 900s`) は時間帯フィルタがなく、通常のクロール・バッチ処理で 15 分以上稼働するたびに不要な ERROR メールが発報されるため廃止 (#2563)。
- ProxySQL の停止漏れ防止は `ensure_resources_stopped.py`（Safety-Net・最大稼働時間超過時の強制停止および Slack 通知）で担保する。
- ProxySQL のエラーログ監視 (`proxysql_unhealthy_alert`) は引き続き有効。

### 4.4 統一ラベル仕様 (`variables.tf`, `main.tf`)
すべての主要リソースに以下を付与：
- `project`: `realestate-crawler`
- `environment`: `prod` / `staging` / `dev`
- `component`: `pipeline`, `proxy`, `database`, `api`, `networking`, `storage`
- `managed_by`: `terraform`

### 4.5 Artifact Registry ライフサイクル & デプロイ時プルーニング (`artifact_registry.tf`, `deploy-production.yml`)
- **Terraform クリーンアップポリシー**:
  - `realestate-crawler-prod` リポジトリに `keep-recent-3`（最新3世代保持）および `delete-untagged`（UNTAGGED削除）ポリシーを定義。
- **デプロイ時即時プルーニング**:
  - GitHub Actions `deploy-production.yml` での Docker push 直後に、最新3世代を超過する古いイメージダイジェストを取得して一括削除。
  - イメージが push された瞬間に即時削除され、月額約 1,000 円超のストレージ課金（81.6GB）を約 5GB へ圧縮・恒久維持。

---

## 5. Cloud Run Job 過剰プロビジョニング解消とリソース適正化 (Issue #809)

### 5.1 実測メトリクスに基づくダブつき判定
直近の Cloud Monitoring 実績値（過去7日間）の分析結果：
1. **`realestate-ml-pipeline-prod`**:
   - 従来スペック: **4 vCPU / 8 GiB**
   - 実利用率 (p99): **CPU 平均 17.34% (Max 41.77%)**, **Memory 平均 11.30% (Max 20.97% = 約1.67 GiB)**
   - 判定: CPU・メモリ共に約4倍の過剰プロビジョニング。
   - 対策: 日次バッチでのモデル再学習（`package/ml/train.py`）を不要化しデフォルトでスキップ（推論・推定のみ実行）。スペックを **2 vCPU / 2 GiB** へ縮小（実行コスト約 75% 削減）。
2. **`realestate-recrawl-anomalies-prod`**:
   - 従来スペック: **2 vCPU / 4 GiB**
   - 実利用率 (p99): **CPU 平均 68.1% (Max 78.87%)**, **Memory 平均 16.50% (Max 21.95% = 約880 MB)**
   - 判定: メモリが約4倍過剰プロビジョニング。
   - 対策: スペックを **2 vCPU / 2 GiB** へ縮小（メモリコスト 50% 削減）。

### 5.2 ML パイプライン学習不要化アーキテクチャ (`run_ml_pipeline.py`)
- `run_ml_pipeline.py` において、`--train` フラグが明示的に渡された場合のみモデル再学習ステップを実行し、日常の定期実行では学習ステップを完全にスキップ。
- `--skip-train` は後方互換性のために受け入れ可能としつつ、デフォルトで `skip_train = True` として推論（`run_bulk_ml_evaluation.py`）とお宝物件通知（`send_recommendations.py`）のみを実行。
- これにより、推論実行時のメモリ消費量は 1.67 GiB 未満に安定し、2 GiB RAM コンテナ環境で安全に動作する。

---

## 6. クローラーパイプライン過剰プロビジョニング適正化 (Issue #814)

### 6.1 実測メトリクスに基づくダブつき判定
直近7日間の全タスク実行（有効サンプル 2,123件）における Cloud Monitoring 実績値：
- **CPU 利用率 (現在 2 vCPU 割当)**:
  - 平均: **23.4%** (約 0.47 vCPU)
  - 中央値 (p50): **19.9%** (約 0.40 vCPU)
  - p90: **43.1%** (約 0.86 vCPU)
  - p95: **48.5%** (約 0.97 vCPU)
  - p99: **87.2%** (約 1.74 vCPU)
- **Memory 利用率 (現在 4 GiB = 4,096 MB 割当)**:
  - 平均: **39.6%**
  - 中央値 (p50): **40.9%** (約 1,675 MB)
  - p90: **47.6%** (約 1,951 MB)
  - p95: **50.0%** (約 2,050 MB)
  - p99: **54.2%** (約 2,219 MB)
  - 最大値 (Max): **78.0%** (約 3,193 MB)

### 6.2 適正化判断とトレードオフ設計
1. **CPU を 1 vCPU に縮小**:
   - クローラーの日常的な負荷の大半（p95以下）は 1 vCPU 未満（0.4〜0.97 vCPU）に収まる。
   - Cloud Run の課金比率において、vCPU 費用が全体の約 82% を占めており、CPU を半減（2 ➔ 1 vCPU）することでジョブ単価を約 41% 削減可能。
   - 日次約 68 インスタンス時間の消費に対し、日次約 450 円（月額約 13,500 円）の削減効果。
2. **Memory を 3 GiB に適正化（2 GiB 化の見送り）**:
   - 2 GiB（2,048 MB）に下げた場合、p95（2,050 MB）や p99（2,219 MB）のスパイク時に OOM Kill（コンテナ強制終了）が頻発する。
   - したがって 3 GiB（3,072 MB）を採用することで、p99（2.2 GiB）を完全にカバーする安全マージンを確保しながら、メモリ課金を 25% 削減。



