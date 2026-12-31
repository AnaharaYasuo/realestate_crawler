# 運用マニュアル (Operation Manual)

システム運用におけるトラブルシューティングおよびドキュメント管理のガイドラインです。

## 目次

1. [トラブルシューティング](#1-トラブルシューティング)
2. [ドキュメント管理](#2-ドキュメント管理)
3. [テスト実行手順](#3-テスト実行手順)
4. [外部基礎データ定期更新スケジュール ＆ 運用手順](#4-外部基礎データ定期更新スケジュール--運用手順)

---

## 1. トラブルシューティング

運用中に発生した問題の解決方法については、以下のドキュメントを参照してください。

- **[トラブルシューティングガイド](troubleshooting.md)**
  - 環境構築時のエラー（コンテナ起動失敗など）
  - クローラー実行時のエラー（保存失敗、タイムアウトなど）
  - データベース接続エラー
  - よくある質問 (FAQ)

## 2. ドキュメント管理

ドキュメントの追加・修正・削除に関するルールについては、以下のドキュメントを参照してください。

- **[ドキュメント管理ガイドライン](../1_architecture/documentation_guidelines.md)**
  - README.mdの更新ルール
  - ドキュメントの分類基準
  - サイト構造ドキュメントの扱い

## 3. テスト実行手順

- **全テスト実行（単体＋ライブ統合テスト）**:
  ```bash
  pytest src/crawler/tests/
  ```
- **ライブ統合テストのみ実行**:
  ```bash
  pytest src/crawler/tests/integration/test_live_reachability.py -v
  ```
- **オフライン単体テストのみ実行（ライブ統合テスト除外）**:
  ```bash
  pytest src/crawler/tests/ -m "not live"
  ```

## 4. 外部基礎データ定期更新スケジュール ＆ 運用手順

本システムが価格推定・DCF評価・投資判定で用いる全14種の外部公的データ・市場統計・空間キャッシュの詳細仕様は **[機械学習モデル仕様書 第4章](../4_valuation_and_ml/ml_model_specifications.md)** を正本（SSOT）とします。

### 4.1 本番自動定期実行スケジュール
Cloud Scheduler `realestate-ml-pipeline-daily-prod`（毎日 **05:10 JST**）が Cloud Run Job `realestate-ml-pipeline-prod`（[`run_ml_pipeline.py`](../../src/crawler/scripts/ops/run_ml_pipeline.py)）を起動し、データ種別ごとの更新周期（鮮度TTL）に応じて自動同期します：

- **毎日（05:10 JST）**:
  - マクロ経済指標（`MacroEconomicIndex`: 財務省10年国債金利CSV・当月マクロ指標の自動補完更新）
  - 賃料・期待利回りベンチマークの自社DB最新物件再集計（`RentMarketPotential` / `CapRateBenchmarkPotential`）
  - マンション建物マスタ更新（`BuildingMaster`）
  - 国土地理院（GSI）未解決町丁目の差分ジオコーディング、新規座標の 5m/10m 標高DEM微地形取得、掲載終了物件の成約スプレッド再集計、および **GCS `ml_reference_data/*.json` への自動アップロード**
- **毎週日曜（05:10 JST 週次バッチ）**:
  - 外部ポータル賃料メッシュのライブ収集（`--live-crawl-rent`）
  - **MLモデル4種別（`mansion`, `kodate`, `apartment`, `tochi`）および階層型OOFエンコーダ（`location_encoders.joblib`）の自動再学習と GCS `ml_models/` 更新**
- **月次・公表期連動（`--respect-ttl` による鮮度判定）**:
  - 国交省 L01地価公示・L02都道府県地価調査（公表月3・4・9・10月は14日TTL、通常月30日TTL）
  - 総務省 e-Stat 自治体統計、国土数値情報 S12 駅乗降客数・A29 用途地域・ハザードマップ・立地適正化計画・3年CAGR推移（30日TTL）
  - 社人研 2035年将来推計人口（90日TTL）

### 4.2 手動での全件強制リフレッシュ・バルク再評価コマンド
公表直後やローカル本番実行時に TTL を無視して全外部データを即時強制同期・再評価する場合は以下を実行します（有料AI課金ゼロ）：

```bash
# 1. 全外部基礎データ（全14種）の強制一括同期（GCSキャッシュ更新含む）
python src/crawler/scripts/sync_all_potentials.py --workers 8 --force

# 2. 全4種別MLモデル・階層OOFエンコーダの再学習
python src/crawler/package/ml/train.py

# 3. 全物件16並列・DB更新バッチサイズ100での一括価格再推定
python src/crawler/scripts/ops/run_bulk_ml_evaluation.py --force --no-skip-portals --workers 16 --batch-size 100
```

### 4.3 16並列バルク評価のロック競合防止 ＆ ハイブリッド画像解析レート制御（Issue #1380）
- **InnoDB 行ロックデッドロック・タイムアウト（1205）の構造的防止**:
  - [`persistence.py:bulk_update_evaluation_records`](../../src/crawler/package/ml/evaluation/persistence.py) は `PropertyEvaluation.objects.bulk_update` 実行前に必ず主キー（`pk`）昇順ソートを行い、ジッター付き指数バックオフ（最大5回試行）で一時的なロック競合を自動吸収します。
  - `PropertyEvaluation.analyzed_at` インデックスおよび重複照合候補プールのスレッド安全TTLキャッシュにより、16並列実行時のDB読み取り負荷を最小化します。
- **OpenCV × `gemini-2.5-flash` 低速レート制御**:
  - 画像・区画図解析は OpenCV によるローカル幾何・色相計測を先行実行し、`gemini-2.5-flash` 呼び出し時は `GEMINI_MIN_INTERVAL_SEC`（既定 `2.0` 秒間隔）および自動リトライ（`GEMINI_MAX_RETRIES`、既定 `4` 回）により無料・低速枠のレート制限超過を防止します。

---

## 5. GitHub Issue ドリブン自動修復パイプライン運用手順（Issue #1412）

日次パイプラインにおけるパーサー不整合の検知からコード修正・再クロールまでの自動連鎖は以下のスケジュールで稼働します：

| 時刻 (JST) | 実行基盤 | 処理内容 | トークン消費 |
| :--- | :--- | :--- | :--- |
| **01:00** | Cloud Run (`realestate-crawler-pipeline-prod`) | 並列クローリング実行。終了直後に材料探索・重複抑止付きIssue起票・自動修正（Auto-Heal Solver）起動 | **ゼロ** |
| **05:10** | Cloud Run (`realestate-ml-pipeline-prod`) | データ整合性検証・ML再学習・バルク評価・お宝物件Slack通知。通知直後に材料探索・重複抑止付きIssue起票・自動修正（Auto-Heal Solver）起動 | Gemini Flash 要約のみ |
| **06:15** | GitHub Actions (`sync-auto-heal-issues.yml`) | [`sync_auto_heal_issues.py`](../../src/crawler/scripts/ops/sync_auto_heal_issues.py) による定期整合性同期・重複排除・解決時自動クローズ | **ゼロ** |
| **07:00** | Antigravity Scheduled Automation | `--list-actionable` で未解決 `auto-heal` Issue を全件取得し、**未着手の全Issueを一括バッチ修復**。単一のWorktreeで一括修正・テスト・`master` マージ ➔ **`production` マージ＆本番デプロイ成功までを完了要件として完遂** | **Antigravity 定額枠**（対象0件時は即終了） |
| **PRマージ後** | GitHub Actions (`auto-release-pr` ➔ `deploy-production`) | `production` 自動昇格・Cloud Run 更新・`realestate-recrawl-anomalies-pipeline-prod` 即時起動による異常データ再取得 | **ゼロ** |

### 5.1 スケジュール自動修復の実行原則（重複起票防止・全件バッチ一括処理 ＆ Production Done）
1. **起票時の重複防止徹底（OPEN/着手中チェック）**:
   - Issue起票時（`sync_auto_heal_issues.py`）は、同一の会社・物件種別（`key`）および同一のエラー内容について、既に「OPEN」状態または「着手中」（関連PRが存在する・直近起票済み）のIssueが存在しないかを事前に厳格確認し、多重起票を完全に防止します。
2. **未着手全件バッチ一括処理原則**:
   - スケジュール自動修復および即時自動修復は、未解決の `auto-heal` Issue を 1 件ずつ個別に PR/デプロイ待機せず、未着手の全アクション可能 Issue を 1 つのバッチブランチ（Worktree）にまとめて一括調査・修正・検証し、1 つの PR で一括して解消します。
3. **Production Done 完了要件**:
   - 各 Issue の完了要件は「`production` ブランチへのリリース PR マージ完了および本番デプロイ（`Deploy Production`）の成功確認」です。PR作成や `master` マージ時点で処理を停止してはならず、本番反映を見届けてから完了とします。

### 手動運用コマンド
```bash
# アクション可能な auto-heal Issue 一覧の JSON 確認
python src/crawler/scripts/ops/sync_auto_heal_issues.py --list-actionable

# GCS 最新指示書からの Issue 同期ドライラン
python src/crawler/scripts/ops/sync_auto_heal_issues.py --pull-from-gcs --dry-run
```

---

## 6. 14日TTL経過物件の全件直接URLクロール＆掲載終了フラグ更新運用手順（Issue #1415, #1424, #1427, #1430, #1435, #2513）

一覧ページから消えた成約・取下げ物件の掲載終了フラグ（`PropertyEvaluation.is_published=False` / `delisted_at`）更新および 14日TTL経過物件の詳細スペック最新化は、**14日を超過している掲載中物件を毎日全社・全件対象**として実行し、深夜 **01:00 JST** の Cloud Run 定期クローリング開始前に自動停止＆ProxySQL安全停止を行います（従来の 1/14 平準化制限 `--company-ratio-quota 14` および日次上限 `--daily-quota 8500` は Issue #2513 にて標準運用から撤廃）。

| 時刻 (JST) | 実行基盤 | 処理内容 |
| :--- | :--- | :--- |
| **毎日 08:30（ローカル） / 15:00（クラウド定期）** | ローカル端末 (`EXECUTION_ENV=host`) / クラウド定期実行 | [`run_ttl_expired_recrawl.py`](../../src/crawler/scripts/ops/run_ttl_expired_recrawl.py) を全件対象・最適並列条件（`--ttl-days 14 --concurrency 40 --domain-concurrency 3 --weak-domain-concurrency 2 --playwright-concurrency 2 --db-concurrency 8 --db-batch-size 100 --stop-at-jst 00:50 --stop-proxysql-on-exit`、クラウド定期実行は `--stop-at-jst 18:30`）で直接起動。大手ポータル・主要仲介（`homes`, `mitsui`, `sumifu`, `tokyu`, `nomura`）はドメイン並列 `3`、応答が弱い中堅・電鉄・ハウスメーカー・信託系サイト（`sotetsu`, `odakyu`, `sumai1`, `sumirin`, `misawa` 等）および Playwright 系サイトはドメイン並列 `2`、`ietan` はドメイン並列 `1` に自動制限してタイムアウトを抑止（一時障害サイトがある場合は `--exclude-company` で一時除外可能）。14日TTL超過物件を制限なく全件対象とし、100件バッチ単位で掲載終了フラグ（`is_published=False`）および物件詳細を反映し、指定停止時刻到達時には残バッチをフラッシュして終了。終了時は 3大安全ゲート（Cloud Run不在・トラフィック1MB未満・外部DB接続不在）を完全検証し、他セッションや他ジョブが稼働中の場合はフェイルクローズ原則に従い ProxySQL 停止を安全にスキップする（Issue #2531）。 |

### 手動確認・実行コマンド（ローカル本番実行）
```bash
# 対象件数のドライラン確認（14日超過全件・インフラ自動接続付き）
python src/crawler/scripts/ops/run_ttl_expired_recrawl.py --ensure-local-prod-infra --ttl-days 14 --dry-run

# 件数上限を指定した動作確認実行
python src/crawler/scripts/ops/run_ttl_expired_recrawl.py --ensure-local-prod-infra --limit 20

# 日次本番全件実行（14日TTL超過全件対象 ＋ サイト別並列制御 3/2・深夜 00:50 JST 自動停止＆ProxySQL安全停止付き）
python src/crawler/scripts/ops/run_ttl_expired_recrawl.py --ensure-local-prod-infra --ttl-days 14 --concurrency 40 --domain-concurrency 3 --weak-domain-concurrency 2 --playwright-concurrency 2 --db-concurrency 8 --db-batch-size 100 --stop-at-jst 00:50 --stop-proxysql-on-exit

# （任意・手動緊急制限時のみ）クォータオプションを明示指定してドライラン確認
python src/crawler/scripts/ops/run_ttl_expired_recrawl.py --ensure-local-prod-infra --company-ratio-quota 14 --daily-quota 8500 --dry-run
```

---

**最終更新**: 2026年12月27日  
**バージョン**: 1.11 (Issue #2531: 共有 ProxySQL の他セッション・他ジョブ稼働時停止の絶対禁止およびフェイルクローズ安全ゲートの強制化)


## クローラー実行優先順位 (Issue #1616, #2744)
- Slowest/Largest-Site-First 原則に基づき、掲載件数が多く Playwright を使用する等クロールに時間がかかるサイトから優先して実行する。
- **[#2744] 会社別総量降順ソート (`COMPANY_ESTIMATED_VOLUME`)**: `crawler_scheduler._job_sort_key` に本番 DB 総物件数ベースの会社別ボリュームスコアを導入し、主要仲介ティア内では全国総量が最大の `century21` を最先頭（`century21 > mitsui > sumifu > tokyu > nomura > fukuya > mizuho > daikyo > mec > sumai1 > smtrc > misawa`）、一般サイトティア内でも総量降順（`kenbiya > totate > sumirin > ... > seibu`）で投入する。
- **[#1621] TTL 再クロール サーキットブレーカー分離**: 個別アイテムのフラッシュ失敗（`item_error`）は `stats["error"]` に計上しつつ、グローバルの `consecutive_hard_errors` には加算せず、インフラ障害のみをサーキットブレーカー対象とする。
- **[#1618] HomesInvestmentApartmentParser `annualRent` 必須チェック緩和**: 賃料・利回り未記載の投資用物件で `SkipPropertyException` を送出せず、`annualRent` 未設定のまま TTL 更新を継続する。

- **[#1636] PR 連動自動マイグレーション生成**: `.github/workflows/auto-makemigrations.yml` により、`src/crawler/package/models/**` を変更する PR で `makemigrations --noinput` を自動実行し、生成されたマイグレーションを PR ブランチへ自動コミット・プッシュする。

## ローカル本番実行時のストレージバックエンド自動選択 (Issue #1644)
- `STORAGE_BACKEND` が未設定かつ `DB_PORT=6033`（IAP トンネル経由の本番 DB 接続）の場合、`ObjectStorageManager` は自動的に `gcs` バックエンドを選択する。

## 健美家マンション所在階バリデーション修正 (Issue #1649)
- `data_validator.py` の `_check_mansion_specs` で `item.floor` / `item.floorStr` も参照するよう修正し、`KenbiyaMansion` での誤検知（316件の `所在階が未抽出` 警告）を解消する。

## 野村不動産リストリンク抽出のエリアURL除外 (Issue #1661)
- `NomuraParserBase._normalize_property_list_href` で `/area/` を含む一覧ページ URL を除外し、詳細パーサーへの誤投入による `SkipPropertyException` を防止する。

## Cloud Workflows `checkFinalStatus` 修正 (Issue #1664)
- `terraform/workflows/daily_pipeline.yaml` の `checkFinalStatus` で `dict` 型の `crawlerError` に対して `string()` ではなく `json.encode_to_string(crawlerError)` を使用するよう修正。

---
### 追記 (#1666): ログ内スタックトレース検知 ＆ Deploy Production 非同期化
- `auto_heal_parsers.py` に `scan_logs_for_tracebacks` / `notify_traceback_alerts` を追加し、`logs/` 配下の直近ログから `Traceback (most recent call last):` を検出して Slack（`#dev-agent`）へ `[AUTO_HEAL_TRACEBACK]` アラートを送信するとともに、`auto_heal_instruction.json` の修復対象へ自動合流させる。
- `.github/workflows/deploy-production.yml` の異常物件再クロール起動を `gcloud workflows run`（同期）から `gcloud workflows execute`（非同期）へ変更し、本番デプロイの停滞を解消する。

## ローカル本番実行の同一社直列制御と優先順位 (Issue #1674)
- ローカル本番実行でもクラウド本番実行と同様に `active_company_counts` による同一社直列制御を適用し、`athome` を最先頭とする Slowest/Largest-Site-First 順で実行する。

## 日次TTL経過再クロール Unresolved URL / 未マイグレーション解消 (Issue #1686)
- `UrlRouter` で `toho-house.co.jp/sch/detail.php` および `rehouse.co.jp/buy/s_kodate/bkdetail/` を解決できるよう対応。
- 未生成だった Django マイグレーション `0076_...`（`tokyukodate.setsumen` の `null=True` 反映等）を追加（既存の `smtrcinvestment.kaisu` は `SeparateDatabaseAndState` で安全に状態同期）。

## ブランチ作成時の Issue 番号強制 PreToolUse フックガード (Issue #1765)
- `.agents/scripts/hook_guard.py` により、ブランチ作成コマンド（`git checkout -b <branch>`、`git switch -c <branch>`、`git worktree add ... -b <branch>`、`git branch <branch>`、`git branch -m <old> <new>`）で GitHub Issue 番号（数字トークン）を含まないブランチを作成・リネームしようとした時点で即座に `deny` し、Issue 未紐付けブランチの発生を入口で機械的に防止する。

## 割安物件通知・MLパイプライン障害のオートヒール自動同期 (Issue #1868, #1884, #1887)
- `sync_auto_heal_issues.py --list-actionable` はデフォルトで実行前に GCS（`auto_heal/latest_instruction.json`, `monitoring/recommendation_last_success.json`, `monitoring/ml_pipeline_last_status.json`）から最新テレメトリをベストエフォート同期する（`--no-sync` で抑止可能）。
- `enrich_instruction_with_delivery_health` により、割安物件通知の未配信・一部配信失敗（`failed_count > 0`）、MLパイプラインの `failed_steps` 記録済み失敗・無言失敗（`status == "failed"`）・190分超過タイムアウト（`status == "running"`）をすべてオートヒール Issue 対象として自動検知する。
- 日次 ML パイプライン＆割安物件通知ウィンドウ完了前の早朝時間帯（00:00〜06:59 JST、`BARGAIN_DELIVERY_CHECK_HOUR_JST = 7` 未満）においては、前日（`yesterday_jst`）の正常配信（`status == "ok"`）が確認できる場合に限り当日分の未配信アラート起票を抑止し、スケジュール前の誤検知を防止する。
- **Step 4/5 割安通知候補クエリの Error 2013 対策 (`send_recommendations.py`)**: `_fetch_recommendation_candidates()` において `analyzed_at` を直近30日（`RECOMMENDATION_LOOKBACK_DAYS = 30`）に限定して空・疎な種別でのインデックス逆スキャンによる MySQL Error 2013（`Lost connection to server during query`）を根本防止し、`OperationalError` / `InterfaceError` 発生時は接続リセット＋タイムアウト再設定のうえ最大3回リトライする。

## MLパイプライン 2GiB RAM 制約下の OOM 根本解消 (Issue #1871, #1872)
- インスタンスメモリ（`ml_pipeline_memory = "2Gi"`）をスケールアップせず、プロセス内ピーク RAM を根本削減する。
- **Step 2/5 再学習**: `DEFAULT_MAX_TRAINING_ITEMS` を 25,000 件へ適正化し、`RandomForestRegressor` のデフォルトグリッドを `n_estimators=60, max_depth=12, min_samples_leaf=8` へ軽量化、`CatBoostRegressor` に `allow_writing_files=False` を設定するとともに、最終種別（単一種別サブプロセス実行時は初回）の特徴量チャンク消費直後に `eval_map` / `duplicate_urls` キャッシュを即時解放（`clear()` + `gc.collect()`）し、CV 各 Fold 終了時にもモデルと分割データを即時解放する。
- **Step 3/5 バルク評価**: 一次推論（`bulk_predict_first_stage*`）で不要な二次モデル（`second_stage`）をロードしないようにし、`run_bulk_evaluation` で物件種別ごとにモデルを実行・種別切替時にモデルキャッシュを明示解放することで、常駐モデル数を「1種別・1ステージ」に限定する。

## オートヒール陳腐化レコード・過去Slackログのゾンビ再オープン防止と健美家物件名ツールチップ除外 (Issue #1444..#1807)
- `auto_heal_parsers.py` の `fetch_all_slack_channel_messages` において、Slack `conversations.history` API に `oldest`（デフォルト直近72時間 = `time.time() - 3 * 86400`）を明示指定し、数週間〜数ヶ月前の解消済みSlackアラートが繰り返し最新異常として再抽出されるゾンビ再オープンを根本防止する。
- `auto_heal_parsers.py` の `scan_anomalies_and_generate_instructions` において、`PropertyEvaluation.objects.filter(needs_parser_fix=True, is_published=True)` に `analyzed_at__gte=three_days_ago` を付与し、修正・隔離前の古い評価レコードが永遠に `auto_heal_instruction.json` へ再掲され続ける現象を解消する。
- `KenbiyaParserBase._parsePropertyName` において、健美家HTML内のヘルプツールチップ文言（例: `物件に対して情報提供会社が付けた名称を表示。`）が物件名として誤抽出された場合にこれを除外し、`<title>` 要素から正しい物件名をフォールバック抽出する。

## クラウドVM実行時の Turbo mode 有効前提・途中停止禁止原則 (Issue #2256)
- リモート VM 環境では **Turbo mode は既に有効化されている** 前提で運用する（`.agents/AGENTS.md` 原則 1.2、`.agents/policies/environment_control_policy.md` 2.5）。
- VM 起動直後や一時的なネットワーク揺らぎで `apt-get` / `pip` / DNS 解決（`Temporary failure resolving`、`5(REFUSED)` 等）が失敗しても、「Turbo mode が未有効」と誤認してタスク停止・ユーザーへの設定要求を行ってはならない。15〜30 秒待機してリトライし、疎通回復後に最後まで自律継続する。
- セキュリティフックにより `gcloud` CLI がブロックされる環境でも停止せず、`GCP_SA_KEY_JSON` から `/tmp/gcp_sa.json` を書き出して `GOOGLE_APPLICATION_CREDENTIALS=/tmp/gcp_sa.json` による Pure-Python GCE/IAP バックエンド（`package.utils.gcp_iap_tunnel.GceRestClient` / `PurePythonIapTunnelServer`）で続行する。

## BuildingMaster バルク UPSERT の MySQL Error 2013 耐性強化 (Issue #2482)
- `src/crawler/scripts/data_import/generate_building_master.py` の `generate_and_sync_building_master()` において、バルク `INSERT ... ON DUPLICATE KEY UPDATE` のチャンクサイズを `2000` から `DEFAULT_UPSERT_CHUNK_SIZE = 500` へ縮小し、単一クエリの実行時間およびロック保持時間を抑える。
- `_execute_upsert_chunk_with_retry()` により、各チャンク実行前に `close_old_connections()` を呼び出し、MySQL の一時的接続断・ロック競合（`OperationalError` コード `2013` / `2006` / `1213` / `1205`）発生時は `connection.close()` で壊れたコネクションを破棄した上で指数バックオフ付きで最大3回リトライする。


