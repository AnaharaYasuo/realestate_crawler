---
name: daily-dependency-update
description: realestate_crawler（Python: Poetry/requirements.txt, Node.js: npm）および realestate_viewer（Node.js: npm）の利用ライブラリを日次で最新化チェックし、更新がある場合は Issue 起票・Worktree・テスト・master ➔ production マージまで自律完遂するスキル。
---

# 日次依存ライブラリ最新化スキル (`daily-dependency-update`)

以下の 2 リポジトリについて、利用ライブラリの最新化チェックおよび更新を実行する。
- `AnaharaYasuo/realestate_crawler`（Python: Poetry / `requirements.txt`、Node.js: npm）
- `AnaharaYasuo/realestate_viewer`（Node.js: npm / `package.json`）

各リポジトリで独立して以下を実施し、最後に両リポジトリの結果をまとめてユーザーに報告すること。

## 1. `AnaharaYasuo/realestate_crawler`
1. `git checkout master && git pull origin master` で最新化する。
2. 更新対象のパッケージがあるか確認する（`src/crawler` で `poetry update --dry-run`、ルートで `npm outdated`）。
3. 更新すべきパッケージが 0 件の場合は、Issue・PR を作成せず「最新」として記録する。
4. 更新がある場合は、プロジェクト憲法（`.agents/AGENTS.md` および `.agents/policies/branch_and_release_policy.md`）に従って以下を完遂する：
   - GitHub Issue を未完了受入基準（`- [ ]`）付きで起票し、`.worktrees/chore-<issue_num>-update-dependencies` を作成する。
   - `src/crawler` で `poetry update --lock && poetry export -f requirements.txt --without-hashes -o requirements.txt` を実行する。
   - ルートで `npm update --package-lock-only` を実行し、必要に応じて `package.json` のバージョン下限を更新する。
   - 関連仕様書（`docs/1_architecture/poetry_dependency_management_requirements.md`）に更新記録を追記する。
   - `test_architecture_harness.py` および関連ユニットテスト（`test_issue_1948_python_314_runtime.py`, `test_requirements_pins.py` 等）を実行し、必要に応じてピン期待値を更新して全件合格を確認する。
   - Issue の受入基準を `- [x]` に更新し、`[#<Issue番号>]` タイトル・`Closes #<Issue番号>` 本文で `master` 向け PR を作成する。
   - CI 全件合格後に `master` へマージし、続けて `production` 向けリリース PR を作成・CI 通過確認・マージまで完遂する。

## 2. `AnaharaYasuo/realestate_viewer`
1. `git checkout master && git pull origin master` で最新化する。
2. 更新対象のパッケージがあるか確認する（ルートで `npm outdated`）。
3. 更新すべきパッケージが 0 件の場合は、Issue・PR を作成せず「最新」として記録する。
4. 更新がある場合は、プロジェクト憲法（`.agents/AGENTS.md` および `.agents/policies/branch_and_release_policy.md`）に従って以下を完遂する：
   - GitHub Issue を未完了受入基準（`- [ ]`）付きで起票し、`.worktrees/chore-<issue_num>-update-dependencies` を作成する。
   - `package.json` の依存バージョンを更新し、`npm install` で解決を確認する（ロックファイルが管理されている場合は同期する）。
   - `npm run lint`（`tsc --noEmit`）、`npm run build`（`next build`）、および `python3 -m unittest discover -s tests/ci -v` を実行して全件合格を確認する。
   - Issue の受入基準を `- [x]` に更新し、`[#<Issue番号>]` タイトル・`Closes #<Issue番号>` 本文で `master` 向け PR を作成する。
   - CI 全件合格後に `master` へマージし、続けて `production` 向けリリース PR を作成・CI 通過確認・マージまで完遂する。

## 3. 完了報告
- 両リポジトリとも更新対象が 0 件の場合は「両リポジトリの利用ライブラリはすべて最新でした」と報告して終了する。
- いずれか（または両方）に更新があった場合は、リポジトリごとに更新された主なパッケージ一覧と Issue / PR リンク（更新なしのリポジトリはその旨）を報告する。
