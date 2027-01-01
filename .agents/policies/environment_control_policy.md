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

### 2.3. 共有インフラ保護原則 (Shared Infrastructure Protection, Issue #2372, #2531)
- **他セッション・他ジョブ稼働中の ProxySQL 停止絶対禁止**:
  他のセッション（別リモートエージェントセッション、開発者のローカル環境、手動実行プロセス等）や他のジョブ（Cloud Run、クローラー、MLパイプライン等）が稼働している最中に、あるジョブのクリーンアップによって共有インフラ ProxySQL を停止することは**恒久的かつ絶対的に禁止**とする。
- **直接停止の全面禁止（機械的フック遮断）**:
  複数セッションや本番定期パイプラインで共有されるインフラリソース（ProxySQL VM `proxysql-instance-prod`、Cloud SQL、VPC等）を、エージェントやスクリプトが直接コマンド（`gcloud compute instances stop`、GCE REST API による直接停止 `POST .../stop`、Python ワンライナーによる停止等）を発行して停止することを全面禁止とする（`.agents/scripts/hook_guard.py` により機械的 Deny される）。
- **停止検証スクリプト（`ensure_resources_stopped.py` / `proxysql_safety.py`）経由の義務付け**:
  インフラ停止が必要な場合は、必ず安全停止モジュールを経由させなければならない。
- **フェイルクローズ原則（未確認時は停止絶対拒否）**:
  DB接続確認やメトリクス取得でエラー・例外・タイムアウト等が発生し、状態を100%安全と検証できない場合は、他セッションが存在する可能性を排除できないため**即座に停止を拒否（フェイルクローズ）**しなければならない。フェイルオープン（例外時に0件とみなして停止すること）は厳禁とする。
- **`--skip-traffic-check` の原則全面禁止**:
  直近のネットワーク通信量チェックをバイパスする `--skip-traffic-check` は、他セッションの通信を無視して停止させる危険なオプションであるため、日次再クロール・定期スクリプト・スケジュールトリガーでの使用を全面禁止とする。他セッション保護のため常にトラフィック検証を実施しなければならない。
- **他処理優先・停止スキップの3大必須条件（完全検証）**:
  ProxySQL インスタンスの停止は、以下の3大条件が**すべて成立している場合のみ**実行を許可し、1つでも条件を満たさない（他処理が稼働中・通信中・未確認）場合は**即座に停止をスキップして稼働を安全に維持**しなければならない：
  1. **Cloud Run ジョブ不在**: `realestate-crawler-pipeline`, `realestate-ml-pipeline`, `realestate-migrate` 等の稼働中ジョブが 0 件であること（取得失敗時は停止禁止）。
  2. **直近10分間の受信トラフィック 1MB 未満**: Cloud Monitoring の受信トラフィックが 1,048,576 バイト（1MB）未満であること（外部アクティブ通信なし。取得失敗時は停止禁止）。
  3. **DB 外部アクティブ接続不在**: MySQL `SHOW PROCESSLIST` において、システム監視アカウント（`root`, `cloudsqladmin`, `event_scheduler`, `monitor` 等）以外の外部クライアント接続（`sumifu` 等）が 0 件であること。外部ユーザーの接続は、たとえ `Sleep` であっても他セッション作業中であるため停止をブロックする（DB接続失敗時は停止禁止）。

### 2.4. 実行環境の一貫性とパス解決原則 (Host & Container Execution Consistency)
- `.env` の設定（`EXECUTION_ENV=host` および `PYTHON_PATH`）に従い、ホスト上の Python 環境での直接実行および Docker コンテナ内実行の双方をサポートする（`AGENTS.md` 原則 1.1 準拠）。Docker コンテナ起動に無駄に固執してはならない。
- パス指定において `/app/` などの特定の絶対パスをハードコードしてはならない。常に `__file__` から動的に相対解決すること。

### 2.5. クラウド実行環境における Turbo mode 有効前提とリトライ継続原則 (Turbo Mode Enabled & Retry Continuity)
- リモート VM 環境では **Turbo mode は既に有効化されている**。
- VM 起動直後等に `apt-get` / `pip` / DNS 解決（`Temporary failure resolving`、`5(REFUSED)` 等）が一時的に失敗しても、「Turbo mode が無効」と判断して処理を停止したり、ユーザーへ設定変更を依頼したりしてはならない。必ず 15〜30 秒待機してリトライし、疎通回復後にタスクを完遂すること。

### 2.6. gcloud CLI 依存の全面禁止と Pure-Python 実行原則 (Strict Pure-Python GCP Operations)
- エージェントおよびスクリプトは、ターミナルの `gcloud` CLI コマンド（`gcloud compute ...`、`gcloud auth ...` 等）に依存してはならず、その直接実行は機械的に全面禁止される（`.agents/scripts/hook_guard.py` による PreToolUse Deny）。
- GCE インスタンス（ProxySQL 等）の状態確認・起動・停止、IAP トンネル開設、Cloud Monitoring メトリクス取得、Cloud Run ジョブ状態確認等は、すべて `GOOGLE_APPLICATION_CREDENTIALS=/tmp/gcp_sa.json` に基づく Pure-Python 実装（`package.utils.gcp_iap_tunnel.GceRestClient`、`package.utils.proxysql_safety`、`scripts/ops/check_proxysql_status.py` 等）を用いて実行しなければならない。

### 2.7. 14日TTL超過物件の日次再クロール全件対象原則 (Full-Target Daily TTL Recrawl, Issue #2513)
- 14日TTL（`--ttl-days 14`）を超過している掲載中物件の日次再クロール（`run_ttl_expired_recrawl.py` / `run_kenbiya_ttl_recrawl.py`）では、従来の全社 1/14 平準化制限（`--company-ratio-quota 14`）および日次上限（`--daily-quota 8500`）は**廃止済み**であり、標準の定期実行では付与してはならない。
- 14日を超過している掲載中物件は**毎日全社・全件を対象**として消化する（`--company-ratio-quota` / `--daily-quota` / `--limit` は障害時の緊急絞り込みやスモークテスト等の明示的な手動指定時のみ後方互換オプションとして利用可能）。

### 2.8. 長時間実行ジョブの強制終了誤認防止 ＆ 完了網羅性検証原則 (Long-Running Job Non-Termination & Complete Execution Verification, Issue #2527)
- **ジョブ異常終了（非ゼロ終了コード / SIGKILL）の正常完了誤認の全面禁止**:
  - `run_command` やタスク実行において、exit code が 0 以外（exit code -1、シグナル停止、タイムアウト等）で終了した場合は、**絶対に「正常完了」とみなしてはならない**。必ず異常中断（タイムアウト・メモリ超過等）と判定し、直ちに原因究明と再実行を行うこと。
- **全ジョブ消化または停止リミット到達の一次証跡確認の義務**:
  - クローラー等のバッチ実行を「完了」と判定しインフラ停止やサマリー報告へ進む前に、以下のいずれかを**ログ・メトリクス等の一次証跡で確認**しなければならない：
    1. スケジューラに投入された全ジョブ（例: 全28社・95ジョブ）が処理完了（成功または失敗記録）していること。
    2. 設定された停止期限（`--stop-time`）に到達して `[StopTimeCutoff]` により整然と全プロセスが終了したこと。
- **リモート VM 環境における 10 分タイムアウト回避規約 (Persistent Session Enforcement)**:
  - リモートエージェント環境（devbox）で 10 分（600秒）を超える長時間実行ジョブ（日次全件クローラー、フルパイプライン等）を実行する際は、ツールの短時間タイムアウトによる SIGKILL 強制終了を防止するため、永続セッション（`tmux` 等）下で実行し、親プロセスの死活および各ジョブの進捗ログを一貫して追跡すること。

### 2.9. 全ジョブ 30分間隔定期進捗報告義務原則 (Mandatory 30-Minute Periodic Progress Reporting for All Jobs, Issue #2530)
- **恒久・全ジョブ適用**:
  - 日次クローラー（`run_all_crawlers.py`）だけでなく、本リポジトリで実行される**すべてのジョブ**（TTL再クロール `run_ttl_expired_recrawl.py`、フルパイプライン `run_pipeline.py`、MLパイプライン `run_ml_pipeline.py`、バルク価格推定 `run_bulk_ml_evaluation.py`、ポテンシャル同期 `sync_all_potentials.py`、および将来追加される全バッチジョブ）に対し、**30分（1800秒）ごとの定期進捗報告**を恒久的に義務付ける。
- **共通実装の強制 (`PeriodicProgressReporter`)**:
  - すべてのバッチジョブは共通ユーティリティ `package.utils.periodic_progress_reporter.PeriodicProgressReporter`（デフォルト 1800 秒間隔）をコンテキストマネージャ等で組み込み、経過時間・処理進捗・異常有無を 30 分ごとに構造化ログおよび Slack へ自動通知しなければならない。
  - 通知送信エラーは例外隔離し、本体ジョブを絶対に中断させないこと。
  - エージェント運用時においても、30分以上稼働するジョブを放置せず、30分間隔の進捗報告（および Slack 通知）が正常に出力されていることを確認・報告すること（`create_trigger` は禁止のため、必ずプロセス内デーモンスレッドまたはセッション内処理で実現すること）。

### 2.10. ジョブ完了時バックグラウンドタスク完全クリーンアップ義務原則 (Mandatory Background Task Cleanup on Completion, Issue #2806)
- **完了通知受信直後のクリーンアップ義務付け (No Lingering Tasks)**:
  - 長時間実行ジョブ（日次クローラー、14日TTL再クロール、フルパイプライン、MLパイプライン等）の完了通知を受信した際、サマリー作成やインフラ検証へ進む前に、**必ず直ちに `manage_task(Action='list')` を呼び出してアクティブなタスク状態を確認すること**。
  - 完了・不要となったバックグラウンドタスクが残存している場合は、放置せず直ちに `manage_task(Action='kill', TaskId=...)` を実行して完全にクリーンアップしなければならない（原則 5: 能動的自律完遂 ＆ 放置禁止原則の厳格適用）。
  - クローラー本体の終了後だけでなく、テスト実行・一時確認・診断用に起動したすべてのバックグラウンドタスクについても、処理終了時点で必ず `manage_task(Action='list')` ➔ `manage_task(Action='kill')` の確認・完全消去サイクルを完遂してから完了報告を行うこと。



