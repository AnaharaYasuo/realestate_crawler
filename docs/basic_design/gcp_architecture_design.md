# GCP アーキテクチャ基本設計書 (GCP Architecture Basic Design)

## 1. 全体構成概要
本システムは、完全マネージドなサーバーレス実行基盤（Cloud Run Jobs + Cloud Scheduler）を中心に、データベース（Cloud SQL for MySQL）、ストレージ（Cloud Storage）、およびセキュリティ基盤（VPC + Cloud NAT + Secret Manager）で構成される。

```mermaid
flowchart TB
    subgraph Scheduling ["スケジューリング"]
        CS[Cloud Scheduler\n01:00 JST / 16:00 UTC]
    end

    subgraph Security ["認証・秘密情報"]
        SM[Secret Manager\nDB接続情報・Slack Token]
        IAM[Service Account\n最小権限ロール]
    end

    subgraph Compute ["コンピュート (Serverless)"]
        CRJ_Disp["Cloud Run Job: Dispatcher\n(MIG起動 & Tasks一括投入)\n1 vCPU / 1GB RAM / ~5秒"]
        CT["Cloud Tasks\n(crawler-tasks Queue)\nレート & 並列制御"]
        CRS_Worker["Cloud Run Service: Crawler Worker\n(/api/crawl/task)\n1 vCPU / 2GB RAM / 0-10並列"]
        CRJ_ML["Cloud Run Job: ML Pipeline\n(学習 & バルク推論 & MIG停止)\n4 vCPU / 8GB RAM / 15分"]
        CRS["Cloud Run Service\n(Slack Agent Host)"]
    end

    subgraph Network ["VPC Network (閉域網)"]
        DVE["Direct VPC Egress\n(Subnet: 10.0.0.0/24)"]
        CR[Cloud Router]
        NAT["Cloud NAT\n(Static External IP)"]
    end

    subgraph ProxyLayer ["コネクションプーリング層"]
        PROXY["ProxySQL 単一インスタンス (e2-micro)\n固定内部IP (10.0.0.10: 6033)\nオンデマンド (start <-> stop)\nスケールアップ対応"]
    end

    subgraph DataStore ["マネージド永続化層"]
        CSQL[("Cloud SQL (MySQL 8.0)\nPrivate IP 接続")]
        GCS[("Cloud Storage (GCS)\n物件画像バケット")]
    end

    subgraph External ["外部サービス / インターネット"]
        SITES[不動産ポータル・仲介各社\nHomes / Athome / 三井 / 住友 etc.]
        SLACK[Slack API / チャンネル]
    end

    CS -->|01:00 Trigger| CRJ_Disp
    CRJ_Disp -->|起動 start| PROXY
    CRJ_Disp -->|タスク投入| CT
    CT -->|POST /api/crawl/task| CRS_Worker

    CRS_Worker -->|Direct VPC| DVE
    CRS_Worker -->|Store Images| GCS
    CRS_Worker -.->|異常・0件検知| SLACK

    CRJ_ML -->|Read Secrets| SM
    CRJ_ML -->|Direct VPC| DVE
    CRJ_ML -->|Alert / Recommend| SLACK
    CRJ_ML -->|停止 stop| PROXY
    CRS -->|Socket / Webhook| SLACK

    DVE -->|MySQL: 6033 (Direct IP)| PROXY
    PROXY -->|Multiplexed DB Conns| CSQL
    DVE -->|Route to Internet| CR
    CR --> NAT
    NAT -->|Fixed IP Access| SITES
```

---

## 2. コンポーネント詳細設計

| コンポーネント | GCPサービス | 仕様・サイジング | 役割・選定根拠 |
|---|---|---|---|
| **バッチ実行基盤** | Cloud Run Jobs | 2 vCPU, 4 GiB RAM, タイムアウト 18000s（Issue #692、`CLOUD_RUN_JOB_TIMEOUT_SEC` として同値をアプリへ伝達）, max_retries 0, tmpfs 有効, Direct VPC Egress | 初回DBスキーマ自動反映とクロールを実行（タスクアレイ時は各タスクが自タスクのクロールのみ実行して終了し、ML は ML Pipeline Job に分離。Issue #549）。task_count=8 / parallelism=8 で全タスク同時起動。Coordinator起動時にProxySQLインスタンスを安全にオンデマンド起動・疎通確認し、完了時/異常時finallyで停止（タスクアレイ時は他全タスクが終端状態の場合のみ停止し、未完了・状態不明時は Safety-Net に委譲）。SIGTERM/SIGINTハンドラおよび早期自律シャットダウン（タイムアウト300秒前の安全停止シーケンス）によりタイムアウト時のゾンビ残存を根本遮断。タイムアウト・強制終了時は Slack 即時通知を実施（Issue #635, #692）。 |
| **ML パイプライン実行基盤** | Cloud Run Jobs (`realestate-ml-pipeline-*`) | 4 vCPU, 8 GiB RAM, タイムアウト 3600s (Safety-Net hung 判定 18600s 未満), max_retries 0, 引数 `--force` | 全タスク集約レポート ➔ データ検証 ➔ 学習 ➔ バルク価格推定 ➔ お宝通知 ➔ 精度診断を日次 1 回実行。起動時に Cloud SQL 確認・ProxySQL 起動・疎通確認・DB 待機を行い、終了時に ProxySQL を停止（Issue #549）。 |
| **定期トリガー** | Cloud Scheduler | クローラー: 毎日 16:00 UTC (01:00 JST)、ML パイプライン: 毎日 21:10 UTC (06:10 JST)、Safety-Net: 17-23 UTC 毎時 | Cloud Run Jobs の実行 API を OIDC 認証付きで安全にキック。ML パイプラインはクローラーのタイムアウト（18000s）経過後に起動する（Issue #692）。 |
| **安全停止監視トリガー** | Cloud Scheduler | 毎日 17:00〜23:00 UTC (02:00〜08:00 JST) 毎時実行 (`0 17-23 * * *`) | バッチ完了後のリソース停止状態（ProxySQL stopped, NAT）を検査する多重セーフティネット。Cloud Run Job Execution 稼働状態連動（RUNNING ジョブがあれば停止スキップ、タイムアウト超過時は Cloud Run キャンセル ＋ ProxySQL 両強制停止、起動後15分間 Grace Period 猶予）。 |
| **コネクションプール** | Compute Engine Instance | `e2-micro` (固定内部IP: `10.0.0.10`), Debian 12, ProxySQL 2.6.6 | 多数のクローラープロセスからの同時DB接続を集約・多重化。バックエンド接続に TLS 暗号化 (`use_ssl=1`) を適用し、`caching_sha2_password` 認証を完全サポート（Issue #572）。非稼働時は `TERMINATED (stop)` でCPU/メモリ課金ゼロ化。 |
| **内部負荷分散** | 廃止 (直接ルーティング) | 削除 (ILB転送ルール廃止) | ILB転送ルール固定費（月額約4,360円）を完全排除。Direct VPC Egress から ProxySQL の固定プライベートIP (10.0.0.10:6033) へ直接接続。 |
| **リレーショナルDB** | Cloud SQL for MySQL 8.0 | `db-f1-micro` または `db-g1-small`, SSD 20GB (自動拡張) | 物件マスタ、トランザクション、地価、評価データの格納。デフォルト認証プラグインとして `caching_sha2_password` を標準採用（Issue #572）。自動バックアップ対応（開始 23:00 UTC / 08:00 JST。クローラー・ML パイプラインの最遅終了 22:10 UTC 以降。Issue #692）。 |

| **オブジェクトストレージ** | Cloud Storage (GCS) | Standard クラス, リージョン: `asia-northeast1` | 物件画像、エビデンス、モデルアーティファクト保存。MinIOからの完全代替。 |
| **コンテナレジストリ** | Artifact Registry | Docker リポジトリ (`asia-northeast1`) | クローラーDockerイメージの保存・バージョン管理。古いイメージの自動削除ポリシー適用。 |
| **送信元IP固定** | Direct VPC Egress + Cloud NAT | サブネット直接アタッチ (Connector廃止), 手動静的外部IP 1本 | クロール先ポータルからのBot検知・IPブロックを回避。バッチ連動でオンデマンド有効化。 |
| **シークレット管理** | Secret Manager | レプリケーション: 自動 | DBパスワード、ProxySQL監視/管理パスワード、Slack Bot Token、Slack App Token を安全に注入。 |
| **実行権限** | IAM Service Account | クローラー専用 SA / ProxySQL専用 SA | Cloud SQL クライアント、Storage オブジェクト管理者、Secret アクセサー等を最小権限で付与。 |
| **予算・請求アラート** | Cloud Billing Budget + Cloud Monitoring | しきい値: 50%, 80%, 100%, 120%(予測) | メール及びPub/Sub通知により、リソース暴走や過大請求を即時防止。 |
| **ログ重大度昇格 & 監視** | Cloud Logging + Cloud Monitoring | ログベースメトリクス + アラートポリシー (Severity: ERROR / CRITICAL) | MySQL 8.0 ログ `MY-010926` (Access denied) や `[ERROR]`, `MY-010048` (Too many connections) を捕捉し重大度 ERROR として即時アラート発報。 |
| **日中帯ゾンビ監視** | 廃止 (`ensure_resources_stopped.py` へ一本化) | Cloud Monitoring `uptime` アラート廃止 (#2563) | 通常クロール・バッチ稼働のたびに誤報となるため `proxysql_zombie_running_alert` を廃止し、Safety-Net による自動停止と Slack 通知へ一本化。 |
| **ヘルスチェック監視認証** | Cloud SQL User (`monitor`) + ProxySQL | 専用 `monitor` ユーザー (USAGE権限のみ) + ランダムパスワード | ProxySQL の内部死活監視 (`ping`, `read_only`) の認証を正常化し、認証拒否スパムを根絶。 |



---

## 3. 分散並列実行アーキテクチャ（Cloud Tasks + Cloud Run ワーカー ＆ レートリミット制御）

### 3.1 Cloud Tasks によるクローラー分散並列化 & 流量制御
Cloud Tasks のキューイングおよび流量制御機能（`max_dispatches_per_second = 5`, `max_concurrent_dispatches = 10` 等）を活用し、全 45 以上の巡回ジョブ（サイト×種別）を Cloud Run サービスへディスパッチして同時分散実行する。

- **レート制御 & サイト規模別並行プロセス制御**:
  - 全20〜25社に対して一斉にジョブを開始し、会社間の並列度を最大化。
  - 同一ドメインへの過度な負荷・BANを防止しつつ処理能力を最適化するため、取扱件数・ブラウザ負荷に応じて会社ごとの同時プロセス数を階層制御：
    - **Homes (超大規模ポータル HTTP)**: 同時 **5 プロセス**
    - **Athome (超大規模ポータル Playwright)**: 同時 **3 プロセス** (並行処理加速)
    - **大手5社 (三井, 住友, 東急, 野村, ミサワ)**: 同時 **5 プロセス** (コンテナ内全種別一斉並行実行許可)
    - **中小・電鉄・ハウスメーカー (17社)**: 同時 **1 プロセス** (同一会社内完全直列)
- **種別・規模別 8タスク分散 (`package.utils.task_distribution.distribute_jobs`) (Issue #608)**:
  - 8並列タスクアレイを Modulo ではなく、種別・規模に応じた 8 分割で割り当て：
    - **Task 0**: 大手仲介（三井, 住友, 東急, 野村, ミサワ）マンション（5並列・最大規模）
    - **Task 1**: 大手仲介戸建（5並列）
    - **Task 2**: 大手仲介土地（5並列）
    - **Task 3**: 大手・信託投資用（各社投資戸建・アパート・投資）
    - **Task 4**: 信託・中小・電鉄・ハウスメーカー居住用全件（全17社＋信託3社）
    - **Task 5**: Homes 全種別（4種別一斉並行）
    - **Task 6**: Athome マンション（Playwright 単独集中実行）
    - **Task 7**: Athome 戸建・土地・投資（Playwright 3並列）
- **完了検知 & 後続パイプライン連携**:
  - 各ワーカーは担当ジョブ完了時に DB（`crawler_task_execution`）へステータスを更新。
  - 後続ステップ（バリデーション ➔ ML再学習 ➔ バルク推論 ➔ Slack通知）は ML Pipeline Job が日次 1 回実行する。タスクアレイの Coordinator は他タスクの完了を待機しない（Issue #549）。

### 3.2 MLモデル学習・バルク推論の並列最適化
- **MLモデル学習 (`train.py`)**:
  - LightGBM, XGBoost, CatBoost, RandomForest の学習時に `n_jobs=-1`（または利用可能CPUコア数）を指定し、マルチコア並列化。
- **バルク推論 (`run_bulk_ml_evaluation.py`)**:
  - `ThreadPoolExecutor`（4〜8並行）により、物件モデル群を並行して一括推論＆DB永続化。直列ループによる処理ボトルネックを解消。
- **データ検証の非同期並行化 & 掲載確認スキップ制御 (`validate_data.py`)**:
  - 直近物件の掲載確認（`verify_url_active`）を `asyncio.Semaphore`（並行度 10〜20）および `asyncio.gather` により並行化。数千件のURL生存確認を短時間で完了。
  - 大量物件蓄積時や定期パイプライン実行時に備え、実行パラメータ（`--skip-url-check` / 環境変数 `VALIDATE_DATA_SKIP_URL_CHECK=true`）によりURL生存確認をスキップしデータ妥当性検証のみ実行可能。
  - ML Pipeline Job のタイムアウトは 3600秒（1時間）を維持し、Cloud SQL バックアップ（22:00 UTC）前に確実に完遂する。
- **サイト内詳細取得並行度 (`_getCloudPararellLimit`)**:
  - 環境変数 `CLOUD_DETAIL_CONCURRENCY`（デフォルト 5）により、GCP帯域に最適化された並行リクエスト数を安全に設定可能。

### 3.3 クローリング実行状況レポート設計（全体およびジョブ別時間粒度向上 & タスクアレイ統合）
- **全体レポート指標**:
  - バッチ開始日時 (`start_time`)、終了日時 (`end_time`)、合計所要時間 (`duration`: 〇時間〇分〇秒 / `elapsed_seconds`) を計測・出力。
- **物件種別別粒度指標**:
  - 過去24時間新規取得件数内訳（会社×種別）および異常ジョブ一覧の各エントリに対し、個別ジョブの `(開始: HH:MM:SS, 終了: HH:MM:SS, 所要: 〇分〇秒)` を付与。
- **タスクアレイ統合レポート (Task Array Aggregated Report)**:
  - Cloud Run Jobs の並列タスクアレイ実行後、ML Pipeline Job（`run_ml_pipeline.py`）が最新クローラー実行の全タスクの `CrawlerTaskExecution` レコード（各タスクが保存した `results_json`）を回収・統合（Issue #549）。
  - 全89ジョブの完全な成功・失敗内訳を集計し、単一のSlack統合通知として「総ジョブ数: 89 (成功: X, 失敗: Y)」を全件明記して発報。部分レポートによる件数乖離・誤解を防止。
- **データ不整合防止ガード**:
  - 単一種別（ストックヘーベル等）のサイトにおいて、不適合種別のデータが混入しないようパーサーレベルで例外スキップ（`SkipPropertyException`）を実行。

### 3.4 コンテナ内内部ルーティングおよび自律インプロセス実行設計
- **ApiRegistry による同一コンテナ内インプロセス実行 (`_handle_local_execution`)**:
  - Cloud Run Jobs や CLI 実行環境下において、`IS_CLOUD` 環境変数の有無に関わらず、`ApiRegistry` に登録されたルート（全224ルート）は同一プロセス内のスレッド＋新規イベントループで直接実行（`run_in_new_loop`）する。
  - これにより、外部の HTTP サーバー（Flask ポート 8000）や廃止済み Cloud Functions への外部依存をゼロ化し、コンテナ内部で自己完結してミリ秒単位で高速処理する。
- **廃止済み旧 Cloud Functions URL の完全撤廃**:
  - 旧アーキテクチャの残骸である `https://us-central1-sumifu.cloudfunctions.net` をコードベースから完全排除し、未設定時のフォールバックは環境変数 `API_BASE_URL` / `EVALUATION_API_URL` またはローカル参照（`http://127.0.0.1:8000`）へ統一する。


