# 環境制御およびヘッドレス運用ポリシー (Environment Control Policy)

## 1. 目的と存在理由 (Why)
開発やパイプラインの実行にあたり、ユーザーへ環境準備の手間を返さず、かつユーザーのデスクトップ作業（GUI画面）を一切妨害しないことを目的とします。

---

## 2. コア規範 (Rules & Boundaries)

### 2.1. 自律準備の義務 (Self-Sufficiency)
- Docker やローカルサービスが停止していても、「起動してください」とユーザーに作業を丸投げしない。
- 必要なランタイムはエージェント自身の手で自律的に準備・起動してから作業を完遂すること。

### 2.2. 完全ヘッドレス原則 (Strictly Headless / Background-Only)
- エージェントは CLI・サービス・デーモンとしてのみ環境を制御する。
- ユーザーのデスクトップにウィンドウをポップアップさせたり、GUI アプリケーション（`Docker Desktop.exe` 等）を直接開く行為は「ユーザーの作業領域への不法侵入」とみなし全面厳禁とする（`.agents/hooks.json` の `PreToolUse` フックにより機械的にも遮断される）。
- 具象手順: [docker_daemon_management.md](../../docs/runbooks/docker_daemon_management.md)

### 2.3. 共有インフラ保護原則 (Shared Infrastructure Protection)
- 複数セッションや本番定期パイプラインで共有されるインフラリソース（ProxySQL VM `proxysql-instance-prod`、Cloud SQL、VPC等）を、エージェントの自律判断で直接停止コマンド（`gcloud compute instances stop` 等）を発行して停止することを全面禁止とする。
- 停止が必要な場合は、必ず稼働中ジョブを検証する安全停止スクリプト（`src/crawler/scripts/ensure_resources_stopped.py`）を経由させること。

### 2.4. 実行環境の一貫性とパス解決原則 (Host & Container Execution Consistency)
- `.env` の設定（`EXECUTION_ENV=host` および `PYTHON_PATH`）に従い、ホスト上の Python 環境での直接実行および Docker コンテナ内実行の双方をサポートする（`AGENTS.md` 原則 1.1 準拠）。Docker コンテナ起動に無駄に固執してはならない。
- パス指定において `/app/` などの特定の絶対パスをハードコードしてはならない。常に `__file__` から動的に相対解決すること。

### 2.5. クラウド実行環境における Turbo mode 有効前提とリトライ継続原則 (Turbo Mode Enabled & Retry Continuity)
- リモート VM 環境では **Turbo mode は既に有効化されている**。
- VM 起動直後等に `apt-get` / `pip` / DNS 解決（`Temporary failure resolving`、`5(REFUSED)` 等）が一時的に失敗しても、「Turbo mode が無効」と判断して処理を停止したり、ユーザーへ設定変更を依頼したりしてはならない。必ず 15〜30 秒待機してリトライし、疎通回復後にタスクを完遂すること。
- また、ターミナルの `gcloud` CLI（`gcloud auth activate-service-account` 等）が pre-tool hook でブロックされた場合も処理を止めず、`GCP_SA_KEY_JSON` / `GOOGLE_APPLICATION_CREDENTIALS` 経由の Pure-Python GCE/IAP バックエンド（`run_all_crawlers.py --ensure-local-prod-infra --infra-backend=python`、`run_ttl_expired_recrawl.py --ensure-local-prod-infra`、`GceRestClient` / `PurePythonIapTunnelServer`）で続行すること。

