---
name: daily-snyk-remediation
description: realestate_crawler および realestate_viewer の日次 Snyk セキュリティスキャン（Open Source / Code / Container / IaC）結果を確認し、High/Critical の問題を根本修正・テスト・master ➔ production マージ・Deploy Production・再スキャン確認まで自律完遂するスキル。
---

# 日次 Snyk セキュリティスキャン確認・根本修正スキル (`daily-snyk-remediation`)

以下の 2 リポジトリについて、日次 Snyk セキュリティスキャン（Open Source / Code / Container / IaC）の結果を確認し、High/Critical の問題が検出された場合は根本修正から本番デプロイ・再スキャン確認まで自律完遂する。
- `AnaharaYasuo/realestate_crawler`（Python: Poetry / `requirements.txt`、Node.js: npm）
- `AnaharaYasuo/realestate_viewer`（Node.js: npm / `package.json`）

## 絶対遵守ルール
1. サブエージェントは使用せず、メインエージェント自身が直接実行すること。
2. プロジェクト憲法（`.agents/AGENTS.md`）の常時 Worktree・SDD × TDD・根本原因優先・本番マージ完了定義（`master` ➔ `production` ➔ `Deploy Production` 成功）を厳守すること。
3. **`.snyk` による ignore 除外で未修正脆弱性を見かけ上グリーンにすることは絶対禁止。** 上流修正版が未リリース（`fixedIn: []`）のパッケージ脆弱性については、勝手に ignore せず「未修正のまま残存（上流修正待ち）」として正直に報告すること。また、既存ライブラリを別ライブラリへ置き換える提案をする場合は、勝手に置き換えず両者の機能比較・劣後点・対策案を整理してユーザー判断を仰ぐこと。

## 実行手順
1. `git checkout master && git pull origin master` で最新化する。
2. 本日の日次 Snyk ワークフロー実行を確認する：
   `gh run list --workflow=snyk.yml --limit 5 --json databaseId,event,status,conclusion,createdAt`
   - 直近の `schedule`（または `workflow_dispatch`）実行が `in_progress` / `queued` の場合は完了まで待機する。
   - 当日分の `schedule` 実行が見当たらない場合は `gh workflow run snyk.yml` を実行し、完了を確認する。
3. 対象 run の Artifact `snyk-daily-reports` を取得する：
   `rm -rf /tmp/snyk-daily-reports && gh run download <RUN_ID> -n snyk-daily-reports -D /tmp/snyk-daily-reports`
   `/tmp/snyk-daily-reports/summary.json` を読み取り、各スキャン（`oss`, `code`, `container`, `iac`）の `findings`・`exit_code`・`status` を確認する。
4. `total_findings == 0` かつ `scan_errors == 0` の場合：
   - Issue・PR は作成せず、「本日の Snyk 日次スキャン（Open Source / Code / Container / IaC）は High/Critical 検出 0 件でした」と簡潔に報告して終了する。
5. `total_findings > 0` または `scan_errors > 0` の場合：
   - `/tmp/snyk-daily-reports/snyk-*.json` および `snyk-*.sarif`（必要に応じて `gh run view <RUN_ID> --log-failed`）から検出されたすべての問題のパッケージ・ファイル・行・CVE/ルールID・`fixedIn`・根本原因を特定する。
   - **修正可能な項目が 0 件（すべて `fixedIn: []` かつ不要パッケージ削除でも解消不能）** の場合：
     - `.snyk` への ignore 追加や安易なライブラリ置換は行わず、未修正 CVE の一覧・最新バージョン状況・影響有無を報告して終了する。
   - **修正可能な項目が 1 件以上ある場合**：
     - 既存オープン Issue との重複を確認の上、未完了受入基準（`- [ ]`）付きの GitHub Issue を起票し、`.worktrees/fix-<issue_num>-snyk-daily`（ブランチ `fix/<issue_num>-snyk-daily`）を作成する。
     - 検出種別に応じて根本修正・関連仕様書更新・回帰テスト追加を実施する：
       - **Open Source**: 修正版が存在する場合は `src/crawler` で安全なバージョンへ更新（`poetry update` / `pyproject.toml` 調整）し、`poetry export -f requirements.txt --without-hashes -o requirements.txt` で同期。
       - **Code (SAST)**: 該当コードの脆弱性を根本修正し、回帰単体テストを追加。
       - **Container**: ベース OS 更新や不要パッケージ削除など `Dockerfile` の根本修正。
       - **IaC**: `terraform/` の設定不備を根本修正。
       - **Scan Error**: `.github/workflows/snyk.yml` 側の設定・実行エラー原因を特定して修正。
     - 関連ユニットテスト、`test_architecture_harness.py`、`ruff check` を実行して全件合格を確認する。
     - Issue の受入基準を `- [x]` に更新し、`[#<Issue番号>]` タイトル・`Closes #<Issue番号>` 本文で `master` 宛て PR を作成する。
     - `gh pr checks <PR>` で全 CI 合格を確認後、`gh pr merge <PR> --squash --delete-branch` で `master` へマージし、Worktree を削除して `git pull origin master` を実行する。
     - 自動作成された `master` ➔ `production` リリース PR の Production Gate CI 合格を確認して `production` へマージし、`Deploy Production` の成功を確認する。
     - 本番反映後、`gh workflow run snyk.yml` で再スキャンを実行して修正対象が解消されたことを確認し、検出内容・修正内容・（未修正残存があればその内訳）・Issue / PR リンクを報告する。
