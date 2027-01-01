# 依存管理（Poetry）運用

## 1. 概要 / ユーザーストーリー
* **ユーザーとして**、開発者
* **`poetry update` / lock / export で制約内の上限まで依存を揃え、対応可能な GitHub Actions（Dependabot #350–#352）を一本化**したい
* **なぜなら**、依存の正を `poetry.lock` に保ちつつ、制約外のメジャー更新ノイズを避けて安全に更新するため

## 2. アクセプタンスクライテリア (受入基準)
* [x] `poetry update --lock` により `src/crawler/poetry.lock` が制約内上限へ更新されていること
* [x] `poetry export` により `src/crawler/requirements.txt` が lock と同期されていること
* [x] `github/codeql-action` が v4 に更新されていること（#350）
* [x] `google-github-actions/setup-gcloud` が v3 に更新されていること（#351）
* [x] `actions/github-script` が v9 に更新されていること（#352）
* [x] 対応不要な Dependabot PR（#347/#348/#349/#353/#354/#355/#356/#357）がクローズされていること
* [x] 本変更を含む一本化 PR が作成されていること

## 3. 対象外
* Python Docker 3.14、および `google-generativeai` 制約（`protobuf<6`）により到達できない Google/protobuf/pydantic-core 単独更新

## 4. 関連 Issue
* GitHub Issue #358
* 先行: #339 / PR #344
* GitHub Issue #2175: `poetry update --lock` による Python 依存パッケージ最新化、`curl-cffi` の `pyproject.toml` 統合、`requirements.txt` 同期、`Dockerfile` の旧 `django==5.2.19` ピン留め削除、および npm パッケージ（`@slack/bolt`, `@slack/web-api`）最新化
* GitHub Issue #2182: 本番 Cloud SQL が MySQL 8.4.13 LTS で稼働していることを確認したため、`django` の `<6.0` 上限を解除し Python 3.14 本番環境で Django 6.x を利用するよう更新
* GitHub Issue #2249: `poetry update --lock` による Python 依存パッケージ最新化・`requirements.txt` 同期、および npm パッケージ（`@slack/bolt`, `@slack/web-api`）最新化
* GitHub Issue #2313: Dependabot PR #1670（GitHub Actions `actions/checkout@v7`, `actions/setup-python@v7` / `v7.1.0`）および PR #558（Terraform `hashicorp/google`・`google-beta` `8.12.0`）の採用（Docker Python 3.15 PR #1219 は `minify-html` ビルド非対応のため保留）
* GitHub Issue #2332: `poetry update --lock` による Python 依存パッケージ最新化（`google-genai`, `boto3`/`botocore`, `newrelic`, `playwright`, `slack-sdk` 等）・`requirements.txt` 同期、および npm パッケージ（`@slack/web-api`）最新化
* GitHub Issue #2405: `poetry update --lock` による Python 依存パッケージ最新化（`boto3`/`botocore`, `chardet`, `httpcore2`, `httpx2`, `plotly`, `pygments`, `s3transfer`, `xgboost` 等）・`requirements.txt` 同期、および `npm update --package-lock-only`（`jwa` 等）最新化
* GitHub Issue #2523: `poetry update --lock` による Python 依存パッケージ最新化（`autopep8 2.4.0`, `python-dotenv 1.2.5`）・`requirements.txt` 同期、および `package.json` / `package-lock.json`（`qs 6.17.2`）同期
* GitHub Issue #2544: `poetry update --lock` による Python 依存パッケージ最新化（`coverage 7.18.1`）・`requirements.txt` 同期、および `npm update --package-lock-only` 同期（`tenacity` は `google-genai <9.2.0` 制約により 9.1.4 を維持）
* GitHub Issue #2604: `poetry update --lock` による Python 依存パッケージ最新化（`annotated-types 0.9.0`, `boto3 1.45.9`, `botocore 1.45.9`, `httpcore2 2.18.4`, `httpx2 2.18.4`, `numpy 2.6.0` [Python >=3.14]）・`requirements.txt` 同期、および `npm update --package-lock-only`（`get-intrinsic 1.3.2` 等）同期
* GitHub Issue #2638: `poetry update --lock` による Python 依存パッケージ最新化（`anyio 4.17.0`, `boto3 1.45.10`, `botocore 1.45.10`, `curl-cffi 0.18.0`）・`requirements.txt` 同期（npm 依存関係はすべて最新を確認）
* GitHub Issue #2705: `poetry update --lock` による Python 依存パッケージ最新化（`boto3 1.45.11`, `botocore 1.45.11`）・`requirements.txt` 同期（npm 依存関係はすべて最新を確認）
* GitHub Issue #2776: `poetry update --lock` による Python 依存パッケージ最新化（`attrs 26.2.0`）・`requirements.txt` 同期（npm 依存関係はすべて最新を確認）
* GitHub Issue #2843: `poetry update --lock` による Python 依存パッケージ最新化（`pycparser 3.13`）・`requirements.txt` 同期（npm 依存関係はすべて最新を確認）
