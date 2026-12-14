# New Relic 統合監視 要件定義書

## 1. 概要
本要件定義書は、不動産クローラーシステム（Cloud Run API、クローラーワーカー、Slackエージェント）における New Relic APM（アプリケーション・パフォーマンス・モニタリング）、Synthetics（外形監視・死活ヘルスチェック）、および GCP インフラ（Secret Manager、Cloud Run）統合監視の仕様と受入基準を定義する。

## 2. 背景・目的
- **背景**: 不動産クローラーおよび価格推定 API は Cloud Run サーバーレス環境で稼働しており、レイテンシのスパイク、DB クエリの遅延、メモリ使用量、外部ポータルスクレイピング時のエラー等を統合的かつリアルタイムに可視化・アラート通知する仕組みが不足していた。
- **目的**: New Relic を導入し、以下の3本柱で一元監視を実現する:
  1. **Python APM**: トランザクション処理時間、DB・外部HTTP呼び出し、エラーの自動トレース。
  2. **GCP Cloud Run / Terraform 連携**: Secret Manager によるライセンスキーの安全な一元管理と各 Cloud Run サービスへの自動注入。
  3. **New Relic Synthetics (外形監視)**: 公開 API エンドポイント（`/health`）に対する定期死活・レイテンシ監視の自動化。

## 3. 機能要件

### FR-01: ヘルスチェックエンドポイントの提供
- `/` および `/health` に対する GET リクエストに対し、HTTP 200 OK かつ JSON 形式（`status: ok`, `timestamp`）で即座に応答すること。
- API キー認証のバイパス対象とし、外部ヘルスチェッカーや Synthetics からの監視を妨げないこと。

### FR-02: Python APM エージェント自動計装
- アプリケーション起動時に `NEW_RELIC_LICENSE_KEY` 環境変数が存在する場合、`newrelic.agent.initialize()` により自動的に APM 計装を開始すること。
- 環境変数が未設定の場合（ローカル開発・テスト時など）は、エラー終了することなく透過的にスキップ（フォールバック）すること。
- ライセンスキーの前後の空白・改行（Secret 登録時の末尾改行混入等）は除去してから利用し、空白のみの値は未設定として扱うこと（Issue #529）。
- アプリケーション名（`NEW_RELIC_APP_NAME`）および分散トレーシング（`NEW_RELIC_DISTRIBUTED_TRACING_ENABLED`）の設定をサポートすること。

### FR-03: Terraform ＆ Secret Manager 管理
- Secret Manager に `realestate-new-relic-license-key-${var.environment}` を定義すること。Secret 値は前後の空白・改行を含めずに登録すること（`printf '%s'` 等で登録し、`echo` による末尾改行混入を避ける）。
- Cloud Run API サービス（`realestate-api-${var.environment}`）、クローラーワーカーサービス、および主要 Cloud Run Job（`realestate-crawler-pipeline-${var.environment}`, `realestate-ml-pipeline-${var.environment}`, `realestate-crawler-dispatcher-${var.environment}`, `realestate-recrawl-anomalies-${var.environment}`）において、Secret Manager から `NEW_RELIC_LICENSE_KEY` を安全に環境変数として注入し、APM 直接ログ送信（Logs in Context）環境変数を明示設定すること（Issue #2193）。
- Cloud Run 実行 SA（`crawler-runner-${var.environment}`）に対し、当該 New Relic ライセンスキー Secret への `roles/secretmanager.secretAccessor` を Terraform（`terraform/iam.tf` の `secret_accessor`）で付与すること。付与漏れにより `SecretsAccessCheckFailed` で新リビジョンが Ready にならない状態を防止する。

### FR-04: Synthetics 外形監視の自動構成
- New Relic NerdGraph (GraphQL API) を介して、本番 API の `/health` エンドポイントに対する死活監視（Ping / Simple Monitor）を自動登録・構成できるスクリプトを提供すること。
- 監視間隔は 5 分、主要ロケーション（東京 `AP_NORTHEAST_1` 等）からのヘルスチェックを可能とすること。

### FR-05: Docker コンテナ & インフラ深層監視
- `newrelic-infra` エージェント構成（`docker-compose.newrelic.yml`）を提供し、ローカル・バッチ実行時および GCE ホスト上の Docker ソケット経由で各コンテナの CPU、メモリ、スロットリング、ネットワーク、I/O メトリクスを常時収集すること。
- ProxySQL および Cloud SQL (MySQL) 接続プール・スロークエリ監視のインテグレーション定義（`nri-mysql`）を提供すること。

### FR-06: アプリ直接ログ送信 (APM Logs in Context) ＆ GCP インフラログ統合 (Issue #2193)
- **アプリログの直接リアルタイム送信（APM Application Logging Forwarding）**:
  - `init_new_relic()` 初期化時にデフォルトで `NEW_RELIC_APPLICATION_LOGGING_ENABLED=true`, `NEW_RELIC_APPLICATION_LOGGING_FORWARDING_ENABLED=true`, `NEW_RELIC_APPLICATION_LOGGING_FORWARDING_CONTEXT_DATA_ENABLED=true`, `NEW_RELIC_APPLICATION_LOGGING_METRICS_ENABLED=true` を有効化し、Python 標準 `logging` の出力を New Relic Logs（Live Tail 対応）へ数秒遅延で直接送信すること（環境変数による明示的な `"false"` オーバーライドを尊重）。
  - APM トレース ID（`trace.id` / `span.id`）との自動紐付け（Logs in Context）により、障害発生時にトレース・DB クエリ・ログをシームレスに横断分析可能とすること。
  - バッチジョブ（`run_ml_pipeline.py`, `run_dispatcher.py` 等）でも `init_new_relic()` および終了時 `shutdown_new_relic()` を呼び出し、未送信ログ・イベントを確実にフラッシュすること。
- **インフラ＆プラットフォームログの補完転送（二重取り込み防止）**:
  - Cloud SQL（`cloudsql_database`）、ProxySQL VM（`gce_instance`）、および Cloud Run プラットフォームログ（`requests`・`stderr`・`system`）は `terraform/new_relic_gcp_integration.tf` の Pub/Sub Push サブスクリプション経由で New Relic Log Management へリアルタイム転送すること。
  - `cloud_run_revision` / `cloud_run_job` の `stdout`（APM 直接送信と重複するアプリログ）は Cloud Logging Sink フィルタで除外（`NOT logName:"run.googleapis.com%2Fstdout"`）し、二重取り込みによる無料枠浪費を防止すること。
- Deploy 用 GitHub Actions SA（`github-actions-crawler@...`、`secrets.GCP_SERVICE_ACCOUNT` と同一）に `roles/logging.configWriter` を付与し、New Relic log 用 Pub/Sub トピックには topic 限定でカスタムロール `projects/${project_id}/roles/pubsubTopicIamManager`（`pubsub.topics.get` / `getIamPolicy` / `setIamPolicy` のみ）を付与すること。これにより `logging.sinks.create` と sink writer の topic IAM 更新が CI Terraform Apply で成功する（`roles/pubsub.admin` はプロジェクト／トピックいずれにも付与しない。Checkov CKV_GCP_42 / Trivy GCP-0007 回避）。

### FR-07: GenAI / LLM 監視 (New Relic AI Monitoring)
- 不動産パース時における Gemini 等の LLM 呼び出しに対し、プロンプト/完了トークン数、推論レイテンシ、推論コスト（推定 USD）、および成否ステータスを New Relic カスタムイベント（`LlmEvent`）またはメトリクスとして記録する共通ヘルパーを提供すること。
- LLM API 呼び出しのレート制限（HTTP 429）やエラー発生時に New Relic へエラーレポート（`notice_error`）すること。

### FR-08: デプロイ変更追跡 (Change Tracking)
- CI/CD（GitHub Actions）や手動デプロイ時に、デプロイバージョン、Git コミットハッシュ、変更ログ、実行者を New Relic NerdGraph Change Tracking API へ通知するスクリプト（`notify_new_relic_deployment.py`）を提供すること。
- リリース前後のエラー率やレイテンシ変動を New Relic ダッシュボード上で自動マーキング・追跡可能とすること。

### FR-09: クローラー特化 NRQL アラートルール自動構成
- クローラー運用に特化した New Relic アラートポリシー（`RealEstate Crawler Operations`）および以下の NRQL アラート条件をプロビジョニングする自動化スクリプト（`setup_new_relic_crawler_alerts.py`）を提供すること:
  1. **ゼロ件取得失敗 (Zero-Count Failure)**: クロール結果が 0 件のジョブの検出。
  2. **パース性能劣化 (Parse Performance Degradation)**: 静的パーサーが 1.0 秒/件を超過した場合の警告。
  3. **対象サイト拒絶急増 (Target Site 403/429 Spike)**: スクレイピングブロックやレート制限の急増。
  4. **コンテナリソース高負荷 (Container High CPU/Memory)**: メモリ使用率 85% 超の OOM 予兆検知。

### FR-11: 外部HTTP通信レイテンシ＆ステータス監視 (HttpRequestEvent)
- 各ポータル（homes, athome, tokyu, sumifu等）へのHTTPリクエストにおいて、URLドメイン/サイト名、HTTPステータスコード、レスポンスタイム（ミリ秒）、レスポンスサイズ（bytes）を New Relic カスタムイベント（`HttpRequestEvent`）として記録すること。
- 403 (Cloudflare/Bot検知) や 429 (Rate Limit) などの異常ステータスを即時検知・分析可能とすること。

### FR-12: データベース・クエリ性能監視 (DatabaseEvent)
- 物件データのバルク保存処理（Bulk Upsert / Insert）において、テーブル名、操作種別（upsert/insert/select）、処理レコード件数、実行所要時間（ミリ秒）、成否ステータスを New Relic カスタムイベント（`DatabaseEvent`）として記録すること。

### FR-13: パーサー詳細＆セレクター欠損監視 (ParserEvent)
- 各物件のパース処理において、純パース処理時間（ミリ秒）、必須フィールド抽出率（価格、面積、間取り等の欠損有無）、サイト名、物件種別を New Relic カスタムイベント（`ParserEvent`）として記録すること。

### FR-14: 機械学習（ML）価格推定パイプライン監視 (MlInferenceEvent)
- ML一括価格推定バッチにおいて、モデル種別（mansion/kodate/tochi等）、推定件数、推論所要時間（ミリ秒）、割安物件検知件数、スキップ件数を New Relic カスタムイベント（`MlInferenceEvent`）として記録すること。

### FR-15: 全方位統合ダッシュボード自動構築 (Comprehensive Dashboard)
- クローラー運用、HTTP通信、DB性能、パーサー品質、コンテナリソース（CPU/メモリ使用率およびサイズ縮小監視）、LLM利用状況、ML価格推定、エラーログ、外形監視の全メトリクスを一元可視化する NerdGraph ベースのダッシュボード自動構築・再構築スクリプト（`setup_new_relic_dashboard.py`）を提供すること。
- インスタンスサイズ縮小（Issue #809 / #814）に伴う CPU 利用率、CPU積算秒、メモリ使用率（%）、メモリ使用量 vs 制限値（MB）をコンテナ別（Crawler Pipeline, ML Pipeline 等）に時系列比較およびピーク・平均サマリーとして可視化すること。

### FR-16: API スローリクエスト＆DB接続障害リアルタイム診断ログ (Issue #2193)
- `realestate-api` において、処理時間が閾値（デフォルト 5,000ms、環境変数 `API_SLOW_REQUEST_THRESHOLD_MS` で変更可能）を超過したレスポンスに対し、`[API SlowRequest]` 警告ログ（エンドポイント、ステータスコード、所要時間、`db_host`, `db_port`）を出力すること。
- リクエスト処理中に未捕捉例外（MySQL/ProxySQL 接続タイムアウト、`OperationalError` 等）が発生した際、`teardown_request` フックで `[API Exception]` エラーログ（エンドポイント、所要時間、例外型、エラー詳細、`db_host`, `db_port`）を出力し、あわせて New Relic APM へ `notice_error()` で報告すること。
- これにより「DB 不使用エンドポイントは高速応答するが、Cloud SQL 参照エンドポイントのみタイムアウトする」障害時に、New Relic Live Tail / Logs / APM から (1) Cloud SQL・ProxySQL VM 稼働ログ、(2) API の DB 接続エラー・タイムアウトログ、(3) 同時実行中のクローラー・ML ジョブ負荷を即座に横断特定可能とすること。

## 4. 非機能要件
- **NFR-01 (セキュリティ)**: ライセンスキー・API キー等の機密情報はリポジトリへコミットせず、`.env` および GCP Secret Manager にて秘匿管理すること。
- **NFR-02 (可用性・耐障害性)**: New Relic 連携の失敗（ネットワーク障害、キー無効等）によって、クローラーや API のコア機能が起動不能に陥らない（Graceful Degradation）こと。
- **NFR-03 (パフォーマンス)**: エージェント導入およびメトリクス送信によるオーバーヘッドを最小限（1件あたり数ミリ秒以内）に抑えること。
- **NFR-04 (API タイムアウト保証)**: New Relic NerdGraph / REST API への通信は有限時間タイムアウト（最大10秒、NFR-021）を遵守すること。

## 5. 受入基準 (Acceptance Criteria)
- [x] 【基準1】Python APM エージェント（newrelic）が設定され、環境変数が有効な場合に自動計装されること
- [x] 【基準2】Terraform および Secret Manager 定義に New Relic ライセンスキー連携が定義され、Cloud Run サービスへ安全に注入可能であること
- [x] 【基準3】New Relic Synthetics（外形監視・死活ヘルスチェック）設定スクリプト/定義が存在し、API エンドポイント監視が自動構成できること
- [x] 【基準4】Docker コンテナおよび DB/ProxySQL 監視設定ファイル（`docker-compose.newrelic.yml`）が整備されていること
- [x] 【基準5】GCP Cloud Logging ➔ New Relic 転送ログルーター Terraform 定義が存在すること
- [x] 【基準6】GenAI / LLM パース時のトークン数・レイテンシ・コスト計測連携ヘルパーが実装されていること
- [x] 【基準7】デプロイ通知スクリプト（Change Tracking）およびクローラー特化 NRQL アラート設定スクリプトが実装されていること
- [x] 【基準8】HTTP通信、DB、パース、ML推論メトリクスの記録ヘルパーが実装されていること
- [x] 【基準9】全メトリクスを参照可能な統合ダッシュボード自動構築スクリプト（`setup_new_relic_dashboard.py`）が実装されていること
- [ ] 【基準10】SDD 仕様ドキュメント（要件定義・基本設計・内部設計）が同期更新されていること
- [ ] 【基準11】単体テスト・ローカル静的解析（SonarCloud / CodeRabbit CLI）を 100% 通過すること
