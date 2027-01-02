---
name: daily-ttl-recrawl
description: realestate_crawler の 14日TTL超過物件を全社・全件対象で日次再クロールし、完了後に transient_skipped / 警告・エラーの分析と実対処（プローブ・低並列再実行・コード/設定修正・PR→productionマージ・解消確認）および ProxySQL フェイルクローズ安全停止検証まで自律完遂するスキル。
---

# 日次 14日TTL超過物件 再クロール実行・エラー対処スキル (`daily-ttl-recrawl`)

`realestate_crawler` において、14日TTL超過物件の本番日次再クロールを全社・全件対象で実行・完了監視し、発生した問題の分析から対処・安全停止検証まで完遂する。

## 絶対遵守ルール
1. サブエージェント（`invoke_subagent` / `define_subagent`）およびスケジュールトリガー（`create_trigger`）はいかなる場合も絶対に使用せず、メインエージェント自身が直接実行すること。
2. **【14日超過全件対象（クォータ制限撤廃）】** `--company-ratio-quota` および `--daily-quota` は使用しない。14日TTLを超過している掲載中物件を毎日すべて対象として消化すること。
3. `gcloud` CLI コマンドの直接呼び出しは全面禁止（Pure-Python スクリプト `check_proxysql_status.py` / `ensure_resources_stopped.py` を使用）。
4. **【他セッション保護・フェイルクローズ絶対厳守】** 他のセッション・アクティブトラフィック・外部DB接続・Cloud Run/Build ジョブが稼働しているときは、いかなる理由があっても ProxySQL（`proxysql-instance-prod`）を停止してはならない。`--skip-traffic-check` や強制停止オプションの使用は全面禁止。安全ゲートが稼働維持（`skipped_reason`）と判断した場合は停止せず稼働維持のまま報告すること。
5. 非同期バックグラウンドタスクとして起動した後、全件完了（または 18:30 JST の自動停止完了）まで放置せず、完了メッセージを受け取って最終サマリー・対処結果・ProxySQL 安全ゲート判定結果を確認・報告すること。

## Step 0: クラウド環境セットアップ（最初必ず実行）
1. 依存パッケージ確認・導入（未導入時のみ）:
   `python3 -c "import aiohttp, MySQLdb, sqlalchemy, bs4, google.cloud.storage" 2>/dev/null || (sudo apt-get update -qq && sudo apt-get install -y -qq default-libmysqlclient-dev pkg-config && pip install -q -r src/crawler/requirements.txt pytest ruff)`
2. GCP サービスアカウント鍵の配置（Pure-Python 用）:
   `python3 -c "import os, json, base64, pathlib; v=os.environ.get('GCP_SA_KEY_JSON','').strip(); v=(base64.b64decode(v).decode() if v and not v.startswith('{') else v); obj=(json.loads(v, strict=False) if v else None); pathlib.Path('/tmp/gcp_sa.json').write_text(json.dumps(obj)) if obj else None" && test -f /tmp/gcp_sa.json`

## Step 1: 最新 master 反映
`git fetch origin master && git merge --ff-only origin/master`

## Step 2: 14日TTL超過物件 全件再クロール起動
以下をバックグラウンド（長時間実行時は `IsDaemon: true` 等、短時間タイムアウトによる強制終了を防ぐ方式）で起動する：
```bash
GOOGLE_APPLICATION_CREDENTIALS=/tmp/gcp_sa.json PYTHONPATH=src/crawler PYTHONIOENCODING=utf-8 STORAGE_BACKEND=gcs GCS_BUCKET_NAME=realestate-images-sumifu-prod python3 -u src/crawler/scripts/ops/run_ttl_expired_recrawl.py --ensure-local-prod-infra --ttl-days 14 --concurrency 40 --domain-concurrency 3 --weak-domain-concurrency 2 --playwright-concurrency 2 --db-concurrency 8 --db-batch-size 100 --stop-at-jst 18:30 --stop-proxysql-on-exit
```

## Step 3: 起動確認と完了待機
- 開始直後（約45秒後）に一度起動ログ（`SELECT 1 == 1`、対象件数、初期進捗）を確認して簡潔に開始報告を出力する。
- その後は無駄なポーリングループを行わず、全件完了または 18:30 JST 自動停止を待つ（途中で共有 ProxySQL 停止によるサーキットブレーカー終了通知が届いた場合で、かつ Cloud Run 日次クローラー稼働時間 01:00〜06:55 JST 外であれば Step 2 を再実行して自動復旧させる）。

## Step 4: 完了後の分析＋対処＋安全停止検証（分析だけで終了しないこと）
結果 JSON（`refreshed`, `delisted`, `transient_skipped`, `elapsed_sec` 等）と残存プロセス 0 件を確認した上で、必ず以下を実行する：

### 4-1. `transient_skipped`・警告・エラーの分析と実対処
`transient_skipped`、`unresolved_url`、`invalid_saved`、`item_error`、`error`、サーキットブレーカー発動、Playwright 取得エラー、DB一時切断等が 1 件以上発生していた場合は、**報告や別タスク提案だけで終了せず、ログと実HTML/レスポンスから該当URL・例外・原因を切り分けて具体的な対処まで実施する。**

- **A. 相手先サイトの 503・メンテナンス・タイムアウト・サーキットブレーカー発動（`SiteMaintenanceException`, `ServiceUnavailableException`, `CIRCUIT_BREAKER_OPEN`, `Timeout` 等）**:
  - 該当ドメインへ実際に軽量プローブ（HTTPステータス・レスポンス本文確認）を行い、「既に復旧済みか」「レート制限・並列度・User-Agent・Playwrightバイパス不備か」「クラウドIPブロックか」「相手先計画メンテか」を切り分ける。
  - 復旧している場合や一時混雑が解消している場合は、該当会社のみ低並列（例: `--company <comp> --concurrency 4 --domain-concurrency 1 --weak-domain-concurrency 1`）で再実行して消化を試みる（18:30 JST 以降等の時間帯制約がある場合は制約を明記した上で最小件数で疎通・解消検証）。
  - クラウドIPブロック・Playwright設定不備・過剰並列・リトライ/バックオフ不足・サーキットブレーカー閾値や `SiteMaintenanceException` 誤判定など、コード・設定側で恒久改善できる原因が見つかった場合は、`.worktrees/<branch-name>` 上で修正実装・テスト・コミット・PR作成・`master` ➔ `production` マージまで完了させる。
- **B. コード・パーサー・ルーティング・Playwright（`Page.content` 等）・DB接続起因の問題（`unresolved_url`, `invalid_saved`, `item_error`, `error`, `Lost connection` 等）**:
  - `.worktrees/<branch-name>` 上で根本修正・回帰テスト追加・`test_architecture_harness.py` / 関連 pytest 実行・コミット・PR作成・`master` ➔ `production` マージまで完了させ、該当URL/事案を再実行して解消を確認する。
- **C. 本当に外部要因のみでコード対処も即時再取得も不可能なもの**:
  - 一次証跡（HTTPステータス・本文抜粋・確認時刻・リトライ結果）と次回自動リトライ対象件数を明記する。

### 4-2. バイパスオプションなしの安全停止チェック（必須）
全処理（および再実行・修正検証）完了後、残存プロセス 0 件を確認し、以下を実行する：
```bash
GOOGLE_APPLICATION_CREDENTIALS=/tmp/gcp_sa.json PYTHONPATH=src/crawler python3 src/crawler/scripts/ensure_resources_stopped.py --instance-name=proxysql-instance-prod --zone=asia-northeast1-a
GOOGLE_APPLICATION_CREDENTIALS=/tmp/gcp_sa.json PYTHONPATH=src/crawler python3 src/crawler/scripts/ops/check_proxysql_status.py --check-safety
```
- 他セッション・アクティブトラフィック・外部DB接続・Cloud Run ジョブが存在する場合は絶対に停止せず `RUNNING` 維持（安全スキップ）を報告する。
- すべて 0 件かつ安全な場合のみ `TERMINATED` であることを確認する。
- 修正後に ProxySQL を再起動した場合も、上記と同一のフェイルクローズ安全ゲートを通して判定し、他セッション稼働中は絶対に停止しないこと。

### 4-3. 最終サマリー報告
実行結果サマリー、実施した対処内容（PR/マージリンク・再実行結果）、未解消の外部要因（一次証跡付き）、ProxySQL 安全ゲート判定結果を簡潔に報告して終了する。
