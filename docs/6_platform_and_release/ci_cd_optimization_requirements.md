# CI/CD パイプライン最適化要件定義書 (Issue #456)

## 1. 概要
本要件は、GitHub Actions における `master` push 時の重複ジョブを廃止し、PR（Pull Request）提出時のチェック網へ一本化することで、CIリソース浪費の根絶およびプロダクションへの Release PR（`master -> production`）のチェック通過・マージ時間を大幅短縮（10分超 ➔ 10秒以内）することを目的とする。

## 2. 背景と課題
1. **二重実行の無駄**:
   - feature/fix ブランチから `master` への PR 提出時に、全テスト（Parser Tests: 5並列）、SAST/SCA/IaCスキャン（CodeQL, Trivy, Semgrep, Checkov, Snyk）、および SonarCloud の全検査が実行され、100% 成功している。
   - PR マージ直後に `push: branches: [master]` により全く同一のコードに対して同一の全CIが再起動しており、リソース消費が倍増していた。
2. **Production Release PR の待機遅延**:
   - `auto-release-pr.yml` によりマージ直後に作成される Release PR が、`push: master` で走り始めた重いテストや SonarCloud（Pending 滞留）の完了を待たされ、マージまでに 10〜15 分以上拘束されていた。
3. **Review Conversation Gate の形骸化**:
   - `review-gate.yml` が `production` 宛て PR を検知して Bypass ログを書き込むためだけに不要起動していた。

## 3. 機能要件 (FR)
- **FR-001 (PR提出時チェックへの一本化)**:
  - `test.yml`, `security-scan.yml`, `codeql.yml`, `sonar.yml`, `snyk.yml`, `swagger-generate.yml` において、`push: branches: [master, main]` トリガーを削除し、PR（`pull_request`）提出時のチェックに一本化する。
- **FR-002 (Review Gate の production 除外)**:
  - `review-gate.yml` の監視対象ブランチから `production` を除外する。
- **FR-003 (Production ブランチ保護ルールの最速化)**:
  - `production` ブランチの Required Status Checks を `Verify Source Branch is master` (`production-gate.yml`) に設定し、`master` からの正当な PR であれば数秒〜10秒でパスさせる。
- **FR-004 (Live Crawl Guarantee Tests の分割・並列化, Issue #525)**:
  - CI パイプライン (`test.yml`) の単一ジョブ `Live Crawl Guarantee Tests` を、以下 4 つの独立したマトリクスジョブへ分割し並列実行する。
    1. 静的HTMLサイト群 シャード 1/2
    2. 静的HTMLサイト群 シャード 2/2
    3. Playwright サイト群（mizuho, sekisui）
    4. Playwright サイト群（athome）
  - 分割は実行器 `run_live_crawl_guarantee.py` の環境変数で指定する。
    - `CRAWL_LIVE_BUCKETS`: 実行するバケットラベルのカンマ区切り（`static`, `pw-mizuho`, `pw-sekisui`, `pw-athome`）。未指定時は全バケット。未知ラベルはエラー。
    - `CRAWL_LIVE_STATIC_SHARD`: 静的バケットのシャード指定 `k/n`（1 ≤ k ≤ n）。静的ジョブを `CRAWL_JOBS` 順のラウンドロビンで分配する。未指定時は分割なし。不正値はエラー。
  - 4 ジョブの対象ジョブの和集合は `CRAWL_JOBS` 全件と一致し、重複・漏れがないこと（新規ジョブ追加時も YAML 修正なしで自動的にいずれかのシャードへ含まれること）。
  - 集約ジョブ `test` は分割後の全マトリクスジョブの成功を検証する。

## 4. 非機能要件 (NFR)
- **NFR-001 (品質保証網の 100% 維持)**:
  - `master` に取り込まれるすべてのコードは、PR 提出時のゲート（テスト、セキュリティスキャン、レビュー解決）によって完全に保護され、品質基準が低下しないこと。
- **NFR-002 (Release PR 完了速度)**:
  - `master` マージ後の Release PR の CI 通過時間が 15 秒以内であること。
- **NFR-003 (Live Crawl テスト実行時間と耐障害性)**:
  - Live Crawl Guarantee Tests の各マトリクスジョブの壁時計上限を 300 秒（従来 750 秒）とし、特定の会社・サイトのflakyな失敗時に他の正常なテストを巻き込まず、当該ジョブのみ単独で再実行可能とすること。


## Live Crawl Guarantee 自動リトライ (#1757)
- `.github/workflows/test.yml` の `Live Crawl Guarantee` 4ジョブ（`Static 1/2`, `Static 2/2`, `Playwright mizuho+sekisui`, `Playwright athome`）に最大2回の自動リトライを組み込み、一時的な外部サイト不調によるフレーキー失敗を防止する。

## 単一 PR 強制ガード (#1759)
- `.agents/scripts/hook_guard.py` にて、`--base master` の `gh pr create` 実行時に既存のオープン PR が存在する場合はブロックし、既存ブランチへの積み上げを強制する。

## ユニットテスト直接実行・6シャード細分化および master キャッシュウォームアップ (#2885)
- `.github/workflows/cache-warmup.yml` を追加し、`push: branches: [master]`（`Dockerfile`, `src/crawler/pyproject.toml`, `src/crawler/poetry.lock`, 自身）および `workflow_dispatch` でデフォルトブランチ (`refs/heads/master`) 上に `scope=app` の Docker Buildx GHA キャッシュを保存する。
- `.github/workflows/test.yml` の `cache-to` 書き込みは `matrix.write_cache && github.event_name == 'push'` 時のみに制限し、PR ごとの重複キャッシュによる 10GB 上限圧迫を抑止する。
- `Unit Tests (1/6〜6/6)` を `direct_runner: true` でランナー上直接実行（`actions/setup-python@v7`, Python 3.14, `cache: 'pip'`, `filelock`, `/bin/sh -> /bin/bash`, `STORAGE_BACKEND=minio`）し、Docker ビルド待ち時間を削減して 6 シャード並列で均一実行する。

