---
name: daily-cloud-crawlers
description: realestate_crawler のクラウド対応全社の本番日次クローラー（kenbiya/athome/homes/smtrc/keikyu 除外）を Pure-Python IAP トンネル経由で実行し、フェイルクローズ安全ゲートで ProxySQL を保護・停止検証するスキル。
---

# 日次クラウド対応クローラー実行スキル (`daily-cloud-crawlers`)

`realestate_crawler` において、クラウド対応の本番日次クローラー（`kenbiya`, `athome`, `homes`, `smtrc`, `keikyu` を除く登録全社）を実行・監視・安全停止検証する。
（`kenbiya` / `athome` はローカル実行、`homes` / `smtrc` / `keikyu` はクラウドIP WAFブロックのため恒久除外）

## 絶対遵守ルール
1. サブエージェント（`invoke_subagent` / `define_subagent`）および新規スケジュールトリガー（`create_trigger`）は絶対に使用せず、メインエージェント自身が直接実行すること。
2. `gcloud` CLI コマンドの直接呼び出しは全面禁止（Pure-Python スクリプト `check_proxysql_status.py` / `ensure_resources_stopped.py` / `package.utils.gcp_iap_tunnel` のみ使用）。
3. **【他セッション保護・フェイルクローズ絶対厳守】** 他のセッション・アクティブトラフィック・外部DB接続・Cloud Run/Build ジョブが稼働しているときは、いかなる理由があっても ProxySQL（`proxysql-instance-prod`）を停止してはならない。`--skip-traffic-check` や強制停止オプションの使用は全面禁止。

## Step 0: クラウド環境セットアップ（最初必ず実行）
1. Python 依存関係確認・導入:
   `python3 -c "import aiohttp, MySQLdb, sqlalchemy, bs4, google.cloud.storage" 2>/dev/null || (sudo apt-get update -qq && sudo apt-get install -y -qq default-libmysqlclient-dev pkg-config && pip install -q -r src/crawler/requirements.txt)`
2. GCP サービスアカウント鍵の配置（Pure-Python 用）:
   `python3 -c "import os, json, base64, pathlib; v=os.environ.get('GCP_SA_KEY_JSON','').strip(); v=(base64.b64decode(v).decode() if v and not v.startswith('{') else v); obj=(json.loads(v, strict=False) if v else None); pathlib.Path('/tmp/gcp_sa.json').write_text(json.dumps(obj)) if obj else None" && test -f /tmp/gcp_sa.json`

## Step 1: クローラー実行
1. `git fetch origin master && git merge --ff-only origin/master` を実行して最新 master を反映する。
2. Pure-Python `check_proxysql_status.py` / `GceRestClient` で `proxysql-instance-prod`（`asia-northeast1-a`）が `RUNNING` であることと、Pure-Python IAP トンネル（`127.0.0.1:6033`）で `SELECT 1` が通ることを確認する。
3. `kenbiya`, `athome`, `homes`, `smtrc`, `keikyu` を除く全登録会社を `--company` で渡し、ログファイルへ直接リダイレクトして（`tee` パイプによる BrokenPipe exit 120 回避）バックグラウンド実行する：
   `GOOGLE_APPLICATION_CREDENTIALS=/tmp/gcp_sa.json PYTHONPATH=src/crawler STORAGE_BACKEND=gcs GCS_BUCKET_NAME=realestate-images-sumifu-prod python3 src/crawler/scripts/ops/run_all_crawlers.py --ensure-local-prod-infra --infra-backend=python --no-stop-proxysql-on-exit --stop-time=21:30`

## Step 2: 安全停止検証 ＆ 結果報告
1. 21:30 JST までに全クローラープロセスが整然と終了し、残存プロセス 0 件であることを確認する。
2. バイパスオプションなしで安全停止チェックを実行する：
   `GOOGLE_APPLICATION_CREDENTIALS=/tmp/gcp_sa.json PYTHONPATH=src/crawler python3 src/crawler/scripts/ensure_resources_stopped.py --instance-name=proxysql-instance-prod --zone=asia-northeast1-a`
   および
   `GOOGLE_APPLICATION_CREDENTIALS=/tmp/gcp_sa.json PYTHONPATH=src/crawler python3 src/crawler/scripts/ops/check_proxysql_status.py --check-safety`
   - 他セッション・アクティブトラフィック・外部DB接続・Cloud Run ジョブが存在する場合は絶対に停止せず `RUNNING` 維持（`skipped_reason`）を報告する。
   - すべて 0 件かつ安全な場合のみ `TERMINATED` であることを確認する。
3. `logs/runs/<YYYYMMDD>/` のログを確認し、成功・失敗サマリーおよび ProxySQL 安全ゲート判定結果を報告する。
