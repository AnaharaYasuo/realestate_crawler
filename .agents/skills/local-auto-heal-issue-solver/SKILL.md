---
name: local-auto-heal-issue-solver
description: ローカル端末で毎日 08:30 JST に OPEN な auto-heal Issue および Google Cloud Logging の未解決エラーログを全件取得し、単一バッチ Worktree で一括調査・SDD修正・回帰検証・PR→master→production マージ・Deploy Production 成功確認まで自律完遂するスキル。
---

# 日次 Auto-Heal Issue ＆ Cloud Logging 一括修復スキル (`local-auto-heal-issue-solver`)

`realestate_crawler` において、GitHub Issue ドリブン自動パーサー修復および Google Cloud エラーログ検知・修復をローカル端末上で一括バッチ実行する。
パーサー自己修復の詳細規約・証拠起点調査原則は既存の `.agents/skills/auto-healing/SKILL.md` を併せて遵守すること。

- **実行時刻目安**: 毎日 `08:30 JST`（GitHub Actions `sync-auto-heal-issues.yml` の `08:20 JST` パス完了後）

---

## 絶対遵守ルール
1. **サブエージェント禁止**: `invoke_subagent` / `define_subagent` はいかなる場合も絶対に使用せず、メインエージェント自身が直接実行すること。
2. **完了定義（Production Done）**: 最終ゴールは『`production` ブランチへのマージ完了および GitHub Actions `Deploy Production`（本番デプロイ）の成功確認』。PR 作成のみや `master` マージ時点で終了してはならない。
3. **全件バッチ一括消化**: 未着手のすべてのアクション可能な `auto-heal` Issue および Google Cloud Logging で検知した未解決エラーを**1 つのバッチブランチ（Worktree）**にまとめて一括調査・修正・検証し、単一 PR で `production` マージ・デプロイまで完遂する。1 件ずつ小分けにして終了しない。
4. **自動エスカレーション・人手引き継ぎの絶対禁止**: いかなる場合も `--escalate` や `auto-heal:needs-human` ラベル付与を行わない。また、着手前に機械的に `--record-attempt` を実行しない。404・タイムアウト・サイト側元データ未記載等であっても、別サンプル URL 取得・GCS 保存 HTML 解析・Cloud Logging 一次証跡解析・コード/パーサー/バリデーション/クローラー/パイプライン側の根本修正を自律完遂すること。
5. **Windows PowerShell での `gcloud.cmd` 使用**: `gcloud.ps1` の実行ポリシー制限を避けるため、Windows PowerShell 上では必ず `gcloud.cmd` を使用する（クォート展開を避けるため Python の `subprocess.run(["gcloud.cmd", ...])` 経由可）。

---

## Step 1: 対象 Issue ＆ Google Cloud Logging エラーの全件抽出
以下 2 つを必ず確認する：
1. 未着手 `auto-heal` Issue 一覧取得:
   `python src/crawler/scripts/ops/sync_auto_heal_issues.py --list-actionable`
2. 直近 24 時間の Google Cloud エラーログ全件取得（`--limit=5000` 等で上限切れ防止）:
   - 条件: `(resource.type="cloud_run_job" OR resource.type="cloud_run_revision") AND severity>=ERROR`
   - 別プロジェクト（`gmail-checker-prod` 等）は除外し、パターン別に重複集約して漏れなく確認する。
   - 修正・デプロイ済みの過去ログや一時的な外部ネットワーク瞬断を除き、未解決のコード・設定・パイプライン起因エラーをすべて抽出する。

**0 件即終了ルール**: `auto-heal` Issue が 0 件 **かつ** 未解決 Google Cloud Logging エラーが 0 件の場合、追加読み込みや調査を行わず、1 行で「対応対象の auto-heal Issue および Google Cloud エラーログは 0 件のため終了します」と出力して即終了する。

---

## Step 2: 一次証跡収集・Issue 化・単一 Worktree 作成
対象が 1 件以上ある場合、`.agents/AGENTS.md` および `.agents/skills/auto-healing/SKILL.md` を参照し、以下を実行する：
1. 各 Issue のエラー詳細・対象 URL・GCS 保存生エラー HTML（`gcloud.cmd storage ls gs://realestate-images-sumifu-prod/runs/` / `gcloud.cmd storage cp` で `Temp/` に取得）および Cloud Logging スタックトレース・一次証跡を確認する。
2. Cloud Logging で新規検知した未 Issue 化のコード・設定起因エラーがある場合は、`gh issue create` で Issue を起票してバッチ対象に含める。
3. `git fetch origin master` の上、単一の独立 Worktree を作成する：
   - Worktree: `.worktrees/fix-auto-heal-batch-<timestamp>`
   - ブランチ: `fix/<FirstIssueNum>-auto-heal-batch-<count>-issues`

---

## Step 3: 一括根本修正・ローカルゲート検証
1. `codegraph_explore` で対象パーサー・セレクタ・パイプライン・API 等の該当箇所を特定する。
2. SDD 正本仕様書（`docs/2_crawlers/sites/`、`docs/7_operations_and_improvement/` 等）を先行更新する。
3. 回帰単体テスト（`src/crawler/tests/unit/`）の追加・更新、および最小差分での根本修正を一括で行う。
4. 対象サイトの実 URL / ライブ検証を含め、以下のローカルゲートすべてに合格する：
   - `pytest`（追加テスト＋関連テスト＋`src/crawler/tests/unit/test_architecture_harness.py`）
   - `ruff check`
   - `check_local_sonar.py --diff`
   - テスト失敗時のみ調査ログとして `--record-attempt <N> --reason "<失敗理由>"` を記録可（`--escalate` は禁止）。

---

## Step 4: PR 作成 ➔ `master` ➔ `production` マージ ➔ 本番デプロイ成功確認
1. 全対象 `auto-heal` Issue に対して受入基準を `[x]` に更新する：
   `python src/crawler/scripts/ops/sync_auto_heal_issues.py --mark-criteria-done <N>`
2. コミット・プッシュして `master` 宛て単一 PR を作成する：
   - タイトル: `[#<FirstIssueNum>] fix(auto-heal): resolve batch parser anomalies (#<N1>, #<N2>, ...)`
   - 本文: すべての `Closes #<N>` を記載
3. `schedule` タイマーと `gh pr checks <PR>` で全 CI 合格まで能動監視する（`--watch` 禁止）。合格後に `gh pr merge <PR> --squash --delete-branch` で `master` へマージし、Worktree を削除して `git pull origin master` を実行する。
4. 自動起票された `master` -> `production` リリース PR を確認する（CI 未発火時は `gh pr close <REL_PR>` ➔ `gh pr reopen <REL_PR>` で Production PR Gate を起動）。ゲート合格後に `gh pr merge <REL_PR> --merge` で `production` へマージする。
5. `Deploy Production` ワークフロー（`gh run list --workflow deploy-production.yml` / `gh run view <RUN_ID>`）が `conclusion: success` で完了し、Cloud Run 本番反映および異常物件再クロールジョブ起動まで完了したことを確認する。
6. 最終報告として **問題事象・修正内容・動作確認および本番デプロイ結果** の 3 項目を簡潔に出力して終了する。
