# New Relic 統合監視 内部詳細設計書

## 1. モジュールおよびファイル構成
- `src/crawler/package/utils/newrelic_helper.py`: New Relic APM の安全な初期化ヘルパー関数、GenAI / LLM メトリクス記録、クローラー実行統計カスタムイベント記録。
- `src/crawler/main.py`: ヘルスチェックルート（`/`, `/health`）の実装および `init_new_relic()` の呼び出し。
- `docker-compose.newrelic.yml`: New Relic Infrastructure エージェントおよびコンテナ監視定義。
- `terraform/new_relic_gcp_integration.tf`: GCP Cloud Logging ➔ New Relic ログ転送 Pub/Sub トピック・ログシンク・Push サブスクリプション。
- `src/crawler/scripts/setup_new_relic_synthetics.py`: NerdGraph GraphQL API を利用した Synthetics 外形監視の登録・更新 CLI。
- `src/crawler/scripts/notify_new_relic_deployment.py`: NerdGraph Change Tracking API を利用したデプロイイベント通知スクリプト。
- `src/crawler/scripts/setup_new_relic_crawler_alerts.py`: クローラー特化の NRQL アラートポリシー＆条件プロビジョニングスクリプト。
- `src/crawler/tests/unit/test_new_relic_full_stack.py`: GenAI メトリクス、クローラーイベント、デプロイ通知、NRQL アラート設定の包括的単体テスト。
- `terraform/secrets.tf`: Secret Manager 定義。
- `terraform/iam.tf`: `google_secret_manager_secret_iam_member.secret_accessor` の `for_each` に `new_relic_license_key` を含め、`crawler-runner` SA へ Secret Accessor を付与。加えて Deploy SA（`var.github_actions_sa_email` = `secrets.GCP_SERVICE_ACCOUNT`）へ `roles/logging.configWriter` を付与し、New Relic log sink 作成を可能にする。Pub/Sub は `new_relic_gcp_integration.tf` で New Relic トピック限定の `google_pubsub_topic_iam_member.github_actions_newrelic_topic_iam`（カスタムロール `pubsubTopicIamManager`）を付与し、sink writer の topic IAM 更新を可能にする。
- `terraform/cloud_run_api_service.tf`, `terraform/cloud_run_crawler_service.tf`, `terraform/cloud_run_job.tf`: 環境変数注入設定。

## 2. 実装詳細

### 2.1 `newrelic_helper.py`
```python
import os
import logging
from typing import Optional, Dict, Any

logger = logging.getLogger(__name__)

def init_new_relic() -> bool:
    """Initialize New Relic APM agent if NEW_RELIC_LICENSE_KEY is configured."""
    license_key = os.getenv("NEW_RELIC_LICENSE_KEY", "").strip()
    if not license_key:
        return False
    # エージェントは環境変数を直接参照するため、正規化済みの値を書き戻す (Issue #529)
    os.environ["NEW_RELIC_LICENSE_KEY"] = license_key

    app_name = os.getenv("NEW_RELIC_APP_NAME", "realestate-crawler")
    try:
        import newrelic.agent
        newrelic.agent.initialize()
        logger.info(f"New Relic APM agent initialized for app: {app_name}")
        return True
    except Exception as e:
        logger.warning(f"Failed to initialize New Relic APM agent: {e}")
        return False

def record_llm_event(
    model_name: str,
    prompt_tokens: int,
    completion_tokens: int,
    duration_ms: float,
    status: str = "success",
    error_msg: Optional[str] = None,
    cost_usd: Optional[float] = None,
    metadata: Optional[Dict[str, Any]] = None,
) -> bool:
    """Record LLM/GenAI invocation telemetry to New Relic custom events (LlmEvent)."""
    # newrelic.agent.record_custom_event("LlmEvent", params)
    ...

def record_crawler_metrics(
    site_name: str,
    property_type: str,
    count: int,
    duration_sec: float,
    zero_count: bool = False,
    status: str = "success",
    metadata: Optional[Dict[str, Any]] = None,
) -> bool:
    """Record crawler run metrics to New Relic custom events (CrawlerExecution)."""
    ...

def notice_error(error: Exception, custom_params: Optional[Dict[str, Any]] = None) -> bool:
    """Safely report exception to New Relic APM with custom attributes."""
    ...
```

### 2.2 `main.py` ヘルスチェックルート追加
```python
@app.route('/health', methods=['GET'])
@app.route('/', methods=['GET'])
def health_check():
    return jsonify({
        "status": "ok",
        "service": "realestate-api",
        "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat()
    }), 200
```

### 2.3 Synthetics プロビジョニング NerdGraph クエリ
```graphql
mutation CreateSyntheticsMonitor($accountId: Int!, $monitor: SyntheticsCreateSimpleMonitorInput!) {
  syntheticsCreateSimpleMonitor(accountId: $accountId, monitor: $monitor) {
    errors {
      description
      type
    }
    monitor {
      id
      name
      status
      period
      uri
    }
  }
}
```

### 2.4 Change Tracking GraphQL Mutation
```graphql
mutation CreateDeployment($deployment: ChangeTrackingDeploymentInput!) {
  changeTrackingCreateDeployment(deployment: $deployment) {
    deploymentId
    entityGuid
  }
}
```

### 2.5 クローラー NRQL アラート条件
```sql
-- ゼロ件取得失敗アラート
SELECT count(*) FROM CrawlerExecution WHERE zero_count = true OR (count = 0 AND status != 'no_updates') FACET site_name

-- パース速度劣化（> 1.0秒/件）
SELECT average(duration_sec / count) FROM CrawlerExecution WHERE count > 0 FACET site_name

-- 対象サイト 403 / 429 拒絶急増
SELECT count(*) FROM CrawlerExecution WHERE status IN ('blocked_403', 'rate_limited_429') FACET site_name
```

### 2.6 パイプライン・バッチクローラー実行時の計装
```python
# run_pipeline.py / run_all_crawlers.py 冒頭
from package.utils.newrelic_helper import init_new_relic, record_crawler_metrics
init_new_relic()

# run_all_crawlers.py での各ジョブ終了時
record_crawler_metrics(
    site_name=company,
    property_type=ptype,
    count=scraped_cnt,
    duration_sec=float(elapsed),
    zero_count=(scraped_cnt == 0 and status == "success"),
    status=status,
    metadata={"exit_code": exit_code, "error_msg": error_msg or ""}
)
```

### 2.7 外部 HTTP 通信計装 (`record_http_request`)
```python
def record_http_request(
    domain: str,
    method: str,
    status_code: int,
    duration_ms: float,
    response_bytes: int = 0,
    site_name: Optional[str] = None,
    is_blocked: bool = False,
    metadata: Optional[Dict[str, Any]] = None,
) -> bool:
    """Record outgoing HTTP scraping request telemetry (HttpRequestEvent)."""
    # newrelic.agent.record_custom_event("HttpRequestEvent", params, application=_get_application())
    ...
```

### 2.8 データベース操作計装 (`record_database_operation`)
```python
def record_database_operation(
    table_name: str,
    operation: str,
    duration_ms: float,
    row_count: int = 0,
    status: str = "success",
    error_msg: Optional[str] = None,
    metadata: Optional[Dict[str, Any]] = None,
) -> bool:
    """Record database bulk upsert / query telemetry (DatabaseEvent)."""
    # newrelic.agent.record_custom_event("DatabaseEvent", params, application=_get_application())
    ...
```

### 2.9 パーサー詳細計装 (`record_parser_metrics`)
```python
def record_parser_metrics(
    site_name: str,
    property_type: str,
    duration_ms: float,
    total_fields: int,
    extracted_fields: int,
    missing_fields: int,
    missing_ratio: float,
    status: str = "success",
    metadata: Optional[Dict[str, Any]] = None,
) -> bool:
    """Record parser DOM processing speed and field completeness (ParserEvent)."""
    # newrelic.agent.record_custom_event("ParserEvent", params, application=_get_application())
    ...
```

### 2.10 ML 推論計装 (`record_ml_inference_metrics`)
```python
def record_ml_inference_metrics(
    model_type: str,
    duration_ms: float,
    evaluated_count: int,
    bargain_count: int,
    skipped_count: int = 0,
    status: str = "success",
    metadata: Optional[Dict[str, Any]] = None,
) -> bool:
    """Record ML bulk inference performance and bargain property detection (MlInferenceEvent)."""
    # newrelic.agent.record_custom_event("MlInferenceEvent", params, application=_get_application())
    ...
```

### 2.11 統合ダッシュボード自動構築スクリプト (`setup_new_relic_dashboard.py`)
- NerdGraph GraphQL API を使用し、既存の古いダッシュボードを削除（`dashboardDelete`）した上で、最新の統合ダッシュボード（`dashboardCreate`）を自動作成する。
- ページ構成 / ウィジェット:
  1. **クローラー総合サマリー & スループット**: `CrawlerExecution` の総件数、所要時間、zero_count 発生推移。
  2. **並列度最適化・ハードウェア/NWリソース分析 (Concurrency Tuning & Hardware Resources)** (Issue #1185):
     - 並列度別 CPU使用率・システムCPU使用率推移 (`ContainerSample` の `cpuPercent`, `systemCpuPercent` FACET `parallel`)
     - ネットワーク送受信レート (KB/s) および TCP接続数推移 (`netRecvRateKbps`, `netSentRateKbps`, `tcpEstablishedCount`)
     - 並列度別 処理スループット (Items/sec) 比較 (`CrawlerExecution` の `items_per_sec` FACET `parallel`, `playwright_parallel`)
     - 並列度・ハードウェア/NWリソース飽和度サマリーマトリクス (Max/Avg CPU%, Max Mem MB, Max Recv KB/s, Max TCP)
  3. **HTTP 通信・耐ブロック監視**: `HttpRequestEvent` のステータスコード分布（200 vs 403 vs 429）、平均レスポンス時間。
  4. **DB / ProxySQL パフォーマンス**: `DatabaseEvent` のテーブル別保存所要時間、保存件数、エラー。
  5. **パーサー品質 & フィールド欠損率**: `ParserEvent` の純パース時間、必須フィールド抽出率。
  6. **Cloud Run コンテナリソース＆サイジング監視**:
     - `ContainerSample` のメモリ使用率（%）および 85% アラート閾値推移
     - メモリ使用量（MB）vs メモリ制限上限（Limit MB）
     - コンテナ 毎分CPU利用率（%）推移（cpuPercent, systemCpuPercent）
     - インスタンスサイズ適正化サマリーテーブル（コンテナ別 Max/Avg メモリ% & MB、Max CPU Peak %）
  7. **Gemini GenAI 利用状況 & コスト**: `LlmEvent` のトークン消費、推定コスト（USD）、レスポンス時間。
  8. **ML 価格推定 & お宝物件**: `MlInferenceEvent` の推定件数、割安物件検知数。
  9. **外形監視 & ログ**: `SyntheticCheck` の可用性、直近のエラーログ（`Log`）。

### 2.12 最適並列度探索 NRQL クエリ集 (Issue #1185)
New Relic Query Builder にて以下のクエリを実行することで、CPU・ネットワーク・メモリの消費率から最適並列度を特定できる：

1. **並列度別 CPU使用率・システム負荷の比較**:
   ```sql
   SELECT average(cpuPercent) AS 'Avg Proc CPU%', max(cpuPercent) AS 'Max Proc CPU%', average(systemCpuPercent) AS 'Avg Sys CPU%' FROM ContainerSample SINCE 7 days ago FACET parallel, playwright_parallel
   ```
2. **ネットワーク帯域消費レート (KB/s) と並列度の相関**:
   ```sql
   SELECT average(netRecvRateKbps) AS 'Recv KB/s', max(netRecvRateKbps) AS 'Peak Recv KB/s', average(tcpEstablishedCount) AS 'TCP Estab' FROM ContainerSample SINCE 7 days ago FACET parallel TIMESERIES
   ```
3. **並列度別の処理効率 (Items / sec / Job)**:
   ```sql
   SELECT average(items_per_sec) AS 'Items/sec', count(*) AS 'Jobs Completed' FROM CrawlerExecution SINCE 7 days ago FACET parallel, playwright_parallel
   ```
4. **メモリ消費と並列度の関係**:
   ```sql
   SELECT max(memoryUsageMb) AS 'Peak Mem MB', average(memoryPercent) AS 'Avg Mem %' FROM ContainerSample SINCE 7 days ago FACET parallel, playwright_parallel
   ```

### 2.13 アプリ直接ログ送信 (APM Logs in Context) ＆ DB/API タイムアウト診断設計 (Issue #2193)
1. **`newrelic_helper.py` での APM ログ直接転送デフォルト有効化**:
   - `init_new_relic()` 実行時、以下の環境変数を `os.environ.setdefault(...)` で設定した上で `agent.initialize()` を呼び出す（呼び出し側で明示的に `"false"` が指定された場合はそれを尊重）:
     - `NEW_RELIC_APPLICATION_LOGGING_ENABLED="true"`
     - `NEW_RELIC_APPLICATION_LOGGING_FORWARDING_ENABLED="true"`
     - `NEW_RELIC_APPLICATION_LOGGING_FORWARDING_CONTEXT_DATA_ENABLED="true"`
     - `NEW_RELIC_APPLICATION_LOGGING_METRICS_ENABLED="true"`
   - Python 標準 `logging` の全ログが `trace.id` / `span.id` / `entity.name` 付きで New Relic Logs（Live Tail）へ数秒遅延で直接転送される。
2. **Cloud Logging Sink 二重取り込み防止 (`terraform/new_relic_gcp_integration.tf`)**:
   - `google_logging_project_sink.new_relic_log_sink` のフィルタで `cloudsql_database` と `gce_instance`（ProxySQL VM）を全件維持しつつ、`cloud_run_revision` と `cloud_run_job` は `NOT logName:"run.googleapis.com%2Fstdout"` でアプリ通常出力を除外し、`requests`（504/5xx タイムアウト）・`stderr`・`system`（OOM/クラッシュ）のみ補完転送する。
3. **全主要 Cloud Run サービス・ジョブへの New Relic 配線**:
   - `estimation_api_service`, `crawler_worker_service`, `crawler_pipeline_job`, `ml_pipeline_job`, `crawler_dispatcher_job`, `recrawl_anomalies_job` に `NEW_RELIC_LICENSE_KEY`, `NEW_RELIC_APP_NAME`, `NEW_RELIC_DISTRIBUTED_TRACING_ENABLED`, `NEW_RELIC_APPLICATION_LOGGING_*` を注入。
   - `run_ml_pipeline.py` / `run_dispatcher.py` にも `init_new_relic()` および終了時 `shutdown_new_relic()` を組み込む。
4. **API スローリクエスト・DB障害診断フック (`api_logger.py`)**:
   - `log_api_response`: 経過時間 `duration_ms >= API_SLOW_REQUEST_THRESHOLD_MS`（デフォルト `5000`）のとき `[API SlowRequest]` を `WARNING` ログ出力（`db_host`, `db_port`, `status`, `duration_ms` 付き）。
   - `log_api_exception`（`app.teardown_request`）: 未捕捉例外発生時に `[API Exception]` を `ERROR` ログ出力（`endpoint`, `method`, `duration_ms`, `db_host`, `db_port`, `error_type`）し、`notice_error()` へ報告。
5. **障害切り分け用 NRQL クエリ（Live Tail / Query Builder）**:
   - **API の DB 接続エラー・スローリクエスト確認**:
     ```sql
     SELECT timestamp, level, message, `entity.name`, `trace.id` FROM Log WHERE `entity.name` LIKE 'realestate-api-%' AND (message LIKE '%[API SlowRequest]%' OR message LIKE '%[API Exception]%' OR message LIKE '%OperationalError%' OR message LIKE '%MySQL%' OR level IN ('ERROR', 'WARNING')) SINCE 1 hour ago LIMIT 100
     ```
   - **Cloud SQL / ProxySQL VM の稼働・エラー確認**:
     ```sql
     SELECT timestamp, severity, `resource.type`, message FROM Log WHERE `resource.type` IN ('cloudsql_database', 'gce_instance') SINCE 1 hour ago LIMIT 100
     ```
   - **同時実行中のクローラー・ML ジョブ負荷・DB 接続数確認**:
     ```sql
     SELECT max(dbConnectionsOpen), max(cpuPercent), max(memoryUsageMb) FROM ContainerSample FACET containerName SINCE 1 hour ago TIMESERIES
     ```

## 3. テスト計画
- `test_record_http_request`: 正常・ブロックステータス、レスポンス時間の送信検証。
- `test_record_database_operation`: DB保存所要時間、件数、エラーの送信検証。
- `test_record_parser_metrics`: パーサー処理時間、欠損率計算の送信検証。
- `test_record_ml_inference_metrics`: ML推論件数、割安検知数の送信検証。
- `test_container_sample_concurrency_and_net_rates`: `ContainerSample` への並列度情報およびネットワーク送受信レート付与の検証 (Issue #1185)。
- `test_crawler_execution_concurrency_attributes`: `CrawlerExecution` への並列度情報付与の検証 (Issue #1185)。
- `test_setup_new_relic_dashboard`: ダッシュボード削除および作成 GraphQL ペイロードの組み立てと有限タイムアウト処理を検証。
- `test_new_relic_direct_log_forwarding`: APM ログ直接送信デフォルト有効化・オーバーライド、API スローリクエスト/例外診断ログ、全主要 Cloud Run Terraform 配線、二重取り込み除外フィルタ、バッチスクリプトの `init_new_relic`/`shutdown_new_relic` 呼び出しを検証 (Issue #2193)。

