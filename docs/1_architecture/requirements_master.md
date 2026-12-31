# 要件定義書 (Requirements Specification)

## 1. プロジェクト概要

### 1.1 目的

本システムは、日本の主要不動産会社およびポータルサイト22社以上のWebサイトから不動産物件情報を自動収集し、構造化されたデータベースに保存することを目的とする。

### 1.2 背景

不動産投資や物件購入の意思決定には、複数の不動産会社の物件情報を横断的に比較・分析する必要がある。しかし、各社のWebサイトは独自のフォーマットで情報を提供しており、手動での情報収集・整理には多大な時間とコストがかかる。本システムは、この課題を自動化により解決する。

### 1.3 スコープ

**対象範囲:**
- 22社以上の不動産会社・ポータルサイトからの物件情報収集
- 4種類の物件タイプ（投資用、マンション、戸建て、土地）
- データの正規化とデータベース保存
- 機械学習モデルによる理論価格推定（一次・二次推論）API
- 価格推定APIの外部呼び出し（CORS対応・APIキー認証）およびSwagger UI
- ローカル環境およびクラウド環境での実行

**対象外:**
- リアルタイム監視・通知機能
- ユーザー向けフロントエンドUI（本システムではSwagger UIとAPIのみを提供）
- データ分析・可視化機能

---

## 2. 機能要件

### 2.0 価格推定推論APIおよびSwagger機能要件

#### FR-EST-001: 学習済みモデルを用いたリアルタイム推論API
- マンション、戸建て、一棟アパート、土地の4種別に対する推定価格推論エンドポイント（`POST /api/evaluation/predict/<type>`）を提供すること。
- 送信された物件特徴量に基づき、学習済みモデル（CatBoost / LightGBM 等）を用いて一次推論（基本理論価格）および二次推論（内装・間取りスコア加味精密価格）を算出して返却すること。

#### FR-EST-002: 外部システムからのAPI呼出し対応（CORS・認証）
- 外部のフロントエンドや外部クライアントからのクロスオリジン呼出しを可能とするため、CORS（プリフライト OPTIONS リクエスト対応）を実装すること。
- セキュリティ保護のため、APIキー（`X-API-KEY` ヘッダー）によるアクセス制御をサポートし、環境変数設定に応じて検証を行うこと。

#### FR-EST-003: Swagger UI (OpenAPI 3.0) 提供
- エンドポイント `/docs` にて、ブラウザから仕様確認および対話的テスト呼出し（Try it out）が可能な Swagger UI を提供すること。
- 仕様定義ファイルは OpenAPI 3.0 準拠の YAML 形式で `/api/openapi.yaml` より配信すること。

#### FR-VIEW-2152: Next.js 閲覧画面向け物件一覧API (`GET /api/viewer/properties`) (Issue #2152)
- Next.js 閲覧画面から Cloud SQL の評価済み物件一覧を取得するための `GET /api/viewer/properties` エンドポイントを Flask API（`src/crawler/routes/viewer_api_routes.py`）に提供すること。
- 既存の `X-API-KEY`（`ESTIMATION_API_KEY`）認証で保護し、環境変数 `ALLOWED_GOOGLE_EMAILS` が設定されている場合は `X-Viewer-User-Email` ヘッダーの許可リスト照合も行うこと。
- `PropertyEvaluation` を `total_investment_score` 降順（上限200件、`company` / `property_type` / `q` クエリ対応）で取得し、`SiteRegistry` 経由で各社テーブル・`MunicipalPotential`・`StationPotential` とバッチ結合（N+1 回避）すること。
- レスポンスは `{"items": [...], "syncedAt": "<ISO日時>"}` 形式で、基本物件属性・路線配列 `routes`・`evaluation`・`municipalPotential`・`stationPotential` を返却すること。

#### FR-SEC-2176: 外部公開 API エンドポイント セキュリティ強化 (Issue #2176)
- **外部公開 API サーフェス最小化 (`API_PUBLIC_ONLY=true`)**: `realestate-api-*` では価格推定 (`/api/evaluation/*`)・物件ビューワー (`/api/viewer/*`)・ヘルスチェック (`/`, `/health`, `/api/health`)・OpenAPI (`/docs`, `/api/openapi.yaml`) 以外の管理・クローラー起動・停止系エンドポイント (`/api/kill`, `/api/crawl/task`, 各社クローラールート等) を `403 Forbidden` で遮断すること。
- **API キー定数時間比較**: `src/crawler/main.py` の `X-API-KEY` 検証は `hmac.compare_digest` による定数時間比較を行うこと。
- **本番環境 Swagger UI / OpenAPI 認証保護**: `IS_CLOUD=true` 環境では `/docs`, `/docs/*`, `/api/openapi.yaml` にも `X-API-KEY` 認証を必須とすること（ローカル開発環境では従来通り無認証アクセスを許可）。
- **CORS オリジン制限 (`CORS_ALLOWED_ORIGINS`)**: 環境変数 `CORS_ALLOWED_ORIGINS`（カンマ区切り）が設定されている場合、許可オリジンに一致するリクエストにのみ `Access-Control-Allow-Origin` と `Vary: Origin` を付与すること。
- **Google ID トークン (JWT) 署名検証**: 物件ビューワー API (`viewer_api_routes.py`) において、`Authorization: Bearer <id_token>` が渡された場合は `google.oauth2.id_token.verify_oauth2_token` で署名・`email_verified`・`ALLOWED_GOOGLE_EMAILS` を検証すること。また `REQUIRE_GOOGLE_ID_TOKEN=true` 設定時は平文 `X-Viewer-User-Email` ヘッダーによるフォールバックを拒否し `401` を返却すること。

#### FR-SEC-2184: `realestate-api-*` の Cloud Run IAM 認証必須化（`allUsers` 廃止） (Issue #2184)
- `terraform/cloud_run_api_service.tf` から `allUsers` に対する `roles/run.invoker` バインディングを完全に削除し、未認証リクエストを Google Cloud Run のエッジで遮断すること。
- `crawler_runner` サービスアカウントおよび Terraform 変数 `estimation_api_invoker_members` で明示指定された IAM メンバー（サービスアカウント / Google アカウント等）にのみ `roles/run.invoker` を付与すること。

#### FR-SEC-2189: 物件ビューワー専用 SA および OIDC 認証付き API ヘルスチェック監視 (Issue #2189)
- Next.js 物件ビューワー専用の最小権限サービスアカウント `viewer-api-invoker-${var.environment}` を作成し、`realestate-api-*` の `roles/run.invoker` のみを付与すること。
- `allUsers` 廃止に伴い未認証の外部外形監視を代替するため、Cloud Scheduler による OIDC 認証付き `/health` 定期チェック（5分間隔）を構成し、`setup_new_relic_synthetics.py --disable` で既存 Simple Monitor を安全に無効化できること。

#### FR-EST-004: マクロ経済指標の自動結合
- 国土交通省不動産価格指数、新発10年物国債利回り、日経平均株価、東証REIT指数、建設物価指数等のマクロ経済時系列データを物件の掲載年月（`inputDate`）に連動して特徴量に結合すること。
- 年代別の市場相場変動をモデルが説明可能とし、過去データ（2019〜2024）と現在（2026年）の価格水準差を吸収すること。

#### FR-EST-005: 時間概念と欠損値耐性の導入
- 過去データ（旧クローラー取得分）に存在する新設属性の欠損（NULL/空文字）に対して例外を起こさず安全に特徴量変換する防御機構を備えること。
- 学習時に掲載日からの経過日数に応じた時間減衰重み付け（Time-Decay Sample Weight）を適用し、最新の相場観を優先しつつ過去データの構造的関係を学習できること。



#### FR-ML-1210: 全国全自治体・全駅の時系列推移および2050年将来予測・立地適正化計画データの全量網羅要件 (Issue #1210)
- **社人研2020-2050年将来推計人口・世帯数マスター（全国1,741自治体・全量網羅）**:
  - 国立社会保障・人口問題研究所（社人研）が公表する日本の地域別将来推計人口・世帯数を、一部や上位のみではなく全国1,741市区町村（100%全量）について2025〜2050年（5年刻み）の推計値としてDBに保持すること。
  - 推計総人口、生産年齢人口比率、高齢化率、推計世帯数、単身世帯比率、2020年比増減率を保持し、ML特徴量および定性評価プロンプトで参照可能とすること。
- **国土交通省立地適正化計画（都市機能誘導区域・居住誘導区域GISデータ・全量網羅）**:
  - 全国の立地適正化計画作成・公表自治体における都市機能誘導区域・居住誘導区域データをDBマスタ化し、物件所在地（都道府県・市区町村・町丁目）に基づき誘導区域内外を判定できること。
  - 将来の行政インフラ撤退・資産価値崩壊リスク（区域外）および都市機能集中エリア（区域内）をML特徴量および定性評価プロンプトに反映すること。
- **自治体別過去10年実績推移（人口・所得・CAGR）および全国駅乗降客数過去10年推移**:
  - 総務省の住民基本台帳に基づく人口動態および市町村税課税状況等の調に基づく平均所得の過去10年年次推移を全国1,741自治体全量で保持すること。
  - 国土交通省国土数値情報（駅別乗降人員GISデータ）に基づき、全国全路線・全駅（約10,000駅）の過去10年年次推移を保持すること。
  - 前年比増減率（YoY）、3年年平均成長率（3Y CAGR）、モメンタムを算出・保持すること。
- **機械学習モデル（FEATURE_SETS / builder.py）への結合**:
  - 物件の掲載年月・所在地・最寄り駅に基づき、将来推計指標（uture_pop_change_2035, uture_working_age_ratio_2035等）、立地適正化指標（is_in_urban_induction_zone, is_in_residential_induction_zone）、時系列モメンタム指標（station_volume_3y_cagr, municipal_income_3y_cagr等）を全物件種別（mansion, kodate, apartment, tochi）の入力特徴量に組み込むこと。
- **定性評価（団長AIレビュー）へのコンテキスト注入**:
  - RAGプロンプト（danchou_rag.py）に将来人口予測、立地適正化エリア判定、過去推移トレンドを自然言語コンテキストとして完全注入し、10年後・15年後の出口戦略やリセールバリューの定性評価を生成すること。
- **サイレントフォールバックの完全排除**:
  - マスタ欠損時には暗黙のデフォルト値で隠蔽せず、明示的に検知・追跡可能なアーキテクチャとすること。

#### FR-EST-006: 借地権物件における地代取得および負債減価評価要件
- **スクレイピング抽出（全サイト共通）**: 各不動産サイトの詳細スペックテーブル等に記載された地代（月額・年額）表記（例: 「借地期間・地代（月額）：20年 20,000円」等）を検知し、統一フィールド名 `chidai`（月額円）および `chidaiStr`（元表記）として抽出・保存すること。
- **AI抽出（Single Unified Property Extractor）連携**: スクレイピングで未取得の場合でも、1物件1AIリクエストのプロンプトおよびフォールバック処理から `ground_rent_monthly_yen` を抽出し、未取得物件の地代を補完すること。
- **負債減価による適正価値判定**:
  - **投資用物件**: 実額年間地代（`chidai * 12`）をネット営業純利益（NOI）から直接控除し、収益還元価格およびキャッシュフローを地代負債分減額すること。
  - **実需物件（戸建て・マンション・土地）**: 地代支払負担の資本化価値（還元利回り5.0%仮定: 年間地代 ÷ 0.05）を負債として算定し、ML特徴量および理論価格評価に負債減価ディスカウントとして反映すること。

#### FR-CRAWL-635: クローラー4時間枠・一覧価格厳格抽出による差分スキップ・athome拡張・タイムアウト発報要件 (Issue #635)
- **クローラータイムアウト4時間 (14400s) 延長**:
  - `crawler_timeout` の上限およびデフォルトを 14400s (4時間) とし、内部締め切り `CLOUD_RUN_JOB_TIMEOUT_SEC` も連動すること。
  - Safety-Net のハング判定閾値を 15000s (14400s + 600s)、ML パイプライン起動時刻を 20:10 UTC (クローラー 16:00 UTC 開始 + 4時間 + 10分バッファ)、Cloud SQL バックアップ時刻を 22:00 UTC へ連動変更すること。

#### FR-ML-773: 再クローリング時公開終了物件の不整合フラグ維持およびML学習データからの不整合物件除外要件 (Issue #773)
- **再クローリング時公開終了物件の不整合フラグ維持**:
  - `ParseDetailPageAsyncBase._treatPage` において、`SkipPropertyException` 等で公開終了（`is_skipped=True`）を検知した際、すでに `needs_parser_fix=True` であればこれを `False` にリセットせず維持すること。
  - `is_published = False` と `delisted_at` を正しく記録しつつ、再クローリング対象フラグ（`needs_recrawl = False`）のみを解除すること。
- **ML学習データローダーにおける不整合物件の除外**:
  - `data_loader.py` の `get_evaluation_and_duplicate_caches`（または除外URLキャッシュ）において、`needs_parser_fix=True` または `data_quality_issue` が設定されている物件URLを抽出し、重複物件URLと同様に学習レコード収集対象から除外すること。
  - 外れ値やスペック欠損を持つ異常データが機械学習モデル（CatBoost / LightGBM）に混入するのを防止すること。

#### FR-ML-698: MLパイプラインの学習スキップオプション・GCSモデル永続化同期およびジョブタイムアウト2時間延長要件 (Issue #698)
- **通常実行時のモデル学習スキップ**:
  - `run_ml_pipeline.py` に `--skip-train` CLI オプションおよび環境変数 `ML_PIPELINE_SKIP_TRAIN=true` を導入し、日次の通常実行では時間のかかるモデル再学習（`train.py`、約42分）をスキップしてバルク価格推定・投資評価（`run_bulk_ml_evaluation.py`）を即座に開始できること。
  - Cloud Run Job `realestate-ml-pipeline-prod` の実行引数または環境変数に上記オプションを反映すること。
- **GCSバケットへの学習済みモデル群の永続化同期**:
  - `train.py` 実行後、生成されたすべてのモデル成果物（`*.joblib`）を GCS バケット（`ml_models/` プレフィックス）へ自動アップロードして永続化すること。
  - 推論実行時（`predict.py` または `run_ml_pipeline.py`）、ローカルの `models/` ディレクトリにモデルが存在しない場合、GCS から最新のモデル群を自動ダウンロードして推論を可能とすること。
- **MLパイプラインタイムアウトの2時間 (7200s) 延長とバックアップ時刻の整合性確保**:
  - Cloud Run Job `realestate-ml-pipeline-prod` のタイムアウトを `3600s`（1時間）から `7200s`（2時間）へ延長すること。
  - ML パイプラインの最遅終了時刻（21:10 UTC + 7200s = 23:10 UTC）に合わせて、Cloud SQL 自動バックアップ開始時刻 `start_time` を `23:00` から `23:30` に調整し、単体テスト（`test_crawler_timeout_4h_635.py`）のアサーションおよび整合性を完全担保すること。

#### FR-ML-704: バルクML価格推定処理の高速化とDB・N+1ボトルネック解消要件 (Issue #704)
- **重複物件判定時の実物件情報取得（_get_real_property）キャッシュ化**:
  - `calculate_property_similarity` および `find_duplicate_property` において、`PropertyEvaluation` から紐づく実物件モデル（`_get_real_property`）を問い合わせる処理に LRU キャッシュまたはインメモリ辞書キャッシュ（`property_cache`）を導入し、重複判定ごとの DB N+1 クエリを根絶すること。
- **未処理物件抽出（_filter_unprocessed_items）の最適化**:
  - `run_bulk_ml_evaluation.py` の未処理物件走査において、不要なカラムを含まないイテレーション、または評価済み URL 辞書による早期判定で不要な ORM 生成・転送オーバーヘッドを最小化すること。
- **互換性と整合性の維持**:
  - 既存の重複判定ロジック（類似度スコア算出・親レコード特定）およびテストケースとの完全な互換性を維持すること。
- **アットホームの対象エリア拡大および並行度向上**:
  - 対象エリアを従来の東京都 (`tokyo/city/`) から、埼玉県 (`saitama/city/`)、神奈川県 (`kanagawa/city/`)、千葉県 (`chiba/city/`)、愛知県 (`aichi/city/`) を含む1都4県へ拡張すること。
  - 詳細取得並列度 `DETAIL_PARARELL_LIMIT` を 1 から 3 へ引き上げ、巡回スループットを3倍化すること。
- **一覧カード価格抽出の厳格化による差分スキップ100%正常化**:
  - `baseParser._extract_card_price` において、「1分」「2階」などの無関係な数字の誤抽出を完全防止し、「万円」「円」の単位表記を持つ100万円以上の正規価格パターンのみを抽出すること。
  - 全24サイト・全89物件種別で一覧カードからの価格取得精度を100%担保し、価格変更のない既存物件の詳細クローリングを確実にスキップすること。
- **タイムアウト・異常終了時の Slack 即時発報**:
  - `run_pipeline.py` において、制限時間超過 (`TimeoutError`) や未処理例外によりクローラーが強制終了された場合、未完走タスク番号、エラー内容、担当ジョブ一覧を Slack (`#property_alert` および `#dev-agent`) へ即座に通知すること。

#### FR-CRAWL-692: 詳細取得非同期並行化・差分TTL・タイムアウト枠・DB保護要件 (Issue #692, #1415)
- **詳細取得の非同期並行化（スループット向上と直列詰まり解消）**:
  - `_handle_local_execution` における `threading.Thread` 直列同期待機（`t.join(1.0)`）を解消し、`asyncio.to_thread` または非同期ワーカーを用いて `CLOUD_DETAIL_CONCURRENCY`（デフォルト 2）のセマフォ制御下で安全に並行処理すること。
  - DB コネクション過負荷を防止するため、過度な並行化（10〜20等）を禁止し、プロセス内並行度は最大 2〜3 に抑えること。
- **プロセス並行度の抑制による Cloud SQL / ProxySQL 負荷保護**:
  - `run_all_crawlers.py` のデフォルト並行度 `--parallel` を抑制し、全タスク合計の同時接続数が ProxySQL バックエンド上限（50）および Cloud SQL（db-f1-micro）の許容範囲内に収まるよう制御すること。
- **差分クロール TTL 14 日設定と一覧早期スキップ (Issue #1415 で 30 日 ➔ 14 日へ短縮)**:
  - `DIFFERENTIAL_TTL_DAYS` のデフォルト値を **14 日**とし、一覧カードから価格が取得でき、DB 価格と一致しかつ最終詳細取得日時（`last_detail_fetched_at`）から 14 日以内の物件は詳細ページアクセスを完全にスキップすること。

#### FR-CRAWL-1415: TTL経過物件の全件直接URLクロール＆掲載終了フラグ更新・ローカル日次スケジュール実行要件 (Issue #1415)
- **物件詳細差分 TTL の 14 日短縮**:
  - `ParseMiddlePageAsyncBase._callApi` の `DIFFERENTIAL_TTL_DAYS` 既定値および `filter_differential_items` の `ttl_days` 既定値を `30` 日から **`14` 日**に短縮すること。
- **TTL（14日）経過公開中物件の全件直接 URL クロールと掲載終了フラグ更新**:
  - 一覧ページから消滅した成約・取下げ物件は一覧起点クロールでは再訪されないため、全登録物件モデル（`SiteRegistry.get_all_property_model_entries`）および `PropertyEvaluation(is_published=True)` を横断し、詳細取得日時（`PropertyEvaluation.last_detail_fetched_at`、未設定または未評価レコードの場合は物件テーブルの `inputDateTime` / `updateDateTime`）が 14 日を超過した公開中物件 URL を漏れなく抽出すること。
  - 抽出した全対象 URL を直接開いてクロール（`ParseDetailPageAsyncBase` / `UrlRouter` 経由）し、以下のとおり処理すること：
    1. **掲載終了検知時**（`ListingEndedException` / HTTP 404・410 等）: `PropertyEvaluation.is_published=False` かつ `delisted_at=now` を永続化する。
    2. **掲載継続時**: 通常クロールと同一パイプラインで物件詳細スペック・価格改定履歴（`PropertyPriceHistory`）・整合性検証・`last_detail_fetched_at=now`（`is_published=True`）を更新・保存する。
    3. **誤掲載終了防止ガード**: メンテナンス画面・WAF/アクセス遮断（403/429）・5xx・一時通信タイムアウト時は `is_published=False` への変更を絶対に行わず公開中ステータスを維持する。
- **ローカル本番実行定義（原則 1.1）に基づく毎日 08:30 JST 自動実行**:
  - 実行端末はローカル端末とし、`AGENTS.md` 原則 1.1（ローカル本番実行・インフラ接続厳守原則）および原則 1（完全ヘッドレス原則）に従うこと：
    1. Docker コンテナを使用せず、ホスト上の Python（`EXECUTION_ENV=host` / `PYTHON_PATH`）で直接実行する。
    2. 実行前に GCE インスタンス `proxysql-instance-prod`（zone: `asia-northeast1-a`, project: `sumifu`）の稼働状態を確認し、停止中であれば自動起動して受付可能になるまで待機する。
    3. `127.0.0.1:6033` への IAP トンネル（`gcloud.cmd compute start-iap-tunnel`）が未確立の場合はバックグラウンド（非表示ウィンドウ）で自動開設する。
    4. クロール開始前に必ず本番 DB への疎通確認（`SELECT 1`）を実行し、未接続・エラー時は放置せず即座に異常終了（Fail-Fast）する。
    5. 終了時は自身が起動した IAP トンネルプロセスを確実にクリーンアップし、共有インフラ保護原則（`ensure_resources_stopped.py`）に従って他ジョブ非稼働時のみ安全に ProxySQL 停止判定を行う。
  - 毎日 **08:30 JST** にローカル端末のヘッドレス定期スケジューラから自動実行すること。
- **クローラータイムアウト 5 時間 (18000s) への延長とインフラ整合性保証**:
  - `CRAWL_TIMEOUT_SEC`（1ジョブ上限）および Terraform `crawler_timeout`（Cloud Run Job タスク全体上限）を 18000s (5時間) に延長すること。
  - Safety-Net のハング判定閾値 `DEFAULT_HUNG_THRESHOLD_SEC` を 18600s (18000s + 600s) に更新すること。
  - ML パイプライン起動スケジュール `ml_pipeline_schedule_cron` を `10 21 * * *` (21:10 UTC = 06:10 JST) に連動更新すること。
  - Cloud SQL 自動バックアップ開始時刻 `start_time` を `23:00` (JST 08:00) に連動更新し、バッチ実行中の DB 競合を完全遮断すること。

#### FR-CRW-007: クローリングURL識別子維持および0件取得防止要件
- **クエリパラメータ識別子維持 (`UrlMatcher`)**: rearie等、クエリパラメータ（`?id=` 等）で一意の物件詳細を識別するサイトにおいて、URL正規化処理で一意識別用パラメータを保護・維持し、同一URLへの衝突・上書きによる0件取得（Zero-Count Failure）を防止すること。
- **マルチ階層クローリングのセッション自律管理 (`Daikyo`)**: 都道府県・地域別階層構造を展開して詳細物件をクロールするパーサーにおいて、内部HTTPリクエスト用のセッションを自律管理し、外部からセッションが渡されない場合でも一覧・詳細の到達を完結させること。
- **並列上限定数定義の堅牢化 (`Nomura` / `Tokyu`)**: クラウド・ローカル双方の並列リクエスト制御において、未定義定数（`DEFAULT_PARARELL_LIMIT` 等）参照による NameError 実行時例外を根絶すること。

#### FR-CRW-012: 中間・一覧ページネーションの非再帰的反復処理およびスレッドリーク・OOM防止要件 (Issue #620)
- **非再帰反復ページネーション走査**: `ParseMiddlePageAsyncBase` において、一覧・中間ページの次ページ遷移（`parseNextPage`）は、同一スレッド・同一イベントループ内で直列的（Iterative）に次ページURLを追跡・取得すること。
- **再帰的スレッド生成・イベントループ増殖の根絶**: ローカルルーティング（`_handle_local_execution`）において同一または同種の一覧・中間クラスが次ページ取得時に再帰的 `threading.Thread` を生成して親スレッドを待ち状態（Join/Wait Stack）に保持し続ける設計を排除し、ページ数に比例したスレッド・メモリ消費（O(N) ➔ O(1)）を根絶すること。
- **ページ単位のDOMメモリ明示的解放**: 各一覧ページの取得・パース完了ごとに、BeautifulSoupツリー等のDOMレスポンス参照を即座に破棄（`del response`）し、大量ページ（50ページ以上）のクローリング中における cgroup メモリ上限超過（Exit Code -9 / SIGKILL）を完全に防止すること。

#### FR-CRW-676: クローラー巡回件数過少・ページネーション停止および0件取得・実行時異常の包括復旧要件 (Issue #676)
- **0件取得失敗 (Zero Count Failure) の根絶**:
  - `sumifu - invest_kodate` および `nomura - invest_kodate` の一覧開始URLおよびカテゴリー判定・セレクターを最新サイト構造に適合させ、対象物件が存在する一覧ページを確実に捕捉して0件取得異常を根絶すること。
- **1ページ目打ち切り (Pagination停止) の解消**:
  - `misawa - mansion`, `sekisui - mansion`, `odakyu - mansion` において、各サイトのHTMLページネーション要素（`a[rel='next']`, `.next a`, `a:contains('次へ')`, `page=` パラメータなど）を網羅的に探索するフォールバックを備え、1ページ目（30件）で走査が終了する不具合を解消すること。
- **実行時クラッシュ (Exit Code 1 / -9) の解消**:
  - `homes` (mansion, kodate, tochi) および `odakyu - investment` において、例外未捕捉クラッシュ（Exit Code 1）およびメモリ・タイムアウト強制終了（Exit Code -9）の原因となるリクエスト・パース処理を防御的に改修し、安定完走を保証すること。
- **極小件数サイトの抽出精度向上**:
  - `sumirin`, `daiwa`, `misawa` 等の取得件数が極少にとどまるクローラーについて、一覧抽出リンクパターンおよび検索条件を最新化し、掲載物件を漏れなく抽出すること。


### 2.1 データ収集機能

#### FR-001: 対象サイト
システムは以下の22社以上のWebサイトから物件情報を収集できること。

| 会社名 | 対象サイト | キー |
|--------|-----------|-----|
| 三井のリハウス | https://www.rehouse.co.jp/ | `mitsui` |
| 住友不動産販売 | https://www.stepon.co.jp/ | `sumifu` |
| 東急リバブル | https://www.livable.co.jp/ | `tokyu` |
| 野村の仲介+ | https://www.nomu.com/ | `nomura` |
| ミサワホーム不動産 | https://realestate.misawa.co.jp/ | `misawa` |
| 三井住友トラスト不動産 | https://smtrc.jp/ | `smtrc` |
| 三菱UFJ不動産販売 | https://www.sumai1.com/ | `sumai1` |
| みずほ不動産販売 | https://www.mizuho-re.co.jp/ | `mizuho` |
| 小田急不動産 | https://www.odakyu-chukai.com/ | `odakyu` |
| 東京建物不動産販売 | https://sumikae.ttfuhan.co.jp/ | `totate` |
| 大和ハウスリアルエステート | https://www.dh-realestate.co.jp/ | `daiwa` |
| 住友林業ホームサービス | https://www.sumirin-hs.co.jp/ | `sumirin` |
| 積水ハウス不動産 | https://www.sekisuihouse-fd.com/ | `sekisui` |
| 旭化成不動産レジデンス | https://www.afr-web.co.jp/ | `afr` |
| セキスイハイム不動産 | https://www.816heim.jp/ | `heim` |
| パナソニックホームズ不動産 | https://homes.panasonic.com/rearie/ | `rearie` |
| 京王不動産 | https://www.keio-fudosan.co.jp/ | `keio` |
| 西武不動産 | https://www.seibu-real.co.jp/ | `seibu` |
| 京急不動産 | https://www.keikyu-sumai.com/ | `keikyu` |
| 相鉄不動産販売 | https://www.sotetsu-re.co.jp/ | `sotetsu` |
| 京成不動産 | https://www.keisei-fudosan.co.jp/ | `keisei` |
| 大京穴吹不動産 | https://www.daikyo-anabuki.co.jp/ | `daikyo` |
| LIFULL HOME'S | https://www.homes.co.jp/ | `homes` |
| アットホーム | https://www.athome.co.jp/ | `athome` |

#### FR-002: 物件種別
システムは以下の4種類の物件タイプを収集できること。

1. **投資用不動産** (investment)
   - 一棟マンション（RC造・鉄骨造などの集合住宅一棟）
   - 一棟アパート（木造・軽量鉄骨造などの集合住宅一棟）
   - 投資用戸建て（賃貸収入目的の一戸建て）

   > [!NOTE]
   > 区分マンション、ビル、店舗/事務所、工場/倉庫、ホテル/旅館などは収集対象外

   **サイト別取得対象一覧:**

   | 会社名 | 一棟マンション | 一棟アパート | 投資用戸建て | 備考 |
   |--------|-------------|------------|------------|------|
   | 三井のリハウス | ○ | ○ | ○ | |
   | 住友不動産販売 | ○ | ○ | ○ | |
   | 東急リバブル | ○ | ○ | × | 戸建てカテゴリなし |
   | 野村の仲介+ | ○ | ○ | ○ | |
   | ミサワホーム不動産 | ○ | ○ | × | 戸建てカテゴリなし |

2. **中古マンション** (mansion)
   - 区分所有マンション

3. **戸建て** (kodate)
   - 中古戸建て
   - 新築戸建て

4. **土地** (tochi)
   - 宅地
   - 更地

#### FR-003: 収集データ項目
※詳細な収集項目は、本ドキュメント末尾の「投資用物件 サンプルURL・取得項目調査」セクションを参照してください。

#### FR-008: Dependabot日次自動マージ・自律修復機能
システム運用および依存セキュリティの健全性を維持するため、以下の要件を満たす自動マージ＆修復パイプラインを提供すること。

1. **定時自動実行**: 毎日定時（UTC 00:00 / JST 09:00）にスケジュール実行され、手動トリガー（workflow_dispatch）およびローカルCLI実行も可能であること。
2. **対象PRの抽出**: Dependabotが作成したオープン状態のPull Requestを走査・検出すること。
3. **CIチェック検証**: 対象PRに対して実行されたCI（Parser Tests, Snyk Security Scan, SonarCloud Scan等）がすべて成功（SUCCESS）していることを厳格に検証すること。
4. **安全な自動マージ**: 全CIが成功し、かつマージ可能（MERGEABLE）なPRのみをSquashマージし、リモート作業ブランチを自動削除すること。
5. **コンフリクト・遅延の自動解消**: `master` より遅延しているPRには最新 `master` を自動合流（`gh pr update-branch`）し、コンフリクト発生時は `@dependabot rebase` を自動発行して最新 `master` 基準でPRを自律再構築させること。
6. **CI失敗PRの自律修復 (Auto-Heal)**: CI失敗時はログを解析し、依存関係の競合解消や互換性パッチを自動適用してPRブランチへプッシュ、CI再走査を自動要求すること。

#### FR-009: 物件詳細ページ到着時の動的種別判定およびパーサー自己切り替え共通化
物件一覧ページの巡回やURL解決時に想定していた物件種別（例: マンション一覧からのリンク等）と、実際に取得した物件詳細ページの種別（戸建て、土地、投資用アパート等）が異なるケースにおいて、詳細ページ到着時に自動で種別を正しく判定し、適切なパーサーおよびモデルエンティティに切り替えて抽出を継続する共通機能を提供する。

1. **到着時共通種別判定**: `BaseParser.parsePropertyDetailPage` においてHTMLロード完了直後、URL、ページタイトル、スペック情報（`_get_specs`）、および本文テキストを `PropertyTypeDetector.detect` に投入し、高精度な共通種別判定（Yield Guard最優先 ➔ スペック ➔ タイトル ➔ 本文 ➔ URL）を実施すること。
2. **パーサー動的自己切り替え**: 判定された物件種別がパーサーの事前想定種別（`self.property_type`）と異なる場合、`UrlRouter` を用いて当該サイトかつ新種別に対応するパーサーを動的にインスタンス化し、取得済みのHTMLツリーを渡してパース処理を安全に引き継ぐこと。
3. **整合性の維持とロギング**: 種別切り替え時は `[PropertyTypeSwitch]` ログを記録し、生成されるエンティティモデル（Django Model）も新種別のモデルへ差し替えて後続のDB保存・特徴量抽出・価格推定処理に渡すこと。
4. **区分住戸ガード (Issue #534)**: 住友不動産販売（sumifu）のマンションパーサーで処理中のページのうち、スペック表の「専有面積」に正の数値の面積があり「土地面積」が無い（空欄を含む）ページ（区分所有の住戸）は、検出種別がマンション以外（賃貸中による投資判定、テラスハウスによる戸建て判定等）であっても一棟投資・戸建て・土地パーサーへ切り替えないこと。切替先の土地面積・法令制限等の必須項目が空となりバリデーション失敗で保存不能となるのを防ぐ。
#### FR-010: 全国・広域クロールおよび完全ページネーション巡回要件
システムは、各社サイトの物件データを数万件規模で漏れなく収集するため、以下の要件を満たすこと。

1. **広域・全国クロール網羅**:
   - 特定都道府県（東京都のみ等）や特定市区町村（単一区のみ等）への過度な限定指定を廃止し、全国47都道府県または各社が物件を展開する全対象エリアを巡回すること。
   - 大手ポータル（athome, homes等）および全国規模各社（大京, 大和ハウス, 住信SBI, 住友林業, 小田急等）において、全国・広域エリアを起点とした巡回ルートを確立すること。
2. **ページネーションの完全走査**:
   - サイト側のCSS設計変更（Tailwind CSS化、カスタムクラス、アイコン化等）に柔軟に追従し、次ページリンク（`parseNextPage`）を確実に検知して最終ページまで走査を継続すること。
   - 1ページ目のみで巡回が早期終了する不具合を排除し、全ページに渡る完全取得を保証すること。
3. **多段エリア選択の整合ドリルダウン**:
   - エリア選択が階層化（都道府県 ➔ エリア選択 ➔ 市区町村 ➔ 物件一覧）されているサイト（三井, 東急等）において、親ページを物件一覧と誤認することなく、最末端の物件一覧ページまで確実に到達すること。
4. **API認証・アクセス制御ヘッダの適合**:
   - リファラー検証（Refererチェック）等を行うサイト（京王等）に対しては適切なHTTPヘッダを付与し、`403 Forbidden` や取得失敗を防止すること。

#### FR-011: 物件種別・サイト規模別タスクアレイ分散制御要件 (Issue #608)
Cloud Run Jobs の 8並列タスクアレイにおいて、各インスタンスのリソースだぶつきを排除し最短時間で自律終了させるため、以下の要件を満たすこと。
1. **種別・規模別 8タスク分離 (`distribute_jobs`)**:
   - **Task 0**: 大手仲介（三井, 住友, 東急, 野村, ミサワ）のマンション種別（最大量）。
   - **Task 1**: 大手仲介の戸建種別。
   - **Task 2**: 大手仲介の土地種別。
   - **Task 3**: 大手仲介および信託3社（smtrc, sumai1, mizuho）の投資用物件（投資戸建, 投資アパート, 投資）。
   - **Task 4**: 信託3社および電鉄・ハウスメーカー系17社の中小規模居住用物件（全種別）。
   - **Task 5**: LIFULL HOME'S の全種別（マンション, 戸建, 土地, 投資アパート）。
   - **Task 6**: アットホーム（athome）のマンション種別（Playwright 単独集中実行）。
   - **Task 7**: アットホーム（athome）のその他種別（戸建, 土地, 投資アパート）。
2. **コンテナ内全種別一斉起動 & 会社別並行度制限の適正化**:
   - 各コンテナ起動時、割り当てられた全ジョブが待機キューに滞留せず即座に並行実行されるよう、会社別同時プロセス数上限（`COMPANY_CONCURRENCY_LIMITS`）を種別数に合わせて緩和・適正化すること。
3. **早期完了インスタンスの即時安全停止**:
   - ジョブが少ない・軽量なタスク（Task 3, Task 4等）は20〜30分で完了し、コンテナを即時正常終了（Exit 0）させること。

#### FR-CRW-013: Cloud Run Executions 取得耐障害性およびスペック解析フッターノイズ除外要件 (Issue #634)
- **Cloud Run Executions 取得耐障害性 (`ensure_resources_stopped.py`)**:
  - `_get_active_cloud_run_executions` において、`run_v2` および REST API の `jobs.list` 権限（`run.jobs.list`）が 403 PERMISSION_DENIED 等で拒否された場合でも、対象となるジョブ名候補群（`job_prefixes` および環境サフィックス）に対して直接ジョブ別 Executions エンドポイント（`https://run.googleapis.com/v2/{job_full_name}/executions`）を照会するフォールバックを実行すること。
  - IAM 定義（`terraform/iam.tf`）において、Crawler Runner サービスアカウントにプロジェクト単位の `roles/run.viewer` を付与し、API 呼び出し権限を担保すること。
- **パーサースペック解析におけるフッター・ナビゲーションノイズ混入根絶 (`ParserBase`)**:
  - `_get_specs`（`_ingest_tr_specs`, `_ingest_dl_specs`, `_ingest_table_row_specs`）において、`footer`, `nav`, `.footer`, `#footer`, `.footerLinks`, `.sidebar`, `.recommend` 等のナビゲーション・フッター要素配下に存在する定義リスト（`dl`）やテーブル（`tr`）を解析対象から除外すること。
  - サイト共通フッターに記載された投資物件リンクや想定利回りバナーを物件スペックとして誤認識し、非投資物件（土地・マンション・戸建て等）が投資物件と誤判定されて全件スキップ（実質0件取得）となる現象を恒久的に根絶すること。
#### FR-CRW-014: ParserBase 安全上限値適正化および環境変数制御要件 (Issue #643)
- **安全上限値の適正化 (`ParserBase`)**:
  - `ParserBase` の `MAX_PAGES_PER_JOB`（デフォルト 2,000 ページ）および `MAX_PROPERTIES_PER_JOB`（デフォルト 50,000 件）を設定する。
  - 通常のポータル・大手仲介サイトの巡回規模（最大数百ページ、数千件程度）で確実に抵触せず、無限ループ障害発生時のみ安全に停止させるフェイルセーフとする。
- **動的オーバーライド (`os.getenv`)**:
  - 環境変数 `MAX_PAGES_PER_JOB` および `MAX_PROPERTIES_PER_JOB` が指定されている場合、正の整数値であれば動的に上書き適用可能とすること。

#### FR-CRW-015: 不整合データ (needs_parser_fix) の分散再クローリングおよび掲載終了連携要件 (Issue #735)
1. **ピンポイント再取得**: `PropertyEvaluation.objects.filter(needs_parser_fix=True, is_published=True)` を対象とし、パーサー改修後やデータ不整合検知後に異常フラグが付与された物件のみをピンポイントで再取得すること。
2. **通常クローラー準拠の並列・分散制御**:
   - **水平分散**: Cloud Run Jobs の 8並列タスクアレイ（`CLOUD_RUN_TASK_INDEX` / `CLOUD_RUN_TASK_COUNT=8`）および CLI オプション（`--task-index`, `--task-count`）による Modulo 分割（`property_id % task_count == task_index`）に対応し、タスク毎に均等・決定論的に分散実行すること。
   - **プロセス内並行度**: 通常クローラーの詳細取得上限と完全同一の `DETAIL_PARARELL_LIMIT = 3`（`CLOUD_DETAIL_CONCURRENCY` / `--concurrency` で上書き可能）でセマフォ制御すること。
3. **フラグライフサイクルの自動更新**:
   - **再取得成功時**: 正常データ抽出完了後、自動で `needs_parser_fix=False` および `data_quality_issue=""` に更新すること。
   - **掲載終了検知時**: 404 や販売終了文言（`ListingEndedException` / `SkipPropertyException`）を検知した場合、自動で `is_published=False`、`delisted_at=now()`、`needs_parser_fix=False` に更新すること。

#### FR-CRW-016: 指定サイト・物件種別絞り込みクローリングおよび不要コンテナ起動抑制要件 (Issue #801)
1. **サイトと物件種別の柔軟な組み合わせ指定**:
   - Cloud Workflows 引数（`company`, `propertyType` / `type`）、およびクローラー CLI / 環境変数において、特定サイト（カンマ区切りまたは単一）と特定物件種別（カンマ区切りまたは単一）をAND条件で組み合わせて対象ジョブを絞り込み可能であること。
   - `sites` トークン指定（`tokyu:mansion`, `sumifu` 等）とも併用・互換性を維持すること。
2. **Cloud Workflows レベルでのタスク数動的抑制**:
   - Cloud Workflows (`daily_pipeline.yaml`) において、指定されたサイト・種別の組み合わせに合致する対象ジョブ数（`target_jobs_count`）に応じて、Cloud Run Job 実行時の `taskCount`（コンテナ起動数）を動的に抑制すること。
   - 不要なコンテナを物理的に起動させず、Cloud Run リソースおよびコスト消費を最小化すること。
3. **コンテナ内ゼロジョブ即時終了フェイルセーフ**:
   - 起動されたタスク（コンテナ）において、自タスクに割り当てられた担当ジョブが0件である場合、DB疎通待機やProxySQL起動を待機することなく即座に正常終了（Exit Code 0）すること。
4. **日次パイプラインにおけるML学習スキップと価格推定維持**:
   - 日次実行ワークフローにおいて、MLモデルの再学習（`train.py`）をスキップ（`--skip-train` / `ML_PIPELINE_SKIP_TRAIN=true`）し、価格推定（`run_bulk_ml_evaluation.py`）およびお宝物件通知（`send_recommendations.py`）のみを実行すること。MLモデルの再学習は月次等の定期バッチに分離すること。

#### FR-CRW-017: 深夜日次ワークフロー実行時におけるポータルサイト（athome/homes）除外要件 (Issue #813)
1. **日次定常実行時のポータルサイト除外**:
   - 深夜1時（JST）から実行される日次パイプライン（Cloud Scheduler -> Cloud Workflows: `daily_pipeline.yaml`）において、クローリング対象から大手ポータルサイト（アットホーム: athome、ホームズ: homes）を除外（`skipPortals: true`）して実行すること。
2. **Cloud Workflows でのタスク数自動最適化**:
   - `skipPortals: true` 指定時、全8タスクのうちポータル専用タスク（Task 5: homes, Task 6: athome mansion, Task 7: athome その他）の起動を抑制し、`taskCount: 5` で実行すること。
3. **ML推論・価格推定におけるポータル除外連携**:
   - 日次パイプラインの後続 ML 推論・評価ステップにおいても `--skip-portals` を連携させ、高速かつ低コストに日次バッチを完遂させること。


---

# 投資用物件 サンプルURL・取得項目調査

各不動産サイトにおける「投資用・事業用」物件のURL構造とサンプルURL、および取得すべきデータ項目の調査結果です。

## 1. 三井のリハウス (Mitsui Rehouse)

**遷移フロー:**
`トップ` -> `投資・事業用トップ` -> `都道府県選択` -> `物件種別選択 (一棟マンション等)` -> `一覧` -> `詳細`

| ページ種別 | URLパターン / サンプル | 備考 |
| :--- | :--- | :--- |
| **トップ** | https://www.rehouse.co.jp/buy/tohshi/ | 投資用トップ |
| **一覧 (一棟マンション)** | https://www.rehouse.co.jp/buy/tohshi/shueki/mansion/prefecture/13/ | 東京都 |
| **一覧 (一棟アパート)** | https://www.rehouse.co.jp/buy/tohshi/shueki/apartment/prefecture/13/ | 東京都 |
| **詳細 (一棟マンション)** | https://www.rehouse.co.jp/buy/tobkdetail/F21X2A03/ | 事業用ページ |
| **詳細 (一棟アパート)** | https://www.rehouse.co.jp/buy/tobkdetail/F00X2A01/ | 事業用ページ |

## 2. 住友不動産ステップ (Sumitomo Step)

**遷移フロー:**
`トップ` -> `投資用トップ` -> `エリア検索` -> `一覧` -> `詳細`

| ページ種別 | URLパターン / サンプル | 備考 |
| :--- | :--- | :--- |
| **トップ** | https://www.stepon.co.jp/pro/ | 投資用トップ |
| **一覧 (東京全域)** | https://www.stepon.co.jp/search/list/?type=pro2&searchType=area&prefCd=13 | パラメータで絞り込み |
| **詳細 (一棟マンション)** | https://www.stepon.co.jp/pro/detail_15223132/ | ID形式 |
| **詳細 (一棟アパート)** | https://www.stepon.co.jp/pro/detail_14233005/ | |
| **詳細 (投資用戸建)** | https://www.stepon.co.jp/pro/detail_13214008/ | |

## 3. 東急リバブル (Tokyu Livable)

**遷移フロー:**
`トップ` -> `投資用トップ` -> `エリア選択` -> `一覧` -> `詳細`

| ページ種別 | URLパターン / サンプル | 備考 |
| :--- | :--- | :--- |
| **トップ** | https://www.livable.co.jp/fudosan-toushi/ | 投資用トップ |
| **一覧 (東京全域)** | https://www.livable.co.jp/fudosan-toushi/tatemono-tokyo-select-area/a13000/ | |
| **詳細 (一棟マンション)** | https://www.livable.co.jp/fudosan-toushi/C1325YE45/ | ID形式 |
| **詳細 (一棟アパート)** | https://www.livable.co.jp/fudosan-toushi/C4825Z921/ | |
| **詳細 (投資用戸建)** | *収集対象外* | |

## 4. ノムコム・プロ (Nomucom Pro)

**遷移フロー:**
`トップ` -> `検索条件入力` -> `一覧` -> `詳細`

| ページ種別 | URLパターン / サンプル | 備考 |
| :--- | :--- | :--- |
| **トップ** | https://www.nomu.com/pro/ | |
| **一覧 (検索結果)** | https://www.nomu.com/pro/search/?area_ids[]=1311 | GETパラメータ |
| **詳細 (一棟マンション)** | https://www.nomu.com/pro/bukken_local_id/RF870129/ | |
| **詳細 (一棟アパート)** | https://www.nomu.com/pro/bukken_local_id/A7770005/ | |
| **詳細 (投資用戸建)** | https://www.nomu.com/pro/bukken_local_id/FB6BX015/ | |

## 5. ミサワホーム不動産 (Misawa Home)

**遷移フロー:**
`トップ` -> `事業用検索` -> `地域選択` -> `一覧` -> `詳細`

| ページ種別 | URLパターン / サンプル | 備考 |
| :--- | :--- | :--- |
| **トップ** | https://realestate.misawa.co.jp/search/sale/ | |
| **一覧 (東京・投資)** | https://realestate.misawa.co.jp/search/sale/list/?pref=tokyo&bukken_type[]=9 | bukken_type=9が投資用 |
| **詳細 (一棟マンション)** | https://realestate.misawa.co.jp/search/sale/detail/9533107/ | |
| **詳細 (一棟アパート)** | https://realestate.misawa.co.jp/search/sale/detail/9531093/ | |



**全物件共通項目:**
- 物件名 / タイトル
- 価格（文字列・数値）
- 住所
- 交通情報（最大5路線）
- 登録日時
- 物件詳細ページURL

**マンション固有項目:**
- 専有面積
- 間取り
- 所在階
- 築年月
- 管理費
- 修繕積立金
- バルコニー面積

**戸建て固有項目:**
- 土地面積
- 建物面積
- 構造
- 築年月
- 建ぺい率
- 容積率

**土地固有項目:**
- 土地面積
- 地目
- 建ぺい率
- 容積率
- 用途地域
- 接道状況

**投資用固有項目:**
- 表面利回り
- 年間想定賃料
- 土地面積
- 建物面積
- 構造
- 総戸数（アパート・マンションの場合）

#### FR-004: データ収集フロー
システムは以下のステップで物件情報を収集すること。

1. **Start**: クローリング開始、地域選択
2. **Region/Area**: 都道府県・市区町村の選択
3. **List**: 物件一覧ページの走査
4. **Detail**: 物件詳細ページの解析・保存

#### FR-004-DIFF: 差分クロール機能 (Differential Crawling)
システムは一覧ページ走査（Middle Page）から詳細ページ取得（Detail Page）への遷移時、無駄な全件詳細フェッチを抑制し、差分のみを取得すること。
- **新規判定**: DBに存在しない `pageUrl` の物件は詳細ページをフェッチして新規保存すること。
- **価格改定検知**: 一覧上に価格が表示されている場合、DB既存の `price` と比較し、変動がある場合は詳細ページを再取得して最新化すること。
- **キャッシュ生存更新**: 価格変更のない既存物件およびTTL内の既存物件は詳細フェッチをスキップし、`updateDateTime`（更新日時）をバッチ更新して「生存確認」を行うこと。初回登録日時（`inputDateTime`）は不変で保護すること。
- **TTL鮮度維持**: DB登録から設定日数（デフォルト7日）が経過した物件は定期的に詳細再フェッチを行い、掲載情報の鮮度を担保すること。
- **強制フルクロール対応**: 環境変数 `FORCE_FULL_CRAWL=true` 時は差分判定をバイパスし全件取得を実行できること。

### 2.2 データ保存機能

#### FR-005: データベース保存（1物件1レコードマスタ原則）
- 収集した物件情報をMySQLデータベースに保存すること。
- 各社・各物件種別ごとに専用のテーブルを持つこと。
- 重複物件は `pageUrl` で識別し、既存レコードを最新情報で上書き更新すること（同一URLの多重登録を防止し、1物件1行の整合性を保証）。

#### FR-005-HIST: 価格改定履歴の記録 (Price History Tracking)
- 既存物件の価格変動（値下げ・値上げ）が検知された場合、物件テーブル本体を最新価格に上書き更新するとともに、改定履歴（旧価格、新価格、価格差分、改定日時）を専用の `PropertyPriceHistory` テーブルに記録すること。
- これにより、物件マスタテーブルの整合性（1物件1レコード）を維持しながら、過去の価格推移と値下げトレンドを追跡可能とすること。

#### FR-005-MIGRATE: 既存重複データの価格履歴移行とクリーンアップ
- 過去のクロールで同一 `pageUrl` のレコードが複数登録されているテーブルに対し、時系列順（`inputDateTime` 昇順）に価格差分を抽出し、`PropertyPriceHistory` へ移行すること。
- 最新レコードを生存マスタとして保持（`inputDateTime` に最古登録日時、`updateDateTime` に最終確認日時を設定）し、`PropertyEvaluation` 等の関連参照を最新IDへ再リンクした上で、旧重複レコードを安全に削除すること。

#### FR-006: データ正規化
以下のデータ正規化を実施すること。

**Dual Storage Pattern:**
- 価格: `priceStr` (例: "5,480万円") + `price` (例: 54800000)
- 面積: `senyuMensekiStr` (例: "81.65㎡") + `senyuMenseki` (例: 81.65)

**Transportation Fields Pattern:**
- 最大5路線の交通情報を保持
- 各路線につき8フィールド（路線名、駅名、徒歩分数等）

**Computed Fields:**
- 旧耐震判定（1982年1月1日以前）
- 平米単価（管理費・修繕積立金）
- 階数情報の分解（所在階、地上階数、地下階数）

#### FR-007: データバリデーション
以下のフィールドは必須とし、欠損時はレコードを保存しないこと。

**全モデル共通:**
- `propertyName`, `pageUrl`, `inputDate`, `price`, `address`
- `railway1` (または `traffic`)

**物件種別ごと:**
- **Mansion**: `senyuMenseki`, `madori`
- **Kodate**: `tochiMenseki`, `tatemonoMenseki`
- **Tochi**: `tochiMenseki`, `kenpei`, `youseki`
- **Investment**: `landArea`, `buildingArea`

#### FR-007-VAL: 全サイト全項目抽出検証・0補完隠蔽防止エラーロギング (Extraction Field Validation & Zero-Coercion Concealment Prevention)
- **暗黙0補完の隠蔽排除**: `clean_parsed_item` による未取得数値の 0 や未取得文字列の空文字への自動補完を行う前に、各パーサーが意図通り全項目を抽出できたかの完全性検証（`validate_extracted_fields`）を全物件で実行すること。
- **1物件1構造化エラーログ集約原則 (Single Structured Log Per Property)**:
  - 1つの物件で複数の項目不備（欠損・不正0値）が検出された場合でも、項目ごとにログを乱発せず、**物件単位でまとめて1件の構造化ログ（JSONペイロード付き `[PARSER_EXTRACTION_ERROR]`）**を出力すること。
  - **調査・デバッグ用コンテキストの保持**:
    - ログペイロードには、物件URL (`url`)、物件名 (`propertyName`)、会社名 (`company`)、モデル名 (`model`)、物件種別 (`property_type`) を含めること。
    - 不備項目一覧 (`failed_fields`)、不備詳細 (`details`: フィールド名、抽出された生値、検出理由、該当フィールドのセレクタ情報) を含めること。
    - パーサーに設定されている全セレクタ情報 (`selectors`) を含め、後続のセレクタ修正・自律修復（Auto-Heal）に即座に活用できるようにすること。
- **項目重要度別ハンドリング**:
  - **致命的必須項目 (`price`, `address`)**: 欠損時は `LoadPropertyPageException` を送出して処理を中断し、エラーHTML保存およびアラート発報。
  - **重要スペック項目 (`menseki`, `madori`, `chikunengetsuStr`, `kouzou`, `tochikenri`, `grossYield` 等)**: `[PARSER_EXTRACTION_ERROR]` 構造化ログを記録し、後続のAIフォールバック補完へ連携。
  - **任意・付加項目 (`kanrihi`, `syuzenTsumitate`, `kaisu`, `setsudou` 等)**: `[PARSER_EXTRACTION_WARN]` を記録。

#### FR-023: パーサー未取得項目のダミー・推測値フォールバック全廃
- **元データ忠実性原則**: 物件詳細ページ上に情報が存在しない（未記載・未取得）場合、勝手な推測値（"相談", "即時", "仲介", "所有権", "可", "不要", "不明"）やダミー文字列（"-"）を補填・代入することを厳禁とし、未取得状態（空文字 `""` または `None`）として保持すること。
- **対象パーサー**: `misawaParser`, `mitsuiParser`, `nomuraParser`, `sumifuParser`, `tokyuParser` を含む全パーサー。

### 2.3 テスト・品質保証機能

#### FR-008: ライブサイト到達・動的パース検証統合テスト
- 各サイトのスタート/一覧URLから実サイトの物件詳細URLを動的に抽出し、先頭1〜3件の実詳細ページにアクセスして各パーサーを実行すること
- 単なる必須項目（物件名・価格・住所等）だけでなく、そのサイト/モデルで定義されている全取得対象フィールド（価格・住所・面積・間取り・構造・築年・交通・土地面積・建蔽率・容積率・用途地域等）において、適切な値が漏れなく取得できていることを全件網羅検証すること
- `pytest` による自動テストスイートの一部として常時実行可能であること
- オフライン環境用に `@pytest.mark.live` によるマーカー制御を提供すること

#### FR-008-CRAWL: 全ジョブ本番経路クローリング保証テスト (Crawl Guarantee Matrix)
- **単一の正（SSOT）**: 本番ジョブ定義 `CRAWL_JOBS`（`package.utils.crawl_jobs`）をクローリング実行・テストマトリクスの唯一の正とする。部分ハードコードの別マトリクスを禁止する。
- **カタログ同期ゲート（オフライン可）**: 全 `CRAWL_JOBS` について、(1) `get_dispatch_map` に登録済み、(2) Start API クラスが解決可能、(3) シードURL（`urlList` / `SEED_URL` / ルート定義）が解決可能、をユニットテストで検証し、未登録ジョブがあれば FAIL とする。
- **本番パーサー経路のライブ保証**: 各ジョブについて、独自の ad-hoc リンク抽出ではなく本番パーサー（`parseRootPage` / `parseAreaPage` / `parsePropertyListPage` 等）で詳細URLを抽出し、詳細URLが 0 件なら Zero-Count Failure として FAIL とする。
- **取得対象フィールド保証**: 種別ごとの `EXPECTED_SPEC_FIELDS_BY_TYPE`（マンション/戸建/土地/投資）および `propertyName` / `price` / `address` が空・不正でないこと。任意／メタ項目は `OPTIONAL_OR_METADATA_FIELDS` に従う。
- **DB保存保証**: パース成功後に本番同様 `item.save(...)` で永続化し、主キーで再読込できること。保存なしは未成功。
- **ページング保証**: 各ジョブで本番パーサーの `parseNextPage` を一覧ページに適用する。次ページURLが返る場合は実際に取得して `pages_fetched >= 2` であること。次ページが無いサイトは `paging_exhausted=True` で合格可。`parseNextPage` の例外・同一URLループ・次ページ取得失敗は FAIL。
- **物件種別判定保証**: 詳細パース成功物件について `PropertyTypeDetector.detect`（AIなし）の判定がジョブ／パーサー想定種別と整合すること（`mansion`/`kodate`/`tochi`/`apartment`。投資系ジョブは `apartment`）。不一致は Skip して次URLへ。成功0件のままなら FAIL（誤種別のDB保存禁止）。
- **壁時計上限**: 全 `CRAWL_JOBS` ライブ保証の開始〜終了の実待機時間（壁時計）≤ 300 秒。超過は FAIL。Σ実行時間は問わない。Playwright 必須会社は会社内を順次（`-n 0`）とし、スケジュールは mizuho → (sekisui ∥ athome)（静的バケットとはオーバーラップ可。同時 Chromium は最大2社）。
- **実行環境別の並列数・方式（ローカル vs GitHub Actions）**:
  - **ローカル**: 静的 HTML 群は `pytest-xdist` のワーカー数を上限付き（既定 `-n 4`、`CRAWL_LIVE_XDIST_LOCAL` で変更可）とし、Playwright 必須会社（athome / mizuho / sekisui）は会社単位バケット（`-n 0`）を上記スケジュールで起動する。
  - **GitHub Actions (CI)**: 静的 HTML 群はランナーコアを活かす `-n auto`、Playwright 必須会社は同様に会社単位バケットを上記スケジュールで起動する。判定は `GITHUB_ACTIONS` / `CI=true`、または明示上書き `CRAWL_LIVE_PARALLEL_MODE=local|ci`。
  - PR 通常の integration マトリクスは `@pytest.mark.live` を除外（`-m "not live"`）し、ライブ保証は `task test-live`（環境別プラン）で実行する。
  - GitHub Actions ではライブ保証を 4 マトリクスジョブ（静的 1/2・静的 2/2・PW mizuho+sekisui・PW athome）に分割し、`CRAWL_LIVE_BUCKETS` / `CRAWL_LIVE_STATIC_SHARD` で各ジョブの対象を選択する。各ジョブの壁時計上限は 300 秒で、失敗ジョブのみ個別に再実行できる（詳細: [ci_cd_optimization_requirements.md](ci_cd_optimization_requirements.md) FR-004）。
- **二段階件数**: Phase 1（先頭3件スモーク）➔ Phase 2（最大20件）を環境変数 `CRAWL_SMOKE_SAMPLE_SIZE` で制御可能とする。
- **実行入口**: `task test-live` および `@pytest.mark.live` 付き統合テスト（`test_live_crawl_guarantee.py`）で実行する。

#### FR-017: ユニット完全性検証ミューテーションテスト機能 (Unit Integrity Mutation Testing)
- システムは、パーサーやロジックユニット、およびユニットテストの完全性を変異テスト（ミューテーションテスト）によって継続的に検証・保証すること。
- **Level 1 (Data Mutation / ドメインデータ故意破損注入)**: 全94モデル・全パーサーユニットに対し、必須・重要スペック項目への故意破損（None、0値、空文字、型不整合、境界値超過）を変異体として動的注入し、パーサー・バリデーション層（`validate_extracted_fields`）が変異を100%検知（Kill Rate = 100%）すること。全モデルの全フィールドが検証対象または任意・メタ項目に100%網羅分類されていること。
- **Level 2 (Code Mutation / コードAST変異テスト)**: コアロジック（基底パーサー、ルーター、種別判定、算出モジュール等）のコード構文木（AST）に対して変異（比較・論理演算子反転、戻り値破壊、定数変異）を動的に注入し、ユニットテストを実行して変異体を殺傷（Killed）できるか検証し、キル率（Mutation Score = Killed / Total）を計測すること。
- **運用化・閾値アサーション**: `task test:mutation` および `python src/crawler/scripts/run_mutation_testing.py` によりワンコマンドで実行・レポート出力可能とし、品質ゲート閾値を満たさない場合にエラー終了すること。


### 2.4 クローリング制御・障害耐性・アラート要件

#### FR-009: クローラー優先順位制御 (Smallest-Site-First)
- クロールジョブ実行時、物件件数の多い大手ポータル（Homes, Athome）や大手仲介（三井, 住友, 東急, 野村）を後回しにし、高速に処理が完了する小規模サイト・ハウスメーカー系・電鉄系サイトから優先的にクロールを実行すること。
- 大規模サイトの遅延によって他サイトのクロールが未実施になる事態を防止すること。

#### FR-010: 連続タイムアウト Fast-Fail & サーキットブレイカー
- 相手サーバーが無応答・タイムアウトを繰り返す場合（連続3回以上）、無制限なリトライを避け「接続失敗」と判定してジョブを即時中断 (Abort) し、パイプライン全体のハングアップを防止すること。

#### FR-011: 0件取得の失敗分類 (Zero-Count Failure)
- クローリング処理が正常終了（Exit Code 0）した場合であっても、取得件数が0件である場合は正常とみなさず「0件取得失敗 (Zero-Count Failure)」としてエラーアラートを発報し、失敗ジョブとして記録すること。

#### FR-012: 物件公開終了（404 / 掲載終了）のアラート除外
- 物件の公開終了（HTTP 404, Page Not Found, 掲載終了）による取得不可は正常なライフサイクルであるため、Slack エラーアラートチャンネルへの通知対象から除外（スキップ）すること。

#### FR-013: Slack疎通事前自己チェック (Step 0)
- クローリングおよびパイプラインの起動前（Step 0）に必ず `check_slack_connection.py` を実行し、Slackチャンネル名の変更やBot未招待による通知不達（`channel_not_found` 等）を事前検証すること。

#### FR-015: アラートチャンネル通知内容のERRORレベルログ出力 (Alert Channel Mirroring to Error Log)
- Slackのアラートチャンネル（`#alerts-mansion`, `#alerts-kodate`, `#alerts-tochi`, `#alerts-invest-apartment`, `#alerts-invest-kodate`, `#property_alert` 等、または `SLACK_ALERT_*` で指定された宛先）へ送信されるすべてのアラートメッセージ本文および異常内容は、Slack送信の成否に関わらず、必ずアプリケーションログへ `ERROR` レベル（`logger.error`）として同期出力・記録すること。
- これにより、GCP Cloud Logging 等の外部ログ監視システム（`severity>=ERROR` フィルター）において、Slackに発報されたシステム異常やパース障害が取りこぼされることなく網羅的に検知・集約されることを保証すること。

#### FR-016: APIリクエスト・レスポンスの送受信ペイロード構造化ログ出力 (API Request & Response Payload Logging)
- クローラーAPIサーバー（Flask）および非同期通信ミドルウェアにおいて、受信したリクエスト（HTTPメソッド、パス、クエリパラメータ、リクエストボディ/JSON/Form）および返却したレスポンス（HTTPステータスコード、処理時間ms、レスポンスボディ/JSON）をアプリケーションログに出力・記録すること。
- セキュリティ保護要件として、認証キー（`X-API-KEY`, `Authorization`、トークン等）および機密パラメータは自動でマスキング処理を行うこと。
- ログ肥大化防止として、極端に長大なレスポンスボディ（>2000文字）はプレビューに要約・クランプし、ステータスコードに応じた適切なログレベル（2xx/3xx: `INFO`, 4xx: `WARNING`, 5xx: `ERROR`）で記録すること。

#### FR-023: クローリング実行状況レポートの時間粒度向上要件 (開始・終了・所要時間内訳)
- 一括巡回バッチ（`run_all_crawlers.py`）完了時のSlack通知および日次JSONレポートにおいて、バッチ全体の「開始時間」「終了時間」「所要時間（〇時間〇分〇秒）」を明記すること。
- 物件件数内訳（会社×物件種別）および異常発生クローラーの各行において、全体サマリーと同等の粒度で「ジョブ開始時間」「ジョブ終了時間」「個別所要時間」を付与して出力すること。
- 単一の物件種別専用サイト（旭化成ストックヘーベル等）において、他種別への同件数誤登録を排除する種別アサーション（ガード機能）を備えること。

#### FR-027: Cloud Run 内部ルーティング保証 & 廃止済旧 URL 排除要件
- Cloud Run Jobs (`IS_CLOUD=true`) 環境において、クローラーの内部ルーティング（地域・一覧・詳細ページ遷移）が正常に行われるよう、`ApiRegistry` を通じた同一プロセス内ローカルディスパッチを常に許可すること。
- 旧アーキテクチャの廃止済み URL（`https://us-central1-sumifu.cloudfunctions.net`）へのハードコードや依存をリポジトリ全体から完全排除し、未設定時のフォールバックをローカルベース URL（`http://127.0.0.1:8000` または `API_BASE_URL` 環境変数）に統一すること。

#### FR-028: タスクアレイ集約レポート要件 (全89ジョブ完全可視化)
- Cloud Run Jobs のタスクアレイ実行（`task_count > 1`）時、各タスクは自身の担当範囲（`Task X/Y 担当: Z件`）を明示して進捗を記録・通知すること。
- クローラージョブ終了後に起動する ML Pipeline Job（`run_ml_pipeline.py`）は、最新クローラー実行の各タスクの実行結果（`CrawlerTaskExecution.results_json`）を網羅的に集約し、全89ジョブの実行状況（成功件数・失敗件数・未実行件数・個別失敗内訳）が一覧可能な統合集約レポートを Slack およびログへ日次 1 回だけ出力すること。クローラージョブの Coordinator（Task 0）は他タスクの完了を待機しない（Issue #549）。

### 2.5 実行制御機能

#### FR-014: コマンドライン実行
Taskコマンドにより以下の操作が可能であること。

```bash
# 初期セットアップ
task init

# サーバー起動
task default

# クローラー実行
task crawl COMPANY={company} TYPE={type}

# ログ確認
task logs

# テスト実行
task test

# サーバー停止
task stop
```

#### FR-009: 並列処理制御
- Region/List API: 並列数2
- Detail API: 並列数6
- TCP接続プール: 上限100

#### FR-010: URLルーター網羅性と自動ルーティング
- `UrlRouter` は、システムが対応する全22社以上の物件詳細URL（大京、みずほ、大和ハウス、東急投資用・住み替え、小田急、京王、京急、京成、住友林業、アットホームその他等を含む）を正規表現により網羅的に識別し、適切なパーサークラスおよびDBモデルクラスへ動的マッピングすること。
- URLおよび指定・抽出された物件種別（`mansion`, `kodate`, `tochi`, `apartment`）に基づき、未解決ドメイン（No parser resolved）によるスキップやフラグ放置を発生させないこと。

### 2.6 機械学習・価格推定機能

#### FR-015: ベクトル化バルク推論 (Vectorized Bulk Inference)
- クロール後のバルク評価バッチにおいて、1件ずつのHTTP通信や個別モデル推論を行わず、オンメモリ常駐モデルによるバッチ（500〜1,000件単位）ベクトル化推論を実行すること。
- DBアクセスは未評価物件の一括抽出（プリフェッチ）および一括保存（`bulk_create`/`bulk_update`）によりN+1クエリを排除すること。

#### FR-016: 全社網羅学習と特徴量整合性
- 機械学習モデルの再学習時は、登録されている全24社ポータルの実クロールデータを網羅的に学習データセットへ投入し、十分な学習母数を確保すること。
- 学習時（`train.py`）と推論時（`predict.py`）の特徴量定義（`FEATURE_SETS`）を完全に一元化し、未学習特徴量の推論時ゼロ埋めや列ズレを根絶すること。

#### FR-017: 対数変換バイアス補正および動的最適アンサンブル
- 平米単価の対数変換回帰におけるイェンセンの不等式による過小評価を防ぐため、残差スミアリング補正（Duan's Smearing Estimator）を適用すること。
- LightGBM、XGBoost、CatBoost、RandomForest のアンサンブル予測比率は、交差検証時のOut-Of-Fold予測誤差（MAPE）を最小化する最適重みを自動算出し動的に適用すること。

### 2.7 経済的価値創出評価・外れ値除去要件（Economic Value Capacity & Anomaly Elimination）

#### FR-018: 経済的価値創出アンカー（Imputed Economic Rent Capitalization）
- 単なる売出価格の模倣ではなく、「物件が生み出す経済的価値（年間想定純賃料 ÷ 期待利回り）」を理論的アンカー（`income_approach_value`）としてすべての物件種別（マンション・戸建て・土地・アパート）で算出し、中心値からの差分が「純粋な価格と価値の歪み（真の割安・割高）」を表す状態を確立すること。

#### FR-019: 潜在容積延床面積・規模非線形補正（Potential Volume Floor Area & Scale Factor）
- 土地および建物の価値評価において、容積率（FAR）から導出される「法的に建設可能な最大延床面積（`potential_floor_area = tochi_area * FAR`）」を主要指標とし、超都心商業地の収益創出力を正当に評価すること。また、1,000㎡超の大規模原野・山林に対しては平米単価の非線形規模減退（`scale_discount`）を適用すること。

#### FR-020: 権利制約・再建築不可減価（Economic Rights & Rebuild Restriction Penalties）
- 借地権・地上権（権利比率0.55〜0.65）、再建築不可（0.45）、心理的瑕疵・告知事項（0.70）など、将来キャッシュフローや再有効使用を著しく阻害する法的・経済的制約を明示的な減価係数として反映すること。

#### FR-021: 誤分類・パース外れ値防御（Data Anomaly & Misclassification Guards）
- 敷地権のない1K投資用区分所有が戸建てテーブルに混入した場合、自動的に区分マンション評価へリルートすること。また、価格値が面積カラムへ混入するパース異常（マンション面積500㎡超等）を上限キャップし、築年数欠損（`builtYear=None`）に対して適正な築年数をインピュートすること。

### 2.8 CI/CD 自動コードレビュー・マージブロック要件（CodeRabbit Review & Merge Gate）

#### FR-022: CodeRabbit 自動コードレビューの PR 実行
- 各 Pull Request（`master` および `production` 宛て）の**初回オープン時のみ**、CodeRabbit による AI 自動コードレビューを自動実行すること。
- 同一 PR への後続 push（synchronize / コード追加）では自動再レビューを行わないこと（`auto_incremental_review: false`）。追加レビューが必要な場合は手動で `@coderabbitai review` を実行可能とする。
- レビュー言語は日本語（`ja-JP`）とし、プロファイルは実用的な欠陥・設計・セキュリティに注力する `chill` を適用すること（`assertive` は指摘量増加によるマージゲート阻害リスクが高いため採用しない）。
- プロジェクト固有の設計原則（SDD/TDD、物件種別別 Base パーサー階層、1物件1AIリクエスト原則等）を指示（`tone_instructions`）に含め、潜在バグ・型不整合・境界値・性能・セキュリティに加え、長期保守性・スケーラビリティを優先した指摘を行うこと。
- パス別にレビュー観点を固定すること。`.coderabbit.yaml` の `reviews.path_instructions` に、少なくともパーサー（`src/crawler/package/parser/**`）、テスト（`src/crawler/tests/**`）、運用スクリプト（`src/crawler/scripts/**`）向けの指示を定義すること。
- レビュー対象から仕様・ドキュメントを除外すること。`.coderabbit.yaml` の `reviews.path_filters` に `!docs/**` および `!**/*.md` を定義し、`docs/` 配下およびリポジトリ内の Markdown ファイルを CodeRabbit のレビュー対象外とすること。
- 静的解析ツール（`ast-grep`, `ruff`, `shellcheck`）と連携し、文法・型・構文エラーをレビューと一体で指摘すること。Markdown はレビュー対象外のため `markdownlint` は無効とすること。

#### FR-023: 未解決レビューコメントおよび未完了チェックボックスによるマージブロック強制
- CodeRabbit（および人間レビュアー）が PR に投稿したすべてのレビューコメント（インライン指摘・ディスカッションスレッド）に対して、開発者がコード修正や返答を行い「解決（Resolve conversation）」しない限り、ブランチ保護ルール（`required_conversation_resolution: true`）および CI レビューゲート（`review-gate.yml`）により、`master` および `production` へのマージを物理的・論理的にブロックすること。
- PR 本文、全レビュー本文（CodeRabbit含む）、全レビューコメント、全 PR コメント内に未チェックのチェックボックス（`- [ ]`）が 1 件でも残存している場合、CI レビューゲート（`review-gate.yml`）によりマージを物理的にブロックすること。
- CodeRabbit 自身の設定（`request_changes_workflow: true`）により、改善を要する指摘が存在する場合は PR レビューステータスを `Changes Requested` とし、全スレッド解決時に自動で `Approved` に遷移させること。また、`Changes Requested` の状態、またはレビュー実行中の状態での早期マージを防止・ブロックすること。
- **待機と確定失敗の分離（Review Gate）**: CodeRabbit レビュー未完了、または必須セキュリティスキャン未開始／実行中は、必須ステータス `Verify All Review Conversations Resolved` を **failure にせず pending（待機）** とし、マージのみブロックすること。未解決スレッド・未完了チェックボックス・`CHANGES_REQUESTED`・スキャン failure・未解消 Code Scanning アラートなど **確定違反のみ failure** とすること。必須ステータスの報告経路は PR HEAD に対する単一 context に一本化し、同名のジョブ自動チェックと二重報告してはならない。

---

## 3. 非機能要件

### 3.1 性能要件

#### NFR-001: レスポンス時間
- 各APIエンドポイントは即座にHTTP 200を返却すること（Fire-and-Forget方式）
- タイムアウト設定: 3.0秒

#### NFR-002: スループット
- 詳細ページ取得: 同時6物件まで並列処理
- 一覧ページ取得: 同時2ページまで並列処理

### 3.2 可用性要件

#### NFR-003: エラーハンドリング
- ネットワークエラー時: 10秒待機後に1回リトライ
- DB接続エラー時: 30秒待機後に再試行
- タイムアウト: 成功とみなして処理継続
- CDN/WAF TLS互換性（Akamai/Cloudflare対策）: `ApiAsyncProcBase` の SSL コンテキストに `ssl.OP_NO_TICKET` を付与し、TLS Session Ticket 由来の 403 Forbidden ボット遮断を防止すること。
- 和暦・西暦統一変換および階数パース: `converter.parse_chikunengetsu` は西暦・和暦双方を変換可能とし、パーサーは複合表記（完成時期（築年月）や構造・階数）から階数・築年月を欠損なく抽出すること。


#### NFR-004: ログ出力・構造化ロギング要件
- **Google Cloud Logging 構造化ログ（JSON）対応**:
  - GCP実行環境（Cloud Run Jobs/Services、Docker、`LOG_FORMAT=json`、`IS_CLOUD=true`）では、標準出力に Google Cloud Logging 準拠の 1行JSON を出力すること。
  - Cloud Logging が認識する標準フィールド（`severity`, `message`, `timestamp`, `logging.googleapis.com/sourceLocation`）を漏れなく含めること。
  - ローカル開発環境では人間が視認しやすいコンソール形式を出力すること。
- **ログレベルの適正化（過剰ノイズの抑制）**:
  - `DEBUG`: 単一物件ごとのローカルルーティング、ミドルウェアHTTPリクエスト/レスポンス、保存前後の詳細ステータス、パーサー詳細ステップなど高頻度ログ。
  - `INFO`: パイプライン開始/完了、クロールジョブサマリー（件数・所要時間）、ML学習完了、Slack通知サマリーなどシステム状態の変化。
  - `WARNING`: リトライ可能な一時的エラー、HTTP 429レートリミット、再接続待機。
  - `ERROR`: パース失敗、保存失敗、例外発生。`exc_info=True` を伴い単一の構造化JSONログに集約して出力すること（重複出力の禁止）。
  - `CRITICAL`: パイプライン停止、DB完全接続不能、Slack通知全件不達などの致命的障害。
- **文字コード UTF-8 保証（文字化け根絶）**:
  - 標準入出力および子プロセス間通信パイプで UTF-8 エンコーディングを明示し、日本語物件名やログの文字化け（`?` 置換）を完全に排除すること。
- **物件公開終了（404/掲載終了）の例外分離**:
  - 物件終了時、サイト仕様によるトップページリダイレクト（例: リアリエ終了時のパナソニックホームズTOP）、および巡回・取得時の中間認証・不在画面（例: アットホーム認証中画面）を検知した場合は `ListingEndedException` をスローし、`INFO`/`DEBUG` として正常スキップおよび掲載終了ステータス反映を行うこと（エラー扱い・アラート対象としない）。

### 3.3 保守性要件

#### NFR-005: コード構造
- 各社ごとに独立したパーサークラスを持つこと
- 共通処理は基底クラス（`ApiAsyncProcBase`）に集約すること
- サイト構造変更時は該当パーサーのみ修正すること

#### NFR-006: テスト
- 各パーサーに対してユニットテストを実装すること
- pytestによる自動テストが実行可能であること

#### NFR-010: CIパイプライン並列化・高速化・差分スキップ要件
- GitHub Actions CIの実行時間を短縮するため、テストおよびビルド処理を並列化・高速化し、不要なジョブを自動スキップすること
- **テストマルチプロセス並列化**: `pytest-xdist` を導入し、CIランナーのマルチコアCPUを活用してテストを並列分散実行すること
- **ジョブマトリクス並列化**: 単体テスト（`unit`）、統合テスト（`integration`）、機械学習・画像テスト（`ml`）を独立したマトリクスジョブとして並列実行すること
- **Dockerレイヤーキャッシュ**: GitHub Actions Cache（BuildKit `type=gha`）を導入し、同一依存関係におけるDockerイメージビルドを高速化（キャッシュヒット時20秒以内）すること
- **変更差分による自動スキップ (Path Filtering)**: `dorny/paths-filter` を導入し、`docs/**`, `*.md` のみの変更時はテスト・Dockerビルドを完全スキップ（即時Pass）、`terraform/**` のみの変更時はアプリテストをスキップして Terraform Plan のみ実行すること
- **SonarCloud 別系統・先行化**: SonarCloud スキャンを別系統として先行起動し、外部ライブ到達テストを除外したモック中心のカバレッジ計測により所要時間を短縮すること
- **Production PR 完全並列化**: `master` ➔ `production` へのリリースPRにおいて、ゲートチェック、Terraform Plan、テスト、セキュリティスキャンを待ち時間ゼロで完全同時並行実行すること

#### NFR-011: レビュー品質ゲートおよび未解決コメント防止要件
- コードレビューにおける指摘事項（潜在バグ・型不整合・規約違反・セキュリティリスク）の放置をゼロにし、高品質なコードベースを維持すること。
- 未解決のスレッド（Unresolved threads）が存在する場合、GitHub UI および CI 双方で明確にマージ不能状態を表示し、修正箇所のファイル名および行番号を開発者に迅速にフィードバックすること。
- **CodeRabbit完了後の自律再評価 ＆ 永久pending防止**: CodeRabbit の commit status 完了後に Review Gate が再実行されない問題を防止するため、後続ワークフロー（Parser Tests, SonarCloud Analysis 等）の完了（`workflow_run`）をトリガーとし、最新のレビュー結果およびステータスを確実に再評価・反映すること。

#### NFR-022: CI/CD高速化・Dockerキャッシュ最適化・重複テスト排除要件 (CI Speedup & Deduplication)
- **Dockerfile レイヤーキャッシュ最適化**: `playwright install --with-deps chromium` をソースコードコピー（`COPY src/`）の直前に配置することを厳禁とし、Poetry依存インストール直後に配置すること。ソースコード変更時にブラウザ・OSライブラリの再DL・再インストールを発生させず、Dockerイメージビルドを5秒以内に完了させること。
- **重複テスト実行の排除**: `test.yml` と `sonar.yml` で同一テストを二重実行することを廃止し、テスト実行時のカバレッジ成果物（`coverage.xml`）を共有して SonarCloud スキャンを1〜2分以内に完了させること。
- **不要なDB起動のスキップ**: 実DBを必要としない単体テスト（`Unit Tests`）および AST 変異テスト（`PR Mutation Tests`）において、MySQL コンテナ起動およびマイグレーション処理をスキップし、ジョブ起動オーバーヘッドを削減すること。
- **ローカル事前チェック（シフトレフト）**: プッシュ前に手元で静的解析・単体テスト・ミューテーションスコアを一括検証するコマンド（`task ci:precheck`）を提供し、リモートCIでの失敗往復手戻りを撲滅すること。

#### NFR-012: SonarCloud事前検証ローカルガードレール要件 (Local Sonar Guardrail & Pre-Push Enforcement)
- **課題解消**: PR作成後にCI（SonarCloud）でCognitive Complexity（`python:S3776`）超過や危険正規表現（`python:S8786`）によるチェック失敗・手戻りが発生するサイクルを根絶すること。
- **高速ローカル検証 (0.5秒以内)**: Git差分（または指定ファイル）に対してPython ASTを用いた静的解析をミリ秒単位で実行し、Cognitive Complexity > 15（S3776準拠）および危険正規表現パターン（S8786準拠のReDoSリスク）を即座に検知・レポートすること。
- **プッシュ前自動ブロック**: ローカルGitフック（`.githooks/pre-push`）およびTaskコマンド（`task sonar-check`）に組み込み、違反コードが存在する場合はリモートへの `git push` を自動拒否（ブロック）すること。
- **IDEリアルタイム検知**: VSCode拡張機能「SonarLint」によるエディタ上リアルタイム検知設定およびコーディングパターン規約（ガード節、1抽出1関数、安全な正規表現等）を整備すること。

#### NFR-013: GitHub Issue アクセプタンスクライテリアPR制限ゲート要件 (Acceptance Criteria PR Gate)
- **受入基準全件充足の義務化**: Pull Request を提出・マージする際は、紐付けられた GitHub Issue のアクセプタンスクライテリア（受入基準チェックボックス: `- [ ]`）がすべて検証・充足され、チェック済み（`- [x]`）でなければならない。
- **CIマージブロック**: GitHub Actions（`.github/workflows/issue-gate.yml`）により、PRに紐づく Issue を取得し、未チェックの受入基準（`- [ ]`）が1件でも残存している場合は PR の CI を FAIL とし、マージを物理的にブロックすること。
- **受入基準未定義の防止**: Issue本文にチェックボックスが1件も定義されていない場合も、受入基準未策定としてマージ不可とすること。
- **ローカル事前検証 & PR作成ガード**: ローカルCLI（`check_issue_criteria.py`）およびTaskコマンド（`task pr-check`, `task pr-create`）により、受入基準の充足状態をローカルで即座に確認でき、未達時のPR作成を未然に防止すること。

#### NFR-021: 外部API・リモート検査の有限時間タイムアウト保証要件 (External API Finite Timeout)
- **無限待機（ハング）の根絶**: SonarCloud や外部サービスのリモート API 問い合わせ、curl コマンド等を実行する際、タイムアウト未指定による無限待機（ハング）およびバックグラウンドプロセスの実行放置を完全に防止すること。
- **厳格な有限時間タイムアウト**: リモート API コールは必ず有限時間（デフォルト10秒等、最大でも設定された秒数以内）でタイムアウトし、ネットワーク遅延や応答不達時にも安全にプロセスが終了すること。
- **適用範囲**: 本要件は SonarCloud に限定されず、**クローラーを含むすべての外部リモート API 通信・curl コマンド実行**に適用される。各外部 API 呼び出しは有限時間内に完了することを義務付ける（NFR-003 と連携：タイムアウト後もクローラー処理自体は継続する）。
- **専用検証スクリプトの提供**: SonarCloud Quality Gate 状態や未解消課題の確認は専用のタイムアウト保証スクリプト（`check_sonar_remote.py`）を介して実行し、PR番号やブランチ名指定で安全に結果を取得できること。`--timeout` オプションの最大値は 10 秒とし、超過値はスクリプトが CLI 入力エラーとして拒否すること。

#### NFR-023: 機械学習パイプライン性能・メモリ効率化要件 (ML Pipeline Throughput & Memory Efficiency, Epic #710)
- **バルク評価スループット**: 500〜1,000 件単位のベクトル化推論およびジェネレータストリーミングにより、未評価物件のバルク評価スループットを **300件/秒以上** に維持すること。
- **学習・推論ピークメモリ上限**:
  - 学習時（`train.py` / `package.ml.training`）の常駐ピーク RSS を **1.5GB 未満** に制限すること（ID 先行サンプリング＋チャンク取得による全件 ORM 展開防止）。
  - 推論・バルク評価時（`run_bulk_ml_evaluation.py` / `package.ml.evaluation`）の常駐ピーク RSS を **1.0GB 未満** に制限すること（Django モデルを排除したスロット化軽量 dataclass キャッシュ＋float32 化）。
- **特徴量生成クエリの定数化**: 特徴量生成時の参照マスタ取得（自治体・地価・駅・ハザード・用途地域・マクロ経済）は事前一括キャッシュにより行い、1物件あたりの DB クエリ数を **O(1)（0クエリ）** に抑制すること。
- **一次・二次推論の共通化**: 一次理論価格および二次精密理論価格を算出する経路（`predict_both_stages`）において、共通特徴量生成（`build_features_batch`）を 1 回のみ実行し、計算コストおよび一時メモリを半減させること。


### 3.4 拡張性要件

#### NFR-007: 新規サイト追加
- 新規不動産会社の追加が容易であること
- パーサークラスとモデルクラスの追加のみで対応可能であること

#### NFR-008: サーバーレス対応
- Google Cloud Functions等のサーバーレス環境で実行可能な設計であること
- Fire-and-Forget方式により、各ステップが独立して実行可能であること

### 3.5 セキュリティ要件

#### NFR-009: アクセス制御
- 対象サイトへの過度なアクセスを避けるため、並列数を制限すること
- User-Agentヘッダーを適切に設定すること

---

## 4. 技術要件

### 4.1 開発環境

#### TR-001: プログラミング言語
- Python 3.10

#### TR-002: 主要ライブラリ
- **HTTP通信**: aiohttp（非同期HTTPクライアント）
- **HTML解析**: BeautifulSoup4 + lxml
- **データベース**: Django ORM + mysqlclient
- **テスト**: pytest

#### TR-003: インフラ
- **コンテナ**: Docker / Docker Compose
- **データベース**: MySQL 8.0
- **タスクランナー**: Task (Taskfile)

### 4.2 実行環境

#### TR-004: システム要件
- Docker Desktop がインストールされていること
- Task コマンドがインストールされていること
- 8000番ポート（アプリケーション）が利用可能であること
- 3306番ポート（MySQL）が利用可能であること

#### TR-005: リソース要件
- メモリ: 最低2GB推奨
- ディスク: 最低5GB推奨（データベース容量含む）

---

## 5. 制約事項

### 5.1 技術的制約

#### C-001: JavaScript非対応
- JavaScriptレンダリングが必要なサイトには対応しない
- 静的HTMLのみを対象とする

#### C-002: 認証非対応
- ログインが必要なサイトには対応しない
- 公開されている物件情報のみを対象とする

### 5.2 運用上の制約

#### C-003: 実行頻度
- 対象サイトへの負荷を考慮し、過度な頻度での実行は避けること
- 推奨実行頻度: 1日1回程度

#### C-004: データ保持
- 収集したデータの著作権は各不動産会社に帰属する
- データの二次利用・再配布は行わないこと

---

## 6. 前提条件

### 6.1 対象サイトの前提

#### P-001: HTML構造の安定性
- 対象サイトのHTML構造が頻繁に変更されないこと
- 変更時はパーサーの修正が必要

#### P-002: アクセス制限
- 対象サイトがクローリングを明示的に禁止していないこと
- robots.txtに準拠すること

### 6.2 実行環境の前提

#### P-003: ネットワーク接続
- インターネットへの安定した接続が確保されていること
- ファイアウォール等でHTTP/HTTPS通信が制限されていないこと

---

## 7. 用語定義

| 用語 | 定義 |
|------|------|
| Fire-and-Forget | 処理完了を待たずに即座にレスポンスを返す非同期処理方式 |
| Dual Storage Pattern | 同一データを文字列と数値の両方で保持するデータ設計パターン |
| Transportation Fields | 最大5路線の交通情報を保持するフィールド群 |
| Computed Fields | パース時に計算される派生フィールド（旧耐震判定、平米単価等） |
| 厳格化フィールド | `null=False`で定義され、欠損時にレコード保存をスキップするフィールド |

---


## 8. 参照ドキュメント

- [投資用不動産 種別調査](investment_property_types.md): 各サイトの投資用物件種別に関する詳細調査
- [Sumifuクローリング報告書](sumifu_crawling_report.md): 住友不動産販売のクローリング状況レポート
- [デプロイ時イメージ管理要件定義書](deploy_image_lifecycle_requirements.md): 本番デプロイ時のイメージ孤立防止・プルーニング順序要件 (Issue #593)
- [MySQL認証プラグイン移行要件定義書](mysql_auth_plugin_migration_requirements.md): caching_sha2_password 移行および TLS 接続要件 (Issue #572)
- [クローラー仕様書](../1_architecture/basic_design_master.md): アーキテクチャ、処理フロー詳細

- [データベース定義書](../1_architecture/detailed_design_master.md): テーブル・カラム定義
- [API構造](../internal_design/api_structure.md): エンドポイント構造、Fire-and-Forget実装
- [開発者ガイド](../implementation/developer_guide_master.md): 環境構築、デバッグ方法
- [サイト構造ドキュメント](site_structures/): 各社のサイト構造詳細

---

**作成日**: 2026年1月17日  
**バージョン**: 1.0 (ラフ版)  
**ステータス**: Draft

---

#### FR-012: 全パーサー一覧ページ価格抽出による差分スキップ完全化要件 (Issue #608)
既存クローリング済み物件の不要な詳細ページ通信を排除し、処理を大幅に高速化するため、以下の要件を満たすこと。
1. **全パーサー一覧抽出での価格抽出統合**:
   - すべてのパーサーの一覧抽出インターフェース（`parsePropertyListPage` 等）において、詳細URLのみではなく、一覧カードに表示されている価格情報を抽出し、`ListItem(url=..., price=...)` または `(url, price)` として生成・返却すること。
2. **価格未変動物件の詳細フェッチ完全スキップ**:
   - `filter_differential_items` において、一覧から取得した価格とデータベース保存済み価格（`record["price"]`）を比較し、価格が一致し有効期限（TTL）内の物件は詳細ページアクセスを完全にスキップ（HTTP/Playwrightリクエスト 0件）すること。
3. **アクティブ確認日付（updateDateTime）の一括更新**:
   - 詳細アクセスをスキップした物件は、掲載継続中（アクティブ）の事実を裏付けるため、`updateDateTime` を現在日時に一括バッチ更新（`_batch_update_cached`）すること。
  - 物件終了時は `ListingEndedException` をスローし、`INFO`/`DEBUG` として正常スキップすること（エラー扱いしない）。

---

#### FR-PICKUP-2653: 4大投資家ペルソナ・マルチトラック日次目玉ピックアップ基盤要件 (Issue #2653)
不動産投資家の最大ボリュームゾーン（複数戦略ペルソナ）に対応するため、従来の「市場予測価格比の資産割安」単一ピックアップを **4大戦略トラックのマルチトラック・ピックアップ基盤** へ拡張し、以下の要件を満たすこと。

1. **4大ボリュームゾーン戦略トラックの定義と並列評価**:
   - **`asset_bargain`（💎 資産割安）**: 現行の市場予測価格比 `min_discount_pct` 以上割安（かつ異常値安全弁・積算/DCF倍率上限内）を満たす物件。従来のカテゴリ別 Stage 1 / Stage 2 クォータを維持すること。
   - **`high_cf`（💰 高CF・高利回り）**: 投資用物件（`invest_apartment` / `invest_kodate`）を対象とし、「期待実質利回り下限（一棟アパート既定 `7.5%`・投資戸建既定 `9.0%`）かつ `dscr >= 1.30` かつ `cash_flow > 0`」または「DCF理論価格が売出価格を `min_dcf_discount_pct`（既定 `15.0%`）以上上回る」物件を選抜すること。過疎地・駅徒歩超過・法的瑕疵に加え、サブリース（`is_sublease`）・心理的瑕疵（`is_psychological_defect`）・非現実的な異常利回り（既定 `35.0%` 超）を除外すること。
   - **`sekisan_over`（🏦 積算オーバー）**: 区分マンションを除く物件（一棟・戸建・土地）を対象とし、推定積算比率 `sekisan_ratio >= min_sekisan_ratio_pct`（既定 `100.0%`）かつ積算倍率安全弁内の物件を選抜すること。再建築不可・借地権・擁壁・市街化調整区域に加え、旗竿地（`plot_shape_type == 'flagpole'`）を除外できること。
   - **`price_drop`（📉 値下げ・指値チャンス）**: `PropertyPriceHistory` 上で「値下げ回数 `>= min_price_drop_count`（既定 `2` 回）」または「直近値下げ率 `>= min_latest_drop_pct`（既定 `5.0%`）」または「直近値下げ額 `>= min_latest_drop_man`（既定 `200` 万円）」のいずれかを満たし、かつ重大リスク（再建築不可・調整区域・借地権・危険擁壁・心理的瑕疵）がなく、仮指値（既定 `-10.0%`）適用時に「市場予測価格比で準合格割安（既定 `10.0%` 以上）」または「`dscr >= 1.20` かつ期待実質利回り `>= 6.5%`」を満たす物件を選抜すること。
2. **DB 候補抽出の単一割安バイアス解除**:
   - `_build_candidate_exclude_q` / `_fetch_recommendation_candidates` において、新規トラック（`high_cf` / `sekisan_over` / `price_drop`）のいずれかが有効な場合は、`is_first_stage_passed=False`（資産割安未達）の物件であっても `first_stage_predicted_price > 0` 等の有効評価レコードであれば候補母集団に含めること。
3. **重複統合（マルチバッジ）と独立クォータによるコスト制御**:
   - 1物件が複数トラックに同時該当した場合、AI 多面鑑定・Slack 送信は 1 回のみ実行し、`pickup_tracks`（JSON配列）に全該当トラック、`primary_pickup_track` に最優先トラックを保存すること。
   - `recommendation_filter_config.py` に `tracks` セクションを後方互換で追加し、トラック別の有効/無効・Stage 1 / Stage 2 クォータ（新規3トラックは既定 Stage 1: 20件 / Stage 2: 2件/日）・固有閾値を Cloud SQL で動的管理・フォーム自動生成スキーマ提供できること。
4. **Viewer リードモデル同期・API・Swagger 契約同期**:
   - `PropertyEvaluation` および `ViewerPropertyIndex` に `pickup_tracks` / `primary_pickup_track` を追加し、過去配信済み（`is_slack_notified=True` かつ `pickup_tracks` 空）は `["asset_bargain"]` へ後方互換フォールバックすること。
   - `GET /api/viewer/properties` に `pickup_track` クエリ絞り込みおよびアイテム内 `pickupTracks` / `primaryPickupTrack` / `isSlackNotified` を追加し、`generate_swagger_spec.py` および `docs/api/openapi.yaml` を同期すること（トラック別件数はフロントエンド側でページ内集計するため、未使用の `summary.pickupTrackCounts` 全件集計は Issue #2665 で廃止）。
5. **サイト用ピックアップ（上限なし・絶対ライン × 相対上位 $P\%$）と Slack 配信枠の 2 層分離 ＆ ゼロ `COUNT(*)` 高速検索 (Issue #2696, #2732)**:
   - サイト（EstateScope）のピックアップ掲載には件数上限を設けず、各トラックの `site_top_percentile`（既定 `5.0%`、範囲 `0.5%`〜`50.0%`）に基づき、**「絶対品質ライン（共通リスク除外＋トラック最低基準）AND トラック内上位 $P\%$」** を満たす全公開アクティブ物件へ `pickup_tracks` / `primary_pickup_track` および Boolean フラグ `is_site_pickup` を付与すること（`package/ml/site_pickup_selector.py`）。
   - Slack プッシュ通知は引き続き各トラックの Stage 1 / Stage 2 枠上限で最上位物件のみ AI 多面鑑定＋通知を行い、Viewer API（`ViewerActiveProperty`）は `is_site_pickup=True` の単純等価条件＋複合インデックス `vap_daily_picks_idx` で `Using filesort` なしにサイト用ピックアップ母集団を返却し、`isSlackNotified` フラグで両者を区別できること。
   - `GET /api/viewer/properties` は一覧取得で未使用の巨大 JSON/TEXT 列（`dcf_breakdown_json` 等）を `.defer()` で除外し、さらにリクエストごとの全表 `COUNT(*)` 集計クエリを発行せず（0 回）、取得済みページ配列から軽量 `summary` を算出すること。
