# 内部設計書 (Internal Design)

本システムの内部構造、クラス継承関係、およびデータフローについて設計図を用いて説明します。

## 1. クラス継承図 (Class Diagram)

API通信およびクローリングの中核となるクラス群は、`ApiAsyncProcBase` を頂点とした継承構造を持っています。

```mermaid
classDiagram
    class ApiAsyncProcBase {
        <<Abstract>>
        -parser: ParserBase
        -semaphore: Semaphore
        +main(url)
        #_fetch()
        #_treatPage()*
        #_callApi()*
    }

    class ParseMiddlePageAsyncBase {
        <<Abstract>>
        #_treatPage()
        #_callApi()
        #_getParserFunc()*
    }

    class ParseDetailPageAsyncBase {
        <<Abstract>>
        #_run()
        #_treatPage()
        #_afterRunProc()
    }

    ApiAsyncProcBase <|-- ParseMiddlePageAsyncBase
    ApiAsyncProcBase <|-- ParseDetailPageAsyncBase

    ParseMiddlePageAsyncBase <|-- ParseMitsuiMansionArea
    ParseMiddlePageAsyncBase <|-- ParseMitsuiMansionList
    ParseDetailPageAsyncBase <|-- ParseMitsuiMansionDetail

    class ApiRegistry {
        -registry: dict
        +register(key, class)
        +get(key)
    }

    ApiAsyncProcBase ..> ApiRegistry : uses for local routing
```

---

## 2. API チェーン・データフロー (Sequence Diagram)

`task crawl` コマンド実行から DB 保存までのシーケンスです。

```mermaid
sequenceDiagram
    participant CLI as Task CLI
    participant Srv as API Server (main.py)
    participant Reg as ApiRegistry
    participant Proc as ApiAsyncProcBase
    participant Site as External Web Site
    participant DB as MySQL (Django ORM)

    CLI->>Srv: HTTP POST /api/.../start
    Srv->>Reg: get(path)
    Reg-->>Srv: Class Reference
    Srv->>Proc: main(url)
    
    loop API Chain (Start -> Region -> Area -> List)
        Proc->>Site: HTTP GET (HTML)
        Site-->>Proc: 200 OK
        Proc->>Proc: Parse URLs
        Proc->>Srv: HTTP POST /api/... (Async/Fire-and-Forget)
        Note right of Proc: or Local Routing directly
    end

    rect rgb(240, 240, 240)
    Note over Proc, DB: Detail Stage
    Proc->>Site: HTTP GET (Detail Page)
    Site-->>Proc: 200 OK
    Proc->>Proc: Extract Property Data
    Proc->>DB: item.save()
    end
    
    Proc-->>Srv: 200 finish
```

---

## 3. モデル継承関係 (Data Model Inheritance)

複数の物件種別やサイト間で共通するフィールドを効率的に管理するため、Django の抽象基底クラスを利用しています。

```mermaid
graph TD
    subgraph Django Models
        Base[django.db.models.Model]
        
        subgraph Sumifu
            SBase[SumifuModel<br/>Abstract Base: 69 fields]
            SM[SumifuMansion]
            SK[SumifuKodate]
            ST[SumifuTochi]
            SI[SumifuInvestment]
        end

        subgraph Misawa
            MBase[MisawaCommon<br/>Abstract Base: 21 fields]
            MM[MisawaMansion]
            MK[MisawaKodate]
            MT[MisawaTochi]
            MIN[MisawaInvestment]
        end

        Base --> SBase
        SBase --> SM
        SBase --> SK
        SBase --> ST
        Base --> SI

        Base --> MBase
        MBase --> MM
        MBase --> MK
        MBase --> MT
        MBase --> MIN
    end
```

---

## 4. 重複検知ロジック

本システムでは、物件の重複を `pageUrl` フィールドで識別します。
- **Index**: データベースレベルで `pageUrl` に UNIQUE インデックスまたは一般インデックスを付与。
- **Save Logic**: 既存のURLが見つかった場合、Django ORM の `update_or_create` 相当のロジック、または保存前の存在チェックにより、データの「新規作成」か「更新」かを判別します。

---

## 5. 投資用物件の実装方針 (Investment Property Implementation Strategy)

投資用物件（収益物件）のクローリングおよびデータ保存においては、以下の通り**物件種別ごとの完全分離**を基本方針とします。

### 5.1 背景
投資用物件には以下の3つの主要な種別が存在し、それぞれ扱う属性データが大きく異なります。
1. **一棟マンション (Whole Mansion)**: 満室時想定年収、総戸数、建物構造（RC等）、エレベーター有無など、ビル全体に関わる項目が多い。
2. **一棟アパート (Whole Apartment)**: 一棟マンションに近いが、木造や軽量鉄骨が多く、独自の項目が必要な場合がある。
3. **投資用戸建 (Investment House)**: 通常の居住用戸建に近く、部屋数や間取りが重要だが、利回り情報も付随する。

これらを単一の「投資用全般テーブル」で管理しようとすると、NULL許容フィールドが大量に発生し、データ品質の管理が困難になります。また、将来的なメンテナンスコストも増大します。

### 5.2 アーキテクチャ方針

#### A. クローラークラスの分離
物件種別ごとに専用の `DetailParser` クラス（非同期処理クラス）を作成します。
汎用的なクラスで分岐処理を行うのではなく、明確にクラスを分けることで責務を分離します。

*   `Parse[SiteName]InvestmentMansionDetail`
*   `Parse[SiteName]InvestmentApartmentDetail`
*   `Parse[SiteName]InvestmentHouseDetail`

#### B. データベーステーブルの分離
物件種別ごとに独立したテーブル（Djangoモデル）を作成します。共通項目（価格、所在地、URLなど）は抽象基底クラス (`InvestmentBaseModel`) で定義し、継承させます。

| 物件種別 | テーブル名 (例) | モデルクラス名 (例) | 備考 |
| :--- | :--- | :--- | :--- |
| 一棟マンション | `[site]_investment_mansion` | `[Site]InvestmentMansion` | 建物全体情報中心 |
| 一棟アパート | `[site]_investment_apartment` | `[Site]InvestmentApartment` | 同上 |
| 投資用戸建 | `[site]_investment_house` | `[Site]InvestmentHouse` | 戸建情報＋利回り |

#### C. データフローの変更
ミドルページ（一覧ページ）の解析ロジック (`_treatPage`) において、リンク先の物件種別を判別し、適切な詳細ページ用パーサークラスへルーティングを行います。

**判別方法:**
*   多くのサイトでは一覧ページの各アイテムに「種別」がテキストで記載されています（例：「一棟マンション」「売アパート」）。
*   URL構造に種別が含まれる場合もあります（例: `/mansion/` vs `/apartment/`）。
*   これらを利用して、API Registryから呼び出すべきパーサークラスを動的に決定します。

---

---

## 6. システムアーキテクチャ & 設計方針 (Architecture Principles)

### 6.1 データベース接続コネクションプーリング方針
- 高並列クローリングおよび将来的な Cloud Functions 等のサーバーレス環境移行を見据え、`django-db-connection-pool` による DB コネクションプール管理を採用する。
- 接続上限およびリトライ処理を制御し、`Too many connections (1040)` エラーを未然に防ぐ。

### 6.2 Playwright 利用制限とメモリ並列数独立制御方針
- **Playwright 使用の最小化**: 原則 Playwright は WAF 対策が必須なサイト（Athome等）のみに限定し、その他のサイトでは Playwright を使用せず `aiohttp` 等の軽量HTTP通信に統一する。
- **高メモリジョブと標準ジョブの並列数分離**: `run_all_crawlers.py` で並行処理を行う際は、メモリ消費の大きい Playwright ジョブ上限（`--playwright-parallel`）と標準ジョブ上限（`--parallel` / `--standard-parallel`）を独立して制御する。

### 6.3 クロール処理とMLモデル評価の分離・バルク推論方針 (B案)
- **クローリングとML評価の分離**: クローリング時は同期的ML評価（モデルファイル読込＋推論）を行わず、パースおよびDB保存のみをミリ秒単位で完了させる。
- **バルク推論の実施**: ML 評価はモデルを1回のみメモリロードして一括処理するバルク評価バッチ（`run_bulk_ml_evaluation.py`）または一括評価ステップで処理する。
- **データ検証の非同期並行化とタイムアウト設計**: `validate_data.py` のURL生存確認は `asyncio.Semaphore`（並行度 10〜20）および `asyncio.gather` による非同期並行バッチで処理し、直列HTTP待機によるタイムアウトを防止する。また、大量データ蓄積時や定期パイプライン実行時にURL生存確認をスキップする実行パラメータ（`--skip-url-check` / 環境変数 `VALIDATE_DATA_SKIP_URL_CHECK=true`）を提供する。`realestate-ml-pipeline-prod` のタイムアウトは 3,600秒（1時間）とし、Cloud SQL バックアップ（22:00 UTC）前に確実に完遂する。

### 6.4 ユーザー指示の設計方針自動ドキュメント保持原則
- ユーザーから指示された設計方針・システム構成ルール・パフォーマンス制約は、単なる一回限りの対応で終わらせず、必ず [AGENTS.md](file:///.agents/AGENTS.md) および `docs/` 配下の仕様・運用ドキュメントに記載・更新して恒久的に保持する。

### 6.5 物件種別別 Base パーサー階層設計原則
- **階層型パーサーアーキテクチャ**: `ParserBase` 直下に、物件種別ごとの Base パーサークラス（`MansionParserBase`, `KodateParserBase`, `TochiParserBase`, `InvestmentParserBase` 等）を階層的に配置する。
- **全抽象メソッド化**: `ParserBase` には全種別共通項目（`_parsePropertyName`, `_parsePriceStr`, `_parsePrice`, `_parseAddress`, `_parseTransport1` 等）の `@abstractmethod` を定義し、種別特有のパース項目は各種別 Base クラスで `@abstractmethod` として定義する。
- **派生パーサーの完全継承強制**: 各社のパーサークラスは対応する種別別 Base クラスを継承し、未実装の抽象メソッドが存在しないよう厳格に保証する。

### 6.6 ライブ到達・全フィールド動的統合テスト設計原則
- **動的詳細URL抽出**: 各不動産サイトのスタート/一覧URLから最新アクティブ物件の詳細URLを自動抽出する。
- **全定義フィールド検証**: 単一物件パース後、そのモデルで定義された全取得対象フィールド（価格・住所・面積・間取り・構造・築年・交通・建蔽率・容積率等）を取り出し、パース漏れ（意図しない `None` や空文字列）が発生していないかを包括アサーションする。

### 6.6.1 全ジョブクローリング保証テスト設計 (Crawl Guarantee Matrix)
- **SSOT モジュール**: `package.utils.crawl_jobs.CRAWL_JOBS` を本番一括巡回とテストの共通定義とする。`run_all_crawlers.py` はこれを import して利用する。
- **カタログ解決**: `package.utils.crawl_job_catalog` が各ジョブの Start API クラス・シードURL・パーサーを実行時解決する。シード優先順位は `urlList` ➔ `SEED_URL` ➔ ルート関数リテラル / `get_start_url()`。
- **スモークエンジン**: `package.utils.crawl_smoke_engine` が本番パーサー経路で BFS し、詳細URL収集 → 詳細パース → `EXPECTED_SPEC_FIELDS_BY_TYPE` 検証 → `item.save` による DB 永続化確認を行う。独自セレクタによる ad-hoc 抽出は禁止。壁時計 ≤300秒のため会社別バジェットと Playwright 会社間直列＋静的オーバーラップを適用する。
- **ページング検証**: 一覧取得後に `parseNextPage` を呼び、次URLがあれば取得して `SmokeResult.pages_fetched >= 2`。次URL無しは `paging_exhausted=True`。`paging_ok = (pages_fetched >= 2) or paging_exhausted`。
- **種別判定検証**: 成功パース後に `PropertyTypeDetector.detect(use_ai=False)` と `expected_detector_type(job, parser)` を照合。不一致は `SkipPropertyException`。`SmokeResult.property_type_ok` をテストで必須アサート。タイトルベースの土地判定キーワード（`TOCHI_KEYWORDS`）には `"売土地"`, `"売り土地"`, `"建築条件付土地"`, `"売地"`, `"住宅用地"` を含め、本文中の数値利回りノイズによる `apartment` 誤スイッチを防止する（Issue #2061）。
- **実行環境別並列プラン (`package.utils.live_parallel`)**:
  - `detect_live_parallel_mode()`: `CRAWL_LIVE_PARALLEL_MODE` 明示値、なければ `GITHUB_ACTIONS`/`CI` → `ci`、それ以外 → `local`。
  - `build_live_parallel_plan()`: 選択ジョブを静的バケット（Playwright 以外）と PW 会社バケット（mizuho → sekisui → athome、各 `-n 0`）に分割。
  - ローカル: 静的 `-n` = `CRAWL_LIVE_XDIST_LOCAL`（既定 `4`）、PW 各社 `-n 0`。
  - CI: 静的 `-n` = `CRAWL_LIVE_XDIST_CI`（既定 `auto`）、PW 各社 `-n 0`。
  - 分割選択: `CRAWL_LIVE_STATIC_SHARD=k/n` で静的ジョブをラウンドロビン分配、`CRAWL_LIVE_BUCKETS` でバケットラベルを選択（不正値は `ValueError`）。CI は 4 マトリクスジョブで利用（[ci_cd_optimization_design.md](ci_cd_optimization_design.md) §3）。
  - 実行器: `scripts/ops/run_live_crawl_guarantee.py` が静的 ∥ (mizuho → (sekisui ∥ athome)) で起動（壁 ≈ max(static, mizuho + max(sekisui, athome))）。スコープ指定（`CRAWL_GUARANTEE_SITES` 等）時は該当ジョブのみでプラン再構成。
- **命名規約強制**: Start API クラス名は `Parse{Company}{Type}StartAsync` に統一する（例: 京急戸建は `ParseKeikyuKodateStartAsync`）。規約逸脱はカタログ解決テストで FAIL。
- **テスト配置**:
  - オフライン: `tests/unit/test_crawl_job_catalog_sync.py`, `tests/unit/test_live_parallel.py`
  - ライブ: `tests/integration/test_live_crawl_guarantee.py`（`@pytest.mark.live`）


### 6.7 クローラー優先順位制御設計原則 (Smallest-Site-First)
- `run_all_crawlers.py` の実行リスト構成において、処理データ量の少ない小規模サイト・ハウスメーカー系・電鉄系サイトを先頭に配置する。
- 処理時間が長くなりがちな大手ポータル（Homes, Athome）および大手仲介を後半に割り当てることで、パイプライン中断時でも収集済みサイト数を最大化する。

### 6.8 連続タイムアウト Fast-Fail ＆ サーキットブレイカー設計原則
- 同一サイトに対するリクエストで連続 3 回以上のタイムアウト/通信不能が発生した場合、ジョブ実行エンジンが状態異常を検出して当該サイトの処理を即時 Abort（中断）する。
- リトライの無限ループや後続処理の完全停止（ハングアップ）を防止する。

### 6.9 クローラー安全上限フェイルセーフ設計 (Issue #643)
- `ParserBase` の安全上限プロパティについて、通常の巡回規模で絶対に誤検知・途中終了しないよう以下の通り適正化する。
  - `MAX_PAGES_PER_JOB`: 既定値 `2000`（環境変数 `MAX_PAGES_PER_JOB` でオーバーライド可能）
  - `MAX_PROPERTIES_PER_JOB`: 既定値 `50000`（環境変数 `MAX_PROPERTIES_PER_JOB` でオーバーライド可能）
- 環境変数のパース時は、正の整数値であればそれを採用し、不正値・0以下の場合は既定値へ安全にフォールバックする。

### 6.8.1 DB/ProxySQL 死活監視連動クローラー即時停止設計 (Issue #518)
- `run_all_crawlers.py` のジョブ実行ループ内で `DbLivenessMonitor` が DB 接続先（Django `connection.settings_dict` の `HOST`/`PORT`、未設定時は環境変数 `DB_HOST`/`DB_PORT`。本番は ProxySQL `10.0.0.10:6033`）へ `socket.create_connection` による疎通確認を行う。
  - 監視間隔: `DB_HEALTH_CHECK_INTERVAL_SEC`（既定 15 秒）、ソケットタイムアウト: 3 秒（有限タイムアウト保証）。
  - 判定閾値: `DB_HEALTH_MAX_CONSECUTIVE_FAILURES`（既定 3 回）連続失敗で DB 応答喪失と判定。1 回でも成功すれば連続失敗カウンタをリセットする。
  - ループ内 DB 処理（取得件数集計等）が DB 不通時に OS 既定の TCP 接続待ち（約 130 秒）でブロックし監視が遅延しないよう、起動直後の最初の DB アクセス（`CrawlerTaskExecution` 登録）より前に `bound_db_connect_timeout()` で当該プロセスの MySQL 接続 `OPTIONS.connect_timeout` を 10 秒（`DB_CONNECT_TIMEOUT_SEC`）、`read_timeout`/`write_timeout` を 120 秒（`DB_QUERY_TIMEOUT_SEC`、正常な件数集計を誤って打ち切らない余裕値）に設定する（明示設定がある場合はそれを優先。ただし各値が正の整数秒でない場合（0 以下・bool・小数・文字列・None 等）は接続前に `ValueError` で拒否し、無期限待機につながる設定を許さない）。設定ロジックと定数は親プロセス `run_pipeline.py` と共有するため、import 時の副作用を持たない `package/utils/db_timeouts.py` の `bound_mysql_timeouts(settings_dict)` に集約し、`bound_db_connect_timeout()` はこれに委譲する。
  - 疎通判定は認証付きクエリではなく TCP 接続で行う。ProxySQL はバックエンド接続上限到達時に要求をキュー待ちさせるため、クエリ判定では正常な混雑を応答喪失と誤判定して全クロールを停止する恐れがあるため。
  - DB 接続先が UNIX ソケット（`HOST` が `localhost` または `/` 始まりのソケットパス）の場合、MySQL クライアントは TCP を使用せず TCP 疎通監視では DB 正常時も誤検知するため、`resolve_db_endpoint()` は `None` を返し `DbLivenessMonitor` による監視を無効化する（警告ログを出力）。
- 応答喪失判定時は `abort_on_db_liveness_loss` が以下を順に実行する（Fast-Fail）:
  1. `cleanup_active_process()` によりアクティブなクローラー子プロセスグループを即時 SIGKILL・回収する。
  2. `send_crawling_summary_alert` で停止理由・接続先・停止したジョブ一覧を Slack アラートチャンネルへ発報する（DB 不通時の DB 書込ハングで通知が遅延しないよう、DB 更新より先に実行）。
  3. `CrawlerTaskExecution` を `FAILED` に更新する。DB 不通時の `save()` ブロックで終了が遅延しないよう、デーモンスレッドで実行し最大 `DB_LIVENESS_ABORT_SAVE_TIMEOUT_SEC`（10 秒）で待機を打ち切る（失敗・タイムアウトしても後続処理は継続）。
  4. 終了コード 1 で `SystemExit` を送出し、パイプラインをエラー終了させる。
- 手順 3 が DB 不通で完了しないと `CrawlerTaskExecution` が `RUNNING` のまま残り、Coordinator のバリア `wait_for_all_tasks()` が終端状態と判定できずタイムアウト（最大 1800 秒超）まで待機する。これを防ぐため、親プロセス `run_pipeline._run_crawler_step()` は `run_all_crawlers.py` が失敗終了（`TimeoutError` 以外の例外）した場合、Worker/Coordinator のいずれでもバリア到達前に `reconcile_aborted_task_execution()` を呼び出す。
  - 対象は自タスクの行（`execution_date` は起動時に固定した実行日 `get_execution_date()`、`task_index`（未設定時 0））のうち `status="RUNNING"` のもののみで、`FAILED` に更新する（`COMPLETED`/`FAILED` 済みの行は変更しない）。`FAILED` はバリアの終端状態のため、既存の「部分完了で後続処理を継続する」方針は変わらない。

### 6.8.2 物件種別・サイト規模別タスクアレイ分散内部設計 (Issue #608, #851, #980)
- **`package.utils.task_distribution.distribute_jobs` の刷新**:
  - `task_count == 8` の場合、単純 Modulo（`i % 8`）を廃止し、以下の決定論的マッピングでジョブを分配する（Issue #980 平準化）：
    - **Task 0 (大手仲介マンション + 大京マンション)**: `mitsui:mansion`, `sumifu:mansion`, `tokyu:mansion`, `nomura:mansion`, `misawa:mansion`, `daikyo:mansion` (6 jobs)
    - **Task 1 (大手仲介戸建 + 大京戸建/土地)**: `mitsui:kodate`, `sumifu:kodate`, `tokyu:kodate`, `nomura:kodate`, `misawa:kodate`, `daikyo:kodate`, `daikyo:tochi` (7 jobs)
    - **Task 2 (大手仲介土地 + 信託3社居住用)**: 大手5社土地 5件 ＋ 信託3社（`smtrc`, `sumai1`, `mizuho`）居住用全種別 9件 (14 jobs)
    - **Task 3 (投資用・事業用全般)**: 大手5社の `invest_kodate` / `invest_apartment`、信託3社（`smtrc`, `sumai1`, `mizuho`）＋ `odakyu` ＋ `sumirin` ＋ `reguide` ＋ `kenbiya` の投資用 (18 jobs)
    - **Task 4 (電鉄・ハウスメーカー系 戸建・土地)**: 電鉄・ハウスメーカー系13社の `kodate` および `tochi` (26 jobs)
    - **Task 5 (Homes全種別)**: `homes:mansion`, `homes:kodate`, `homes:tochi`, `homes:invest_apartment` (4 jobs)
    - **Task 6 (Athomeマンション + 中堅仲介全種別)**: `athome:mansion` ＋ 中堅仲介5社（`kenbiya`, `ietan`, `haseko`, `adcast`, `toho`）居住用・土地 (13 jobs)
    - **Task 7 (Athomeその他 + 電鉄・ハウスメーカー系マンション)**: `athome:kodate`, `athome:tochi`, `athome:invest_apartment` ＋ 電鉄・ハウスメーカー系13社の `mansion` (16 jobs)
  - `task_count != 8` または `task_index is None` の場合は、互換性維持のため Modulo 分割または全件返却にフォールバックする。
- **会社別並行度上限（`crawler_scheduler.py`）の緩和**:
  - 大手仲介各社（`mitsui`, `sumifu`, `tokyu`, `nomura`, `misawa`）の `COMPANY_CONCURRENCY_LIMITS` を `2` から `5` に引き上げ、同一タスク内で全種別が一斉に起動できるようにする。

### 6.8.3 全パーサー一覧ページ価格抽出による差分スキップ内部設計 (Issue #608)
- **一覧パーサーの返却型拡張 (`package.api.differential.ListItem`)**:
  - `BaseParser.parsePropertyListPage` および各パーサーの一覧抽出処理において、URLのみでなく価格を解析可能な場合は `ListItem(url=dest_url, price=extracted_price)` または `(dest_url, extracted_price)` を生成する。
  - `baseParser.py` に `_extract_list_card_price(card_elem)` ヘルパーを提供し、一般的なカード要素内の `.price`, `.mod-price`, `span.num`, `[class*='price']` 等の価格テキストを高速パース・整数化して返す共通機構を整備する。
- **差分スキップ処理 (`filter_differential_items`)**:
  - 一覧から取得した `item.price` が `None` でなく、DB保存済み価格 `record["price"]` と一致し、TTL（既定 7日）以内の場合、`to_skip` に分類。
  - `to_skip` の物件群は詳細ページ通信（HTTP GET / Playwright）を一切行わず、`_batch_update_cached` により `updateDateTime=now` のみを一括更新する。
  - 価格変動時または新規物件のみ `to_fetch` として詳細ページ取得処理を実行する。
  - DB 復旧を待つため、`close_old_connections()` で切断済み接続を破棄しつつ最大 `TASK_RECONCILE_MAX_ATTEMPTS`（4 回）、`TASK_RECONCILE_INTERVAL_SEC`（15 秒）間隔で再試行する（有限時間保証、最大約 45 秒＋接続タイムアウト）。全試行失敗時は警告ログを出して後続処理を継続する。
  - 親プロセスの MySQL 接続は子プロセスの `bound_db_connect_timeout()` の対象外のため、再試行ループの前に `bound_mysql_timeouts(connection.settings_dict)` で同じ有限の接続・読み書きタイムアウト（10 秒 / 120 秒）を適用し、各試行の `update()` が無期限にブロックしないようにする。
  - 再同期の待機は `run_command()` のタイムアウト対象外で、Coordinator のバリア待機時間も再同期後に算出されるため、各試行の前に `is_deadline_approaching()`、リトライ待機の前にはこれから待機する時間を含めた `is_deadline_approaching(SAFE_SHUTDOWN_BUFFER_SEC + TASK_RECONCILE_INTERVAL_SEC)` を確認し、Cloud Run のデッドラインが近づいている場合は再試行を打ち切って `False` を返す（後続の安全停止処理の猶予を消費しない）。

### 6.9 0件取得失敗分類 ＆ 404掲載終了フィルタリング原則
- **Zero-Count Failure**: クローリングプロセスが正常終了しても取得件数が 0 件の場合は「成功」として扱わず「0件取得異常」としてシステムログ・Slackへ失敗判定を発報する。
- **404/掲載終了通知除外**: 対象詳細URLが 404 (Not Found) または掲載終了状態である場合は物件削除ライフサイクルとして検知し、Slack エラーアラートへの発報から自動除外する。

### 6.10 Slack疎通事前自己チェック設計原則 (Step 0)
- ジョブ起動前段階で `src/crawler/scripts/debug_tools/check_slack_connection.py` を事前実行し、設定中の全 Slack チャンネルへの API 送信権限およびチャンネル存在有無をテストする。
- 疎通失敗時はメインパイプラインの起動前に即座に失敗ログを出力して停止する。

### 6.10.1 パイプライン起動時 ProxySQL オンデマンド起動・起動チェック ＆ タイムアウト安全停止設計原則 (Step 0.2 / Teardown)
- クラウド環境（`IS_CLOUD=true` 等）におけるパイプライン（`run_pipeline.py`）の Coordinator 起動時、DB 接続待機（Step 0.4）に先立ち、ProxySQL の起動および稼働確認を `scale_proxysql_mig(target_size=1)` によりオンデマンド実行する。
  - **単一 Compute Engine インスタンス構成（`PROXYSQL_INSTANCE_NAME`）対応**: 単一インスタンス構成（`proxysql-instance-${var.environment}`）時は、存在しない MIG Autoscaler へのパッチ（`patch_proxysql_autoscaler`）を安全にスキップし、単一 GCE インスタンスの起動状態確認およびポート 6033 の疎通チェックを行う。MIG 未存在による HTTP 404 エラーでのジョブ異常停止を完全に防止する。
  - **MIG 構成互換**: `PROXYSQL_MIG_NAME` が明示され MIG が有効な環境では、従来通り Autoscaler / MIG リサイズを安全に実行する。
- 起動直後にポート 6033 へのソケット疎通ポーリング（起動チェック: `wait_for_proxysql_health`、最大 240 秒）を実施し、ProxySQL がリクエスト受付可能状態になるまで確実に待機する。
- **タイムアウト時フェイルセーフ ＆ SIGTERM シグナル処理**:
  - Cloud Run のコンテナタイムアウト到達による強制終了で teardown がスキップされる事態を防ぐため、`SIGTERM` および `SIGINT` シグナルハンドラ、ならびに `atexit` ハンドラを登録する。
  - シグナル受信時は実行中の子プロセスを停止した上で、同一プロセス内で直接 `scale_proxysql_mig(target_size=0)` をインライン呼び出しし、最短時間で ProxySQL インスタンス（または MIG）を安全に停止する。単一インスタンス構成時は MIG Autoscaler パッチをスキップする。
- **自律的早期シャットダウン (Graceful Self-Shutdown)**:
  - パイプライン全体の最大許容実行時間を管理し、残り時間が安全停止猶予（`SAFE_SHUTDOWN_BUFFER_SEC = 300` 秒）を下回る前に、自律的に安全停止シーケンス（ProxySQL 停止 + Slack警告発報）へ移行して終了する。
  - タスクアレイモード（`task_count > 1`）では、`_run_crawler_step()` は Coordinator を含む全タスクで自タスクのクロール完了後に `(False, crawler_ok)` を返し、`main()` は後続ステップ（他タスク完了待機・集約レポート・`_run_post_crawl_pipeline`）を実行せずに終了する（Issue #549）。自タスクのクロールが失敗（`crawler_ok=False`）した場合は安全停止フック実行後に終了コード 1 で終了し、Cloud Run 上で失敗タスクとして記録する（`max_retries = 0` のため再実行はされない）。集約レポートと後続ステップは §6.10.1.1 の ML Pipeline Job が担う。単一実行（`task_count <= 1`）はクロール後に `_run_post_crawl_pipeline` を従来どおり実行する。
- **共有 ProxySQL 停止ガード (Issue #536)**:
  - `_execute_safety_teardown` / `_atexit_teardown` / `_sigterm_handler` の各経路は、停止前に `_can_stop_shared_proxysql()` を評価する。
  - 単一タスク実行（`_task_count <= 1`）は常に停止可。タスクアレイモードでは、`_current_execution_filters()` で今回の実行の `CrawlerTaskExecution` を取得し、自タスク（`_task_index`）を除く全タスクが `COMPLETED` / `FAILED` の場合のみ停止可とする。
  - `_current_execution_filters()` は実行日（`task_distribution.get_execution_date()`）と実行 ID（`get_execution_id()` = 環境変数 `CLOUD_RUN_EXECUTION`。同一実行の全タスクで共通）で行を絞り込む。実行日は `run_pipeline.main()` 起動直後に `pin_execution_date()` がローカル日付を環境変数 `CRAWLER_EXECUTION_DATE`（ISO 形式）へ固定し、子プロセス `run_all_crawlers.py` の `record_task_start()` を含む登録・停止判定・完了バリア・集約のすべてが同じ値を参照する（日付を跨ぐ実行でも登録日と照会日がずれない。未固定・不正値の場合はローカル日付にフォールバック）。`record_task_start()` は登録時に `execution_id` を記録し、同日の前回実行の終端行を除外する。フィルタは実行 ID が空文字でも常に `execution_id` を含め（ローカル実行は `execution_id=""` の行のみ）、`wait_for_all_tasks(execution_id=None)` の省略時のみ実行日単独で絞り込む（`None` と空文字を区別）。タスクアレイモードで実行 ID が空の場合は今回の実行の行を特定できないため、`_can_stop_shared_proxysql()` は DB を照会せず停止をスキップして Safety-Net に委譲する。`CLOUD_RUN_TASK_COUNT > 1` なのにタスク番号（`CLOUD_RUN_TASK_INDEX`）が無い場合も自タスクを特定できないため、同様に DB を照会せず停止をスキップする（`_task_count` はタスク番号の有無に関わらず実際のタスク数を保持する）。
  - 同じ絞り込みを `reconcile_aborted_task_execution()` の FAILED 再同期にも適用し、停止判定と同じ実行日・実行 ID のタスク行を参照する。
  - `_inline_stop_proxysql()` は Autoscaler 停止（単一インスタンス構成 `PROXYSQL_INSTANCE_NAME` 指定時は省略）と `scale_proxysql_mig(target_size=0)` の戻り値をすべて確認し、必要な全ステップが成功した場合のみ `True` を返す（Autoscaler 停止が失敗しても MIG 縮退は試行する）。`_teardown_done` は停止が成功した場合のみ `True` とし、ガードで停止をスキップした場合・停止に失敗した場合は未完了のまま残して、後続の終了経路（`_atexit_teardown` 等）で再判定させる。
  - 照会前に `_bind_parent_db_timeouts()` で親プロセスの MySQL 接続へ有限タイムアウトを適用し、確立済みの接続は閉じて次回クエリで設定付きで再接続させる。
  - 他タスクの行が未登録・非終端（`RUNNING` 等）の場合、または DB 取得で例外が発生した場合は停止をスキップし、警告ログを出力して Safety-Net（Cloud Scheduler による `ensure_resources_stopped.py` の定時実行）に停止を委譲する。`_execute_safety_teardown` はこの場合、インライン停止に加えて同プロセスからの `ensure_resources_stopped.py` 呼び出しもスキップする（同プロセスからの呼び出しは自実行が稼働中と判定され停止されないため）。委譲先の有限時間性は次で保証する: Safety-Net ジョブ `realestate-safety-net-<env>` は毎時（`0 * * * *`）に起動し（クローラー起動 16:00 UTC + タイムアウト 7200s（max_retries 0）の最遅終了 18:00 UTC、および ML Pipeline Job 起動 18:10 UTC + タイムアウト 3600s の最遅終了 19:10 UTC 以降にも必ず起動。Issue #550, Issue #664）、稼働中の Cloud Run 実行が無い場合に ProxySQL を停止する。Terraform 上の image/command はプレースホルダだが `lifecycle.ignore_changes` 対象で、`deploy-production.yml` がデプロイ時に本番イメージ・`ensure_resources_stopped.py` へ置換する（`test_safety_net_runs_after_latest_possible_crawler_end` / `test_safety_net_job_is_deployed_with_stop_script` で回帰検証）。デフォルトゾーンはインフラ実態に合わせて `asia-northeast1-a` を採用する。
  - Terraform の `crawler_parallelism` 既定値は `crawler_task_count` と同じ 8 とし、全タスクを同時起動する。
  - `crawler_pipeline_job` の `max_retries` は 0 とする（Issue #549）。タイムアウト・失敗したタスクを Cloud Run が再実行すると、クロールを最初からやり直して再びタイムアウトし、課金と ProxySQL の停止/再起動が倍増するため。

#### 6.10.1.1 ML Pipeline Job 分離設計 (Issue #549)
- **起動**: Cloud Scheduler `realestate-ml-pipeline-daily-<env>`（`var.ml_pipeline_schedule_cron`、既定 `10 18 * * *` = 03:10 JST。クローラー起動 16:00 UTC + `crawler_timeout` 7200s の最遅終了 18:00 UTC より後。Issue #550）が `realestate-ml-pipeline-<env>` を `jobs:run` で起動する。スケジューラ用 SA には ML Pipeline Job 限定で `roles/run.invoker` を付与する。
- **ジョブ設定**: `max_retries = 0`、`timeout = "3600s"`（Safety-Net `ensure_resources_stopped.py` の hung 判定 `timeout_threshold_sec = 7800` 未満）。コンテナ引数 `args = ["--force"]` を Terraform で定義し、完了バリア未達でも完了分のデータで続行する。Terraform apply は手動のため、`deploy-production.yml` の Job 更新でも同値（クローラージョブ `--max-retries=0` / `--task-timeout` / `--update-env-vars=CLOUD_RUN_JOB_TIMEOUT_SEC`（値はいずれも `terraform/variables.tf` の `crawler_timeout` 既定値から抽出した秒数。Issue #550）、ML Pipeline Job `--args=--force` / `--max-retries=0` / `--task-timeout=3600s`）を適用し、デプロイ時点で本番に反映させる。環境変数は後続ステップが参照する Slack チャンネル（`SLACK_CHANNEL_ID` / `SLACK_DEV_CHANNEL` / `SLACK_ALERT_PROPERTY_ALERT` / `SLACK_RECOMMEND_*`）、ProxySQL（`PROXYSQL_INSTANCE_NAME` / `PROXYSQL_ZONE`）、Cloud SQL（`CLOUDSQL_INSTANCE_NAME`）、ストレージ（`STORAGE_BACKEND` / `STORAGE_BUCKET`）、ML 並列度（`ML_NUM_THREADS` / `BULK_EVAL_CONCURRENCY`）をクローラージョブと同値で定義する。
- **処理順 (`run_ml_pipeline.main`)**:
  1. `start_on_demand_resources()`（クラウド環境のみ）: `check_cloud_sql_status()` で RUNNABLE を確認し、単一インスタンス構成（`PROXYSQL_INSTANCE_NAME`）以外では Autoscaler を `min=1,max=2` に復元、`scale_proxysql_mig(target_size=1)` で起動、`wait_for_proxysql_health(timeout_sec=240)` で疎通を確認する（`--dry-run` 時は ProxySQL を起動しないため疎通確認を省略）。いずれかが失敗した場合は `RuntimeError` を送出して後続を実行しない。
  2. `wait_for_db.py` で DB 接続可能になるまで待機する。
  3. `verify_barrier_completion()` で最新クローラー実行の完了率を点検する。
  4. `send_aggregated_crawl_report()`（バリア結果にかかわらず送信し、その後、未達かつ `--force` 無しの場合は中断）: `_latest_execution_tasks()` で得た最新実行のタスク行を `pipeline_coordinator.aggregate_task_array_reports()` で集約し、`send_crawling_summary_alert()` で全タスク集約レポートを 1 回送信する（`asyncio.wait_for(timeout=SLACK_REPORT_TIMEOUT_SEC=10)` で有限時間に制限）。行が無い場合・識別可能な実行が無い場合は送信しない。失敗が無くても未実行ジョブ（総ジョブ数 − 実行完了数）が残る場合は「全ジョブ正常完了」と表示せず未実行件数を警告表示する。集約・送信の失敗は警告ログに留め後続を継続する。
  5. データ検証 ➔ Auto-Heal 指示書生成 ➔ 学習 ➔ バルク価格推定 ➔ お宝通知 ➔ 精度診断を順に実行する。学習時の OOM 防止のため、`package.ml.training.regressors` では `ML_NUM_THREADS` 未指定時のデフォルトスレッド数を `2` に制限し、`RandomForestRegressor` の `n_jobs` は `1` に固定する（Issue #1672）。また、バルク価格推定（Step 3/5）の OOM 防止のため、`run_ml_pipeline.py` の `BULK_EVAL_CONCURRENCY` デフォルトを `1` に制限する（Issue #1683）。さらに、`package/ml/evaluation/runner.py` ではチャンク処理末尾およびモデル評価完了時に `gc.collect()` を実行してピークメモリを抑制する（Issue #1688）。
  6. `finally` で `scale_proxysql_mig(target_size=0)` を実行し ProxySQL を停止する。
- **集約関数の配置**: `aggregate_task_array_reports()` は `package/utils/pipeline_coordinator.py` に置く（`run_pipeline` は import 時にシグナルハンドラを登録するため、ML Pipeline Job から import しない）。`run_pipeline.py` は集約・他タスク完了待機・集約レポート送信を行わないため、これらを import しない。

### 6.10.3 詳細 URL 重複ディスパッチ防止 (Issue #537)
- `ParseMiddlePageAsyncBase._callApi` は、差分フィルタ後の詳細 URL を `(詳細 API URL, 詳細 URL)` をキーとする実行単位のキー集合（`threading.Lock` で保護）に照合し、未登録のもののみ登録してディスパッチする。
- 同一一覧ページ内の重複、および同一クロール実行内の別一覧ページ間の重複はいずれも 1 回に集約される。
- キー集合はクロール実行単位で分離する。独立した `ApiAsyncProcBase.main()` は `_enter_crawl_run()` でスレッドローカル `_crawl_run_state` に新しい集合を割り当て、終了時に破棄する（並行する別実行とは共有しない）。ローカルルーティング（`_handle_local_execution`）で子スレッドにネスト実行される一覧・詳細の `main()` は、親の集合を引き継いで共有する。実行外から `_callApi` が呼ばれた場合は呼び出しごとの集合でページ内重複のみ除外する。
- 詳細処理のディスパッチ（`_fetchDetailOnce`）が例外で失敗した場合、または再試行可能なステータス（408 / 429 / 5xx）を返した場合はキーを解除し、後続の一覧ページからの再ディスパッチを許可する。ローカルルーティングの子スレッドで `main()` が例外終了した場合、`_handle_local_execution` は成功（`LocalSync`）ではなく `(詳細 URL, 500, "LocalError")` を返し、同じ規則でキーを解除する。1 件のディスパッチが例外で失敗した場合、`_callApi` は未完了の他タスクをキャンセルして終了を待ってから例外を伝播し、キャンセルされたタスクのキーも同様に解除する（完了済みタスクのキーは保持）。
- HTTP ディスパッチの POST タイムアウトは `ClientTimeout(total=3.0, connect=2.0, sock_connect=2.0)` とし、DNS 解決・コネクションプール待ちを含む接続確立フェーズを総時間より短く区切る。接続確立前にタイムアウトした場合（`aiohttp.ConnectionTimeoutError`、リクエスト未送信）は `(詳細 URL, 504, "ConnectTimeout")` を返してキーを解除する。
- 送信完了は詳細ディスパッチ用セッションおよび次ページ取得用セッション（`_fetchNextPage`）に登録した `TraceConfig`（`_request_sent_trace_config()`、`on_request_chunk_sent` で `trace_request_ctx["sent"] = True`）で確認する。本文送信を確認できたタイムアウトのみ Fire-and-Forget（受信側で処理継続）として成功扱いとしキーを保持し（再送すると重複処理となるため）、送信を確認できないタイムアウトは `(詳細 URL, 504, "Timeout")` を返してキーを解除し再取得を妨げない。
- 詳細 `main()` 内で処理済みの失敗（パース・バリデーション失敗等。`_getContent` で通信リトライ済み、FailureReporter に記録済み）は再ディスパッチしない。決定的な失敗を一覧ページごとに再クロールする重複を防ぐためである。

### 6.10.4 中間・一覧ページネーション非再帰反復設計 (Issue #620)
- **非再帰直列ループ処理 (`ParseMiddlePageAsyncBase._run`)**:
  - `ParseMiddlePageAsyncBase` は `_run(self, _url)` をオーバーライドし、一覧・中間ページの次ページ探索（`_getNextPageParserFunc`）を直列 `while` ループで走査する。
  - 各ページで詳細物件URLリスト（`_getParserFunc`）を抽出し、抽出後直ちに `_callApi` を呼び出して当該ページ分の詳細ディスパッチを完了させる（ページ単位ストリーミング）。
  - 詳細ディスパッチ完了後、`del response` によりDOM（BeautifulSoup / lxml）のメモリを即時解放し、次ページURL（`next_page_url`）が存在する限り同一ループ内で巡回を継続する。
  - 同一URLへの無限ループを防止するため、訪問済みページURLの `visited_pages` 追跡および同一URLガードを備える。
- **再帰的スレッド生成・OOMの根絶**:
  - `_treatPage` 内での自動 `_fetchNextPage` 呼び出しは、反復ループ（`_run`）実行中はバイパス（`is_iterative_running` 等）し、二重取得およびローカルルーティングにおけるネストした `threading.Thread` 生成を物理的に排除する。
  - 単体テスト等で `_treatPage` や `_fetchNextPage` が直接単独呼び出しされた場合の後方互換性は維持し、既存の単体テスト（`test_crawler_fixes_275.py`, `test_task_array_partial_execution_536.py`）を 100% 成功させる。

### 6.10.5 HTTP 429/503 指数バックオフリトライ及び未回復時のサイト単位クローリング中止 (Issue #1676)
- **基盤レイヤーでのリトライ (`ParserBase._getContent`)**:
  - HTTP `429` (`RateLimitedException`) および `503` (`ServiceUnavailableException` / `ServerBusyException` の 503 応答) が発生した場合、全サイト共通の基盤レイヤー (`ParserBase._getContent`) にて指数バックオフ（`min(30, 2 ** (attempt + 1))` 秒）で最大 `MAX_CONSECUTIVE_TIMEOUTS` 回リトライを行う。
  - リトライ上限に達しても回復しない場合は、エラーログ（`logging.error`）を出力した上で例外（`RateLimitedException` または `ServerBusyException`）を送出する。
- **サイト単位のクローリング中止 (`ApiAsyncProcBase` / `ParseDetailPageAsyncBase` / `ParseMiddlePageAsyncBase`)**:
  - `RateLimitedException` または 503 由来の `ServerBusyException` がリトライ後も回復せず送出された場合、そのサイト（`company` / `site_name`）を中止状態（`SiteCrawlAbortedException`）としてマークし、エラーログを出力する。
  - 中止状態になったサイトに対しては、同一クロール実行内の後続・並列タスク（`_treatPage`、`_fetch_middle_page_response` 等）も即座に `SiteCrawlAbortedException` を送出してリクエスト送信を行わず、当該サイトに対するクローリングを中止する。
  - `ParseDetailPageAsyncBase._run` 等で `RateLimitedException` / `SiteCrawlAbortedException` が発生した場合は握りつぶさず上位へ伝播させ、サイト単位のクローリングを確実に停止させる。
- **リソース消費量の一定化**:
  - ページ数に関わらずアクティブなスレッド数およびイベントループ数を O(1) に固定し、cgroup メモリ上限超過による `Exit Code: -9`（OOM Kill）を完全に防止する。

### 6.10.2 DB 待機 Fail-Fast 設計原則 (Step 0.4)
- `src/crawler/scripts/debug_tools/wait_for_db.py` は、Django `connection.ensure_connection()` の実行前に `socket.create_connection((host, port), timeout=3.0)` による軽量ソケット疎通確認を実施する。
- ホスト未起動・不通時に OS の TCP SYN タイムアウト（約 130 秒）による 1 時間超のハングを防止し、最大待機時間（60〜120秒）以内に失敗を検知して迅速に Fail-Fast 終了する。

### 6.11 本番コンテナイメージのアセット同梱設計原則 (Dockerfile Packaging)
- クローラー実行に必要な静的セレクター設定ファイル（`config/selectors/*.yaml`）は、本番 Docker イメージのビルド時に `/app/config/` 配下へ漏れなく COPY 同梱する。
- ローカル環境のボリュームマウント（ホストパス直結）への暗黙依存を排除し、Cloud Run 等のサーバーレス環境でもパーサーが `FileNotFoundError` を起こさず自己完結して動作可能であることを保証する。

### 6.12 リストページリンク抽出の物件種別・賃貸フィルタリングおよびパース安全性設計原則
- **種別外・賃貸リンクの厳格除外**: `baseParser.py` の `_parsePageCore` において、一覧ページから抽出されるリンクについて、`/chintai/`, `/rent/` などの賃貸物件URLおよび他種別へのクロスリンクを自動除外する。
- **セレクターパスプレフィックス照合**: `xpath_pattern` で `contains(@href, '...')` が指定されている場合、一覧解析時にその必須パス文字列（例: `/tochi/detail_`, `/mansion/detail_` 等）を抽出し、一致しない関連リンク（マンションおすすめリンク等）を `yield` 対象から排除する。
- **文字列操作およびシリアライズのNoneガード**: 各パーサー（`sumifuParser.py` 等）において、属性値の取得や文字列正規化（`normalize` 等）を行う際は `NoneType` に対する `.replace()` 呼び出しや、`lxml.html.tostring` への BeautifulSoup オブジェクト直接渡しを排除し、型安全かつ例外フリーなパース処理を保証する。

### 6.13 DB保存時文字列フィールドNoneサニタイズ原則および完全修飾URL結合ガード
- **CharField/TextField の None サニタイズ**: `baseParser.py` の `clean_parsed_item` において、`models.CharField` および `models.TextField` を対象に、値が `None` でかつ `not field.null`（DB側でNOT NULL制約）の場合は、一律空文字 `""` にサニタイズする。これにより、パース処理で `None` が代入された場合でも `IntegrityError: (1048, "Column '...' cannot be null")` の発生を完全に防ぐ。
- **URL結合における urljoin 適用原則**: 各パーサー（`sumifuParser.py` 等）において、リンク先URLを組み立てる際は文字列単純結合（`self.BASE_URL + linkUrl`）を廃止し、すべて `urllib.parse.urljoin` を適用する。これにより、取得したリンクが既に完全修飾URL（`https://...`）である場合に二重ホスト名（`www.stepon.co.jphttps:443` 等）が発生し DNS 解決不能となるバグを根絶する。

### 6.14 GCP Cloud Logging 構造化ロギングおよびログレベル適正化設計原則
- **GCP Cloud Logging 標準フォーマット準拠**:
  - `src/crawler/package/utils/logging_config.py` に Google Cloud Logging 準拠のカスタムプロセッサを実装。
  - 出力フィールド: `severity` (DEBUG/INFO/WARNING/ERROR/CRITICAL), `message`, `timestamp` (ISO 8601 UTC), `logger`, `logging.googleapis.com/sourceLocation` (`file`, `line`, `function`)。
  - 標準ライブラリ `logging` の出力を `structlog.stdlib.ProcessorFormatter` でブリッジし、プロジェクト内のすべての `logging.getLogger(__name__)` を自動で構造化。
- **環境自動判定と文字コードUTF-8強制**:
  - `K_SERVICE`, `CLOUD_RUN_JOB`, `GOOGLE_CLOUD_PROJECT`, `IS_CLOUD="true"`, または `LOG_FORMAT="json"` が存在する場合は JSON 構造化モード、それ以外はローカルコンソールモードで動作。
  - `sys.stdout.reconfigure(encoding="utf-8", errors="replace")` および `sys.stderr.reconfigure(encoding="utf-8", errors="replace")` を初期化時に実行し、GCP/Windows/Docker環境での日本語文字化け（`?` 置換）を根絶。
- **ログレベルの適正化**:
  - 毎物件発生する `Local routing: ...`, `Middleware Request/Response: ...`, `start/finished afterRunProc`, `Attempting/Successfully saved item (Single): ...` はすべて `DEBUG` レベルへ適正化。
  - 例外発生時は多重ログ出力を廃止し、単一の `logger.error(..., exc_info=True)` に集約して完全なスタックトレースを単一のJSONペイロード内に格納する。
### 6.15 野村不動産スペックテーブルのモーダル用語集除外およびツールチップ/ヘルプ除去原則
- **モーダル用語集テーブルの除外**: 野村不動産の詳細ページに配置されている `div.fullModal` などのモーダルダイアログ内の用語解説用テーブルは、物件スペックではなく用語説明であるため、スペック抽出（`_scrape_specs`）対象から完全に除外する。
- **th/dt/status からのヘルプ・ツールチップ要素除去**: `th`、`dt`、`item_status_title` のテキスト抽出前に、`.item_help`, `.icon_help`, `.tooltip`, `.help` 等の要素を `decompose()` してキー名に混入するのを防止し、正規化キー（`専有面積`, `間取り` 等）を正確に保持する。
- **ハイライトカードからの専有面積フォールバック**: `_parseSenyuMenseki` において、`specs` からの取得に加え、ページ内サマリーブロック（`td > div.inner` や `div.inner > div.heading: 専有面積` ➔ `p`）からの直接抽出フォールバックを実装し、NOT NULL 制約カラムの `IntegrityError` 発生を完全に抑止する。

### 6.16 Dependabot日次自動マージ＆自律修復スクリプト設計原則
- **モジュール配置**: `src/crawler/scripts/ops/dependabot_automerge.py`
- **主要クラス・関数**:
  - `DependabotPrInspector`:
    - `fetch_dependabot_prs()`: `gh pr list --app dependabot --state open --json number,title,mergeable,statusCheckRollup,headRefName,url` により一覧取得。
    - `evaluate_pr_status(pr_data)`: CI checks（`conclusion`, `status`）および `mergeable` を解析し、状態（`MERGE_READY`, `NEED_REBASE`, `CI_RUNNING`, `CI_FAILED`）を分類。
  - `DependabotAutoMerger`:
    - `execute_merge(pr_number)`: `gh pr merge <number> --squash --delete-branch` を実行。
    - `request_rebase(pr_number)`: コンフリクトまたは `master` 遅延に対し、`gh pr update-branch` または PR コメントに `@dependabot rebase` を投稿して自動再生成。
    - `report_summary()`: 処理結果（マージ成功件数、リベース要求件数、CI実行中・失敗件数）を集計出力。
- **CLIオプション**:
  - `--dry-run`: 実際のマージやコメント投稿を行わず状態判定のみ出力（ローカル監視用）。
  - `--auto-rebase`: コンフリクト/遅延PRに対して自動リベース要求を発行。
  - `--auto-merge`: CI成功済みPRの自動マージを実行。
- **GitHub Actions 連携 (`.github/workflows/dependabot-automerge.yml`)**:
  - 定時（JST 09:00 / UTC 00:00）に実行され、`--auto-merge --auto-rebase` を指定してスクリプトをキック。
  - 実行サマリーを `$GITHUB_STEP_SUMMARY` へ Markdown 出力。

### 6.17 CI並列分散ワークフロー・差分スキップおよび先行実行設計仕様
- **pytest-xdist マルチプロセス並列化**:
  - 通常の unit / integration（非 live）は `pytest -n auto` で CI ランナーの CPU を自動検出して並列実行する。
  - ライブ保証（`@pytest.mark.live`）はローカルと CI でワーカー数・バケット方式を分離する（§6.6.1）。PR integration は `-m "not live"`。
  - `pytest-cov` の `--cov` オプションと併用し、並列テスト実行結果からカバレッジをマージして `coverage.xml` を出力する。
- **test.yml マトリクス並列化および集約ゲート**:
  - `strategy.matrix.test-group`:
    - `unit`: `src/crawler/tests/unit/`（単体テスト群、428件）
    - `integration`: `src/crawler/tests/integration/ -m "not live"`（ネットワーク依存ライブ除外）
    - `ml`: `src/crawler/tests/test_ml_pipeline.py src/crawler/tests/test_image_handler.py`（ML学習・画像処理テスト）
  - 各マトリクスジョブ（`test-matrix`）が独立した GitHub Actions ランナーで完全並行稼働。
  - 集約ジョブ `test`（`needs: test-matrix`）により、ブランチ保護ルール互換性を維持しつつ全マトリクスの合否を一元判定。
- **変更差分フィルタリング (`dorny/paths-filter`)**:
  - `docs`: `['docs/**', '*.md', '.agents/**', 'LICENSE']` のみの変更時はテスト・Dockerビルドを完全スキップ。
  - `terraform`: `['terraform/**']` の変更時はアプリテストをスキップして `terraform-plan` のみ実行。
  - スキップ時でも集約ジョブ `test` は成功ステータスを返し、PRマージをブロックしない。
- **SonarCloud 先行独立パイプライン**:
  - PR作成/更新時に最優先で独立起動。
  - `-m "not live"` オプションにより外部実サイトへの生通信テストを除外し、モック＆単体テストで純粋なコードカバレッジを高速測定（所要時間2分以内）。
- **Production PR 完全並列化**:
  - `production` 宛て PR では `Verify Source Branch is master`、Terraform Plan、テストマトリクス、Snykスキャンを待ち時間ゼロで完全同時並行起動。
- **Docker BuildKit GHA キャッシュ連携**:
  - `docker/setup-buildx-action` と BuildKit cache (`type=gha,scope=app`) を利用し、Dockerレイヤーキャッシュ（OS依存・Python依存パッケージ・Playwrightブラウザ）をGitHub Actions Cache上に永続化。
  - キャッシュヒット時はイメージの再ビルドをスキップし、起動オーバーヘッドを4分半から20秒未満に圧縮する。

### 6.18 不動産価格 (price) BigIntegerField 拡張および 32-bit オーバーフロー防止ガード設計原則
- **BigIntegerField へのモデル拡張**: `PropertyBaseModel.price` を `models.IntegerField`（符号付き 32-bit INT、上限 2,147,483,647円＝約21.4億円）から `models.BigIntegerField`（符号付き 64-bit BIGINT、上限 約922京円）へ変更する。これにより、一棟売りビル、投資用大規模マンション、都心高級レジデンス等の21.4億円超（24億円、30億円、50億円等）の高額物件において発生する `django.db.utils.DataError: (1264, "Out of range value for column 'price' at row 1")` を根絶する。
- **保存前サニタイズ (クランプ安全ガード)**: `baseParser.py` の `clean_parsed_item` において、`price` 値が数値型として正しくパースされているかを保証し、未マイグレーション環境等における MySQL `INT` カラムへの適合性を担保するフェイルセーフ機構を配置する。

### 6.19 住友不動産ステップ投資物件 Shift_JIS(CP932) エンコーディング適正化原則
- **Shift_JIS(CP932) レスポンスの正確なデコード**: 住友不動産ステップの投資用物件詳細ページ（`/pro/detail_...`）はサーバーから Shift_JIS (CP932) で配信される。`SumifuInvestmentParserBase.getCharset()` の戻り値を `"cp932"` に明示指定し、従来の UTF-8 強制デコードによる全日本語文字（`所在地`, `価格` 等）の化け（`\ufffd` への置換）およびそれに伴う `StrictExtractionFailed: address is empty` 例外（48時間で109件発生）を根絶する。

### 6.20 非物件リンク・JavaScript URL 厳格除外および数値カラム NOT NULL/オーバーフローガード原則
- **非物件リンク・JavaScript 擬似リンクの除外**: `baseParser.py` の `_parsePageCore` および各社パーサーの `parsePropertyListPage` / `parseNextPage` において、`javascript:`, `mailto:`, `tel:`, `#`, および問い合わせページ（`/inquiry`, `/contact`）のリンクを完全除外する。これにより `urljoin` による `https://...javascript:void(0);` 結合異常（`InvalidUrlClientError`）および問い合わせページの誤パースによる `'NoneType' object has no attribute 'replace'` を根絶する。
- **数値フィールドの NOT NULL ガードおよび 32-bit INT クランプ**: `clean_parsed_item` において、`annualRent`, `monthlyRent`, `soukosu`, `chikunen` 等の数値カラムが `None` でかつ DB 側 `NOT NULL` 制約の場合は自動で `0` を代入し `IntegrityError (1048)` を防止する。また `IntegerField` に対し 21.4億円超の値が代入された際は 32-bit 最大値（`2147483647`）へ自動クランプし `DataError (1264)` の発生を完全に抑止する。
### 6.21 Slack アラートチャンネル通知内容のERRORレベルログ同期原則
- **アラート送信時のERRORログ出力強制**: `package.utils.slack.send_slack_message` において、送信先がアラートチャンネル（`is_alert_channel(channel) == True`）である場合、Slack API の成否に関わらず、必ず `logger.error(f"[SLACK ALERT -> {channel}]:\n{message}")` を同期出力する。
- **アラートチャンネル判定ロジック (`is_alert_channel`)**:
  - チャンネル名が `alerts-` で始まる場合（`#alerts-mansion`, `#alerts-kodate`, `#alerts-tochi`, `#alerts-invest-apartment`, `#alerts-invest-kodate`, `#alerts-invest` 等）
  - チャンネル名が `property_alert` の場合
  - 環境変数 `SLACK_ALERT_*`（`SLACK_ALERT_PROPERTY_ALERT`, `SLACK_ALERT_MANSION`, `SLACK_ALERT_KODATE`, `SLACK_ALERT_TOCHI`, `SLACK_ALERT_INVEST_APARTMENT`, `SLACK_ALERT_INVEST_KODATE`, `SLACK_ALERT_CHANNEL_ID` 等）で設定されたIDまたは名称と一致する場合
  - 既知のアラートチャンネルID（`C0BJWUCTRNU`, `C0BHZA5ASDT`, `C0BJ2JVGCLS`, `C0BJ6B4R3E0`, `C0BJ0KSJEDC` 等）に一致する場合
- **GCP Cloud Logging / 外部監視との連携**: アプリケーションログに `severity: ERROR` で出力されることにより、GCP Cloud Logging のログスキャン（`severity>=ERROR`）や 24時間監視バッチで Slack アラート発報の事実・内容が漏れなく集約されることを保証する。
- **データバリデーションスクリプト (`validate_data.py`) のログレベル適正化**: 異常データ検出時のチャンネル通知ログを従来の `logging.info` から `logging.error` に改め、アラート内容全文をエラーログとして確実に残す。

### 6.22 APIリクエスト・レスポンスのペイロード構造化ログ出力原則
- **Flask APIサーバー (`main.py`) のフック**:
  - `before_request` フック (`log_api_request`):
    - `flask.g.request_start_time` によるリクエスト開始時刻の保持。
    - クエリパラメータ (`request.args`)、リクエストボディ（JSONの場合は `request.get_json(silent=True)`、Formの場合は `request.form.to_dict()`、Rawテキストの場合は先頭2000文字）を抽出。
    - 機密情報サニタイズ: ヘッダー (`X-API-KEY`, `Authorization`) やボディ内のキー（`password`, `token`, `secret`, `key` 等）を `***` に自動マスキング。
    - 出力形式: `logging.info(f"[API Request] {request.method} {request.path} | Params: {params} | Body: {body}")`
  - `after_request` フック (`log_api_response`):
    - 処理所要時間 (`duration_ms`) のミリ秒計算。
    - レスポンスボディの取得（JSONまたはテキスト）。2000文字を超える場合は自動クランプ。
    - ステータスコードに基づくログレベル決定: 2xx/3xx ➔ `INFO`, 4xx ➔ `WARNING`, 5xx ➔ `ERROR`。
    - 出力形式: `logging.log(level, f"[API Response] {request.method} {request.path} | Status: {response.status_code} | Duration: {duration_ms}ms | Body: {body}")`
  - 静的アセット・ヘルスチェック（`/health`, `/docs` 等）の除外: ログ容量圧迫を防ぐためペイロード出力対象から除外。
- **クローラー非同期通信ミドルウェア (`package/api/middleware.py`)**:
  - `LoggingMiddleware.process_request`: メソッド・URLに加えてリクエストペイロード（URL, 引数パラメータ）を `INFO` レベルで出力。
  - `LoggingMiddleware.process_response`: ステータス・URLに加えてレスポンスデータプレビューを `INFO` レベルで出力。

### 6.23 ユニット完全性検証ミューテーションテスト機構原則
- **Level 1 (ドメイン・データ故意破損注入)**:
  - 対象: 全94モデルおよび各種別パーサー（マンション・戸建・土地・投資）
  - 破損パターン: 必須・重要スペック項目（`price`, `address`, `senyuMenseki`, `tochiMenseki`, `tatemonoMenseki`, `madori`, `kouzou`, `grossYield`, `annualRent` 等）に対し、`None`（欠損）、`0 / Decimal(0)`（不正数値）、`""`（空文字）、境界値外データの注入。
  - アサーション: `validate_extracted_fields` により100%捕捉され、構造化JSONログ (`[PARSER_EXTRACTION_ERROR]`) が出力されることを保証。
  - 未分類項目防止: `ParserBase.get_classified_fields()` と全モデルフィールドの差分が0件であることを動的照合。
- **Level 2 (コード構文木AST変異エンジン)**:
  - クラス: `package.testing.mutation_engine.ASTMutationEngine`
  - 変異規則: 比較演算子反転（`==` ↔ `!=`, `<` ↔ `>=`, `>` ↔ `<=`, `in` ↔ `not in`）、論理演算反転（`and` ↔ `or`）、戻り値破壊（`return True` ↔ `return False`, `return obj` ↔ `return None`）。
  - サンドボックス実行: 元ソースをバックアップし、一時的に変異コードを適用 ➔ 該当ユニットテストを実行 ➔ テスト失敗時「KILLED（殺傷成功）」、テスト成功時「SURVIVED（生存：盲点）」として記録 ➔ 即時元ファイルへ復元。
- **運用スクリプト (`src/crawler/scripts/run_mutation_testing.py`)**:
  - 引数: `--mode [all|data|code]`, `--threshold [85]`, `--target [module/file]`, `--report [path]`
  - 出力: 変異体総数、殺傷数、生存数、キル率（Mutation Score）、および生存変異体のソース行・内容。
  - Taskfile連携: `task test:mutation`, `task test:mutation-data`, `task test:mutation-code`。

### 6.24 SonarCloud事前検証ローカルガードレール内部設計原則 (Local Sonar Guardrail Internals)
- **高速AST静的解析エンジン (`check_local_sonar.py`)**:
  - Python標準モジュール `ast` を利用し、外部依存なしで実行（1ファイル平均 10〜30ms）。
  - **S3776 認知的複雑度 (Cognitive Complexity) 算定アルゴリズム**:
    - `If`, `For`, `While`, `ExceptHandler` を検知時にベーススコア +1、さらにカレントネスト深度（`nesting_level`）を加算。
    - ブール演算子（`BoolOp`: `and`, `or`）の出現ごとに +1。
    - 早期リターン（`Return`, `Raise`, `Break`, `Continue`）はネストを浅く保つ設計を推奨するため直接の加算は行わない。
    - 関数・メソッド単位でスコアを累積し、閾値（デフォルト15）を超過した場合は関数名、開始行、超過スコア、および寄与した制御構文を行番号付きで報告。
  - **S8786 ReDoS（正規表現バックトラッキング）静的検知アルゴリズム**:
    - コード中の `re` モジュール呼出し（`re.search`, `re.match`, `re.compile`, `re.findall`, `re.sub` 等）のリテラル引数を抽出。
    - 以下の危険パターンを正規表現および構文木走査で検出:
      1. ネストした量指定子: `(a+)+`, `([a-z]*)*` 等
      2. 貪欲マッチの連打: `.*.*`, `.+.*`, `.*[a-z]+.*` 等の曖昧境界
      3. 終端・開始の境界が曖昧な広域マッチ
  - **Git差分検出モード (`--diff`)**:
    - `git diff --name-only origin/master...HEAD` および未コミットの変更ファイルから対象の `.py` ファイルを自動抽出。
    - `tests/`、`migrations/`、`Temp/` 等の除外ディレクトリは `sonar-project.properties` と同様にスキップ。
  - **プッシュ前ガード (`.githooks/pre-push`) 統合**:
    - リモート push 実行時、Issue 番号検証に成功した後、自動的に `python src/crawler/scripts/debug_tools/check_local_sonar.py --diff` を実行。
    - 違反が1件でもあれば exit code 1 で push を拒否。開発者に修正箇所を即時案内。
    - バイパス用環境変数 `SKIP_SONAR_CHECK=1` または `git push --no-verify` をサポート。

### 6.25 GitHub Issue アクセプタンスクライテリアPR制限ゲートウェイ内部設計原則
- **受入基準検証エンジン (`check_issue_criteria.py`)**:
  - `gh issue view <issue_num> --json number,title,body,state` により対象Issueの本文を取得。
  - 正規表現 `^[-*]\s+\[([ xX])\]\s+(.*)$` により Markdown タスクリストチェックボックスを抽出・分類。
  - **検証ルール**:
    1. Issue未紐付け / 存在しない場合: 検出不可エラー (Exit Code 1)
    2. チェックボックス0件の場合: 受入基準未定義エラー (Exit Code 1)
    3. 未チェック項目（`- [ ]`）が存在する場合: 未完了基準一覧を出力しエラー (Exit Code 1)
    4. 全項目チェック済み（`- [x]`）の場合: 成功 (Exit Code 0)
- **GitHub Actions 連携 (`.github/workflows/issue-gate.yml`)**:
  - PRオープン・更新・編集時に、PRに紐づく Issue を照会し、未チェック項目が存在する場合は自動的に PR コメント（未完了基準一覧）を投稿した上で CI を FAIL とし、マージをブロック。
- **Taskfile 連携**:
  - `task pr-check`: カレントブランチの Issue 受入基準をローカル検証。
  - `task pr-create`: 受入基準全件充足を事前検証した上で `gh pr create` を安全に起動。

### 6.22 DBコネクションプールPre-Pingおよび短縮リサイクル原則
- **QueuePoolの死活検出と再接続**: `realestateSettings.py` における `dj_db_conn_pool` の `POOL_OPTIONS` に `'PRE_PING': True` を設定し、チェックアウト時に `SELECT 1` 等の死活検証を自動実行。サーバー側でアイドル切断された接続をチェックアウト時に検知・自動再接続することで、`MySQLdb.OperationalError: (2013, 'Lost connection to server during query')` の発生を大幅に軽減する（※実行中クエリの中断エラー防止等のため、アプリケーション層のリトライ設計と併用）。
- **リサイクル間隔の短縮**: `RECYCLE` 設定を従来の 1800秒（30分）から 300秒（5分）へ短縮する。接続は 300 秒を超過した後の次回 checkout 時に破棄・再作成される。アイドル切断の検知と再接続には `PRE_PING` を併用する。


### 6.26 クローリング実行状況レポート時間粒度拡張および異常クローラー修復内部設計
- **所要時間フォーマット関数 (`format_duration`)**:
  - 秒数を受け取り、`〇時間〇分〇秒`、`〇分〇秒`、`〇秒` の最小表現に整形。
- **実行状況集計拡張 (`run_all_crawlers.py`)**:
  - バッチ開始時 (`batch_start_dt`) および終了時 (`batch_end_dt`) のタイムスタンプを保持し、所要時間を算出。
  - プロセス起動時および回収時に各ジョブの `start_time`、`end_time`、`duration`、`scraped_cnt` を `results` 配列に記録。
  - Slack通知生成時、`db_summary`（会社×種別）と `job_timings` を結合し、件数とともに `(開始: HH:MM:SS, 終了: HH:MM:SS, 所要: 〇分〇秒)` を出力。
- **異常クローラー4件の修復**:
  1. **三井 (mitsui - mansion/kodate/tochi)**: `config/selectors/mitsui.yaml` の `root_xpath` を `//a[contains(@href,'prefecture/') and not(contains(@href,'/store/'))]/@href` に更新し、`getRootDestUrl` で相対リンク `/buy/{section}/prefecture/...` を正しく解決。`baseParser.py` の `_parsePageCore` で `not(contains(...))` および `starts-with(...)` を正確に評価するよう改修。
  2. **東急 (tokyu - tochi)**: `tokyu_routes.py` の開始URLを `https://www.livable.co.jp/kounyu/tochi/select-area/` に変更し、都道府県選択ページから市・区リストへの巡回ルートを確立。
  3. **京王 (keio - mansion)**: CloudFront WAFの制約を回避するため、WP REST API (`get_search_result_sale`) 取得時は `asyncio.to_thread` 経由で `requests.get` を呼び出し、正常にJSONおよびHTMLカード群（36件）を取得可能に修復。
  4. **ミサワ (misawa - invest_kodate)**: 収益・事業用の正式種別コード `bukken_type[]=9` を指定し、OpenSSL 3.0環境に対応するため `_generateConnector` の SSL Context に `DEFAULT@SECLEVEL=1` を設定。
- **種別跨ぎ同件数防止ガード (旭化成 afr)**:
  - `AfrMansionParser` において `専有面積` が存在しない物件を `SkipPropertyException` でスキップ。
  - `AfrTochiParser` において `建物面積` / `間取り` が存在する戸建物件を `SkipPropertyException` でスキップ。

### 6.27 広域クローリング巡回およびTailwind CSS/多段ページネーション修復内部設計
- **大和ハウス (daiwa) ページネーション修復**:
  - Tailwind CSS化（`.pagination`等の旧クラス完全廃止）に伴い、`parseNextPage` において `a[href*="page="]` や現在のページ番号の次番号リンク、または次へ遷移用コンポーネントを検出する汎用抽出ロジックを実装。全81ページ（1,600件以上）の連続巡回を可能とする。
- **大京 (daikyo) ページネーション & 広域化修復**:
  - `parseNextPage` で `.jsPagingNext`, `.result-pager__link`, `a[href*="page="]` をサポートし、2ページ目以降の途絶を解消。
  - `daikyo_routes.py` において東京都（`p13`）限定指定から、全国主要都道府県リストまたは全国検索URLへのパラメータ展開をサポート。
- **京王 (keio) HTTP Referer検証対応**:
  - WP REST API (`get_search_result_sale`) 取得時、CloudFront/WAFの403 Forbiddenを回避するため、`Referer: https://chukai.keiofudosan.co.jp/` をリクエストヘッダに常時設定。
- **三井 (mitsui) & 東急 (tokyu) エリア多段ドリルダウン修復**:
  - 三井: 都道府県エリアページ（`/prefecture/XX/`）から市区案内親ページ（`/city/`）ではなく、各市区個別一覧ページ（`/city/XXXXX/`）を直接抽出して展開するようセレクタを是正。
  - 東急土地: `/select-area/` から愛知県のみでなく、全都道府県の `select-area/` および各市区 `a<city_code>` へ整合性高くドリルダウンするよう修正。
- **アットホーム (athome) 市区町村別多段ページネーション拡張**:
  - 市区町村別の一覧ページを展開後、1ページ目のみで終了せず、各市区の次ページリンク（`parseNextPage`）も順次取得・巡回するよう拡張。

### 6.28 SonarCloudリモート検査・外部API呼び出しの有限時間タイムアウト内部設計
- **背景と課題**:
  - SonarCloud の Quality Gate 状態や未解消課題をリモート API で確認する際、curl コマンド等にタイムアウトが設定されていないため、Windows PowerShell環境やネットワーク遅延時にプロセスが無限待機（ハング）し、バックグラウンドタスクとして滞留し続ける事象が発生していた。
- **専用検証スクリプト (`src/crawler/scripts/debug_tools/check_sonar_remote.py`)**:
  - **ソケット単位の有限時間タイムアウト保証**: `urllib.request.urlopen` に明示的な `timeout` 引数（デフォルト 10.0 秒、CLI オプション `--timeout` で指定可能、最大 10.0 秒まで）を強制設定。ソケットの接続（connect）および読み取り（read）の各操作がそれぞれ指定秒数以内に完了しない場合は `TimeoutError` / `URLError` として即座に終了する。なお、この保証はソケット単位の個別操作に対するものであり、複数の API コールを含む処理全体のエンドツーエンド実行時間を 10 秒以内に収めることを保証するものではない（`_execute_api_get` を複数回呼び出す場合、合計所要時間はタイムアウト値の倍数を超え得る）。
  - **対象指定の柔軟性**: `--pr <pr_number>` または `--branch <branch_name>` を指定することで、対象の Quality Gate ステータス（`project_status`）および未解消課題（`issues/search`）を安全に照会可能。
  - **出力形式とエラーハンドリング**:
    - 通常モードでは人間が視認しやすいフォーマットで Quality Gate の OK / ERROR 判定およびメトリクス一覧を出力。
    - `--json` フラグにより構造化 JSON 出力をサポート。
    - タイムアウト発生時、HTTP エラー時、または Quality Gate 不合格時は適切なエラーメッセージを出力し非ゼロの終了コードで終了。終了コード対応表:
      - `Exit Code 0`: 成功（Quality Gate PASS / OK）
      - `Exit Code 1`: Quality Gate 不合格（FAIL / ERROR）または HTTP / API 接続エラー
      - `Exit Code 2`: タイムアウト発生（SonarTimeoutException）
  - **curl コマンド実行規約の制定**:
    - シェルから直接 curl を呼び出す場合は必ず `--max-time 10 --connect-timeout 5` を付与することを義務付け、生 curl のタイムアウトなし実行を禁止。

### 6.29 ログ構造化およびHTMLタグ断片漏洩防止内部設計 (Issue #312)
- **背景と課題**:
  - クローラー実行時、レスポンスボディに含まれる改行コード付きの生HTML（404/500エラーページ等）がそのまま出力された結果、Google Cloud Loggingの標準出力パーサーによって複数行に分割され、末尾の `</body></html>` 等のタグ断片が単体ログエントリとして記録される事象が発生していた。
  - また、一部のモジュール（`package.api.__init__`）でプレーンテキストの二重StreamHandlerがルートロガーに追加され、構造化JSONログとテキストログの重複や非構造化出力が生じていた。
- **改修内容**:
  1. **`LoggingMiddleware` のボディサニタイズ (`package.api.middleware`)**:
     - `_sanitize_log_body` メソッドを新設し、ログ出力前の `data`/`text` について改行・連続空白を単一スペースへ圧縮（1行化）およびクランプ（1000文字）。これによりGCP Cloud Loggingでの複数行分割・タグ単体出力を物理的に根絶。
  2. **`api_logger.get_logged_body_preview` のサニタイズ強化 (`package.utils.api_logger`)**:
     - APIリクエスト・レスポンスのプレビュー文字列抽出時、改行・連続空白を圧縮して出力するよう改修。
  3. **二重ハンドラの排除 (`package.api.__init__`)**:
     - `package/api/__init__.py` において標準の非構造化 `StreamHandler` / `FileHandler` を追加していた箇所を廃止し、`logging_config.configure_logging()` による統一構造化ロガー設定へ統合。
  4. **単体・構造化ログテストの拡充 (`tests/unit/test_middleware.py`, `tests/unit/test_logging_structure.py`)**:
     - 改行を含むHTML文字列が正しく1行化され、複数行分割されないことを担保するアサーションテストを追加。

### 6.30 CI/CD高速化・Dockerキャッシュ最適化・重複テスト排除内部設計 (Issue #368)
- **背景と課題**:
  - `Dockerfile` のレイヤー順序において `COPY src/` が `RUN playwright install --with-deps chromium` より前に記述されていたため、コード変更コミットごとにブラウザおよび apt 依存パッケージの再インストール（約5分30秒）が GHA マトリクスジョブ全件で重複発生していた。
  - `sonar.yml` が `test.yml` とは独立して Docker ビルド、DB 起動、全件 pytest を実行しており、SonarCloud ジョブだけで 10〜15 分を消費していた。
  - `test.yml` の `unit` および `mutation` ジョブにおいて不要な MySQL コンテナ起動・マイグレーション待ち（約1分15秒）が発生していた。
  - `review-gate.yml` が CodeRabbit の commit status 完了イベントを検知できず、初期判定で `pending` となった Gate が永久放置される事象が発生していた。
- **改修内容**:
  1. **`Dockerfile` レイヤーキャッシュ最適化**:
     - `RUN playwright install --with-deps chromium` を Poetry 依存インストール（`poetry install`）直後に移動し、`COPY config/` および `COPY src/` をその後に配置。
     - コード変更時にブラウザ依存層がキャッシュヒットし、Docker ビルドを 5秒以内に完了させる。
  2. **`review-gate.yml` のトリガー拡充**:
     - `workflow_run.workflows` に `"Parser Tests"` および `"SonarCloud Analysis"` を追加。
     - 長尺のテストや静的解析が完了した時点で Review Gate が自律再評価され、CodeRabbit 完了状態を検知して Gate を最新化する。
  3. **`test.yml` と `sonar.yml` のカバレッジ共有と重複排除**:
     - `test.yml` のテスト実行でカバレッジ成果物（`coverage.xml`）を出力し、GHA アーティファクトとして保存。
     - `sonar.yml` は重複した Docker ビルド・テスト再実行を廃止し、カバレッジ成果物を読み込んでスキャンのみを実行（所要時間を 1〜2 分に短縮）。
  4. **マトリクスジョブの DB 起動条件分岐**:
     - `test.yml` において、`needs_db: true` のジョブ（`integration`, `ml-pipeline` 等）のみ MySQL 起動とマイグレーションを実行し、DB 不要な `unit` および `mutation` では起動をスキップ。
  5. **ローカルシフトレフトコマンド整備 (`Taskfile.yml`)**:
     - `task ci:precheck` を新設し、Ruff、Semgrep、Unit Tests、PR Mutation スコア（80%）を手元でワンステップ検証可能にする。

### 6.31 パーサー未取得項目のダミー・推測値フォールバック全廃内部設計 (Issue #400)
- **背景と課題**:
  - `misawaParser`, `mitsuiParser`, `nomuraParser`, `sumifuParser`, `tokyuParser` において、対象ページに記載がない場合に空文字や `None` ではなく、固定値（"-"）や推測値（"相談", "即時", "仲介", "所有権", "可", "不要", "不明"）を代入・返却していた。
  - これにより、DB内に事実と異なる推測データが永続化され、検索・フィルタリングや価格推定MLモデルの学習・特徴量に歪みを生じさせていた。
- **改修内容**:
  1. **`misawaParser`**:
     - `_parseNeighborhood`, `_parseSchoolDistrict`, `_parseTransactionType`, `_parseUrbanPlanning`, `_parseKakuninBango`, `_parseSetback`, `_parseBiko`, `_parsePrivateRoadFee` の `or "-"` を `or ""` に変更。
     - `_parseTochikenri_I` の `or "所有権"` を撤廃し、未取得時は `""`。
     - `_parseDeliveryDate_I` の `or "即時"` を撤廃し、未取得時は `""`。
     - `_parseTransactionType_I` の `or "仲介"` を撤廃し、未取得時は `""`。
  2. **`mitsuiParser`**:
     - `_parsePropertyDetailPage` における `item.kadobeya = "-"` を `item.kadobeya = item.saikouKadobeya` に改修。
     - `_parseKouzou`, `_parseKanriKeitaiKaisya`, `_parseSaikouKadobeya`, `_parseKenchikuJoken`, `_parseChimoku`, `_parseYoutoChiiki`, `_parseKuiki`, `_parseKokudoHou` の `specs.get(..., "-")` を `specs.get(..., "")` に変更。
     - `_parseSetudouDetails` における `douroKubun`, `douroMuki` の初期値を `"-"` から `""` に変更。
     - `_parseKouzouFromKaisuKouzou` の `"-"` 返却を空文字返却に変更。
  3. **`nomuraParser`**:
     - `_parseCurrentStatus` の `or "不明"` を撤廃（`specs.get("現況", "")`）。
     - `_parseHikiwatashi` の `or "相談"` を撤廃。
     - `_parseTorihiki` の `or "仲介"` を撤廃。
     - `_parsePropertyDetailPage` (土地) における `item.kaisuStr = "-"` を `item.kaisuStr = ""` に変更。
     - `_parseHikiwatashiInvest` のデフォルト `"即時"` を撤廃。
     - `_parseTorihikiInvest` のデフォルト `"仲介"` を撤廃。
     - `_parseKouzouInvest` のデフォルト `"不明"` を撤廃。
  4. **`sumifuParser`**:
     - 各パーサーの `_parseChiikiChiku`, `_parseBoukaChiiki`, `_parseSonotaChiiki`, `_parseMadori`, `_parseCurrentStatus`, `_parseKouzou`, `_parseChikunengetsuStr`, `_parseTochikenri`, `_parseTochiMensekiStr`, `_parseSaikou`, `_parseKadobeya`, `_parseKanriKeitai`, `_parseKanriKaisya`, `_parseKaisuStr`, `_parseKenchikuJoken`, `_parseChimoku`, `_parseSetsudou`, `_parseYoutoChiiki`, `_parseKokudoHou`, `_parseChisei`, `_parseChimokuChisei`, `_parseKaisuKouzou` で未取得時に返却されていた `"-"` をすべて空文字 `""` に統一。
  5. **`tokyuParser`**:
     - `_parseDouroKubun`, `_parseChisei`, `_parseBoukaChiiki`, `_parseSonotaChiiki`, `_parseKenchikuJoken` の未取得時 `"-"` を `""` に変更。
     - `_parseSaikenchiku` において、備考に「再建築不可」がない場合に「可」を推測返却していた処理を撤廃し、明示されていない場合は `""` を返却。
     - `_parseKokudoHou` において、備考に「国土法」がない場合に「不要」を推測返却していた処理を撤廃し、明示されていない場合は `""` を返却。

### 6.29 Cloud Run Jobs 内部ルーティング自律インプロセス実行および旧Cloud Functions URL完全撤廃内部設計
- **`ApiAsyncProcBase` 内部ルーティング改善 (`src/crawler/package/api/api.py`)**:
  - `_handle_local_execution`: `IS_CLOUD` による一律ガードを撤廃し、`ApiRegistry` に `target_class` が登録されている場合は環境変数問わず同一プロセス内の別スレッド（`run_in_new_loop`）で直接実行する。
  - `_getUrl`: 廃止済みの旧 Cloud Functions ドメイン（`https://us-central1-sumifu.cloudfunctions.net`）へのフォールバックを完全撤廃し、`os.getenv("API_BASE_URL", "http://127.0.0.1:8000")` に統一。
- **価格推定および運用ツールにおける旧 URL 参照の根絶**:
  - `src/crawler/package/ml/predict.py` (`get_api_base_url`): `EVALUATION_API_URL` 未設定時の参照先を `http://localhost:8000/api/evaluation/predict/` に統一。
  - `src/crawler/scripts/debug_tools/evaluate_all_properties.py`: 同様に旧 Cloud Functions URL への参照を完全排除。

### 6.30 タスクアレイ並列分散クローリング全件統合レポート可視化内部設計
- **タスク実行結果モデルの拡張 (`CrawlerTaskExecution`)**:
  - `results_json = models.JSONField(default=list, blank=True)` フィールドを追加し、各タスクが実行した全ジョブの詳細結果（会社、種別、ステータス、新規件数、所要時間、エラー内容）を永続化。
  - `execution_id = models.CharField(max_length=128, blank=True, default="", db_index=True)`（migration 0056、Issue #536）に Cloud Run の実行名 `CLOUD_RUN_EXECUTION` を記録し、同日の別実行の行と区別する。一意制約は `(execution_date, task_index, execution_id)` とし、`record_task_start()` の `update_or_create` ルックアップにも `execution_id` を含めて、同日に重なって実行された別実行の行を上書きしない。Cloud Tasks 経由の単一ジョブ実行（`main.execute_crawl_task`）は、ディスパッチャーがペイロードで渡す `execution_id` / `task_index` / `task_count`（1 ディスパッチにつき 1 つの実行 ID と連番。`gcp_parallel_execution_design.md` §4）で行を登録し、省略時は単独実行（`get_execution_id()`、無ければ `cloud-tasks-<uuid>`、0/1）として登録する。別ジョブで起動する ML パイプラインのバリア点検（`run_ml_pipeline.verify_barrier_completion`）はクローラーの実行 ID を知り得ないため、対象日の行を `execution_id` ごとにまとめ、空でない `execution_id` のうち、実行の開始時刻（その実行の行の最小 `created_at`）が最も新しい実行に絞り込む（`_latest_execution_tasks`。行の登録順では判定しない）。空 ID の行（別実行同士で上書きされ得る）と単独実行 `cloud-tasks-*` の行（日次クロール全体を表さない）は評価対象外とし、行が存在するのに識別可能な実行 ID が無い場合は判定不能として `False` を返す。`max(task_count)` が 0 以下なら不正として `False` を返し、`range(max(task_count))` のうち未登録の `task_index` があれば未完了として `False` を返し、全件登録済みの場合のみ完了率を判定する。未完了・未登録タスクは `task_index` で報告する。
- **個社クローラー実行状況レポート出力の透明化 (`run_all_crawlers.py`)**:
  - タスクアレイ実行時（`task_count > 1`）、サマリー表示を `総ジョブ数: {len(CRAWL_JOBS)} (Task {task_index}/{task_count} 担当: {len(target_jobs)}, 成功: {success}, 失敗: {failed})` に改修し、担当件数と全体件数を明示。
  - タスクアレイのワーカータスク（`task_index > 0`）による重複サマリー発報を抑制し、Coordinator での統合通知を主軸とする。
- **ML Pipeline Job による全タスク結果統合＆Slack発報 (`run_ml_pipeline.py`、Issue #549)**:
  - クローラージョブ終了後に起動する ML Pipeline Job が、最新クローラー実行（`_latest_execution_tasks()`）の全 `CrawlerTaskExecution` をクエリし、全89ジョブの実行状況を合算集計（§6.10.1.1）。クローラージョブの Coordinator は他タスクの完了を待機しない。
  - 全タスクの成功件数、失敗件数、異常クローラー一覧、および過去24時間の新規取得件数内訳を集約した「全体統合クローリング実行状況レポート」を Slack に送信。タスク未完了やタイムアウトが発生した場合はそのタスク番号と未完了ジョブも明記し、全ジョブの稼働実績を100%可視化する。

### 6.31 積水ハウスAkamai TLS抑止・和暦築年月および階数パース内部設計
- **TLS Session Ticket抑止 (`ApiAsyncProcBase._generateConnector`)**:
  - `ctx = ssl.create_default_context()` に対して `ctx.options |= ssl.OP_NO_TICKET` を設定。これにより Akamai CDN / Bot Manager による ClientHello の TLS セッションチケット検証による 403 Forbidden 遮断を解消。
- **和暦築年月対応 (`package.utils.converter.parse_chikunengetsu`)**:
  - 西暦パターン `(\d{4})[年/\.-](\d{1,2})` に加え、和暦パターン `(昭和|平成|令和)(\d{1,2}|元)年(?:(\d{1,2})月)?` を判定し、年オフセット（昭和: 1925, 平成: 1988, 令和: 2018）から `datetime.date` を生成。
- **積水マンションパーサー拡張 (`SekisuiMansionParser`)**:
  - 築年月キーに `"完成時期（築年月）"` を追加。
  - `"構造・階数"`（例: `SRC11階建て`）および `"所在階"`（例: `6階`）から正規表現で地上階数 (`floorType_chijo`)、地下階数 (`floorType_chika`)、所在階 (`floorType_kai`) を分解。
- **モデル定義のバリデーション許容性 (`SekisuiMansion`)**:
  - `chikunengetsu`, `floorType_chijo`, `floorType_chika`, `floorType_kai` などの属性に `blank=True` を設定し、一部フィールド欠損時にも Django バリデーションエラーによる全件スキップを防止。

### 6.32 MySQL 認証プラグイン標準化 & TLS 接続内部設計 (Issue #572)
- **非推奨認証フラグの撤廃**:
  - `terraform/database.tf` から `default_authentication_plugin = "mysql_native_password"` を削除。
- **ProxySQL バックエンド TLS 暗号化**:
  - `terraform/proxysql.tf` の `mysql_servers` において `use_ssl=1` を指定。
  - Cloud SQL への接続に TLS ハンドシェイクを強制し、`caching_sha2_password` の完全認証を RSA 公開鍵交換不要で疎通。
- **ユーザー認証プラグイン更新**:
  - Cloud SQL ユーザー（`sumifu`, `monitor`）の認証方式を `caching_sha2_password` に移行。

### 6.34 Cloud Run Executions 照会耐障害性およびスペックノイズ除外内部設計 (Issue #634)
- **Cloud Run Executions 403 回避フォールバック (`ensure_resources_stopped.py`)**:
  - `_get_active_cloud_run_executions` の REST API フォールバックにおいて、`jobs.list` 取得時に `HTTP 403: run.jobs.list denied` 等の非200レスポンスが返された場合でも即座にエラー中断せず、`job_prefixes`（環境サフィックス付き候補含む）から構築したジョブ一覧に対して直接 `https://run.googleapis.com/v2/projects/{project_id}/locations/{region}/jobs/{job_name}/executions` を照会。
  - いずれかのジョブで実行中（`completionTime` および `cancelled` が未設定）の Execution が存在するかを安全に判定し、不必要な停止スキップアラートや停止不能を防止。
- **Crawler Runner サービスアカウント IAM 権限強化 (`terraform/iam.tf`)**:
  - `google_project_iam_member.crawler_runner_run_viewer`（`roles/run.viewer`）を追加し、Cloud Run ジョブ・実行状態の参照権限を確実に付与。
- **パーサースペック解析におけるフッター・ナビゲーションノイズ除外 (`ParserBase`)**:
  - `_is_noise_container(tag)` 判定ヘルパーを `ParserBase` に実装。
  - `footer`, `nav`, `.footer`, `#footer`, `.footerLinks`, `.sidebar`, `.recommend` 等のタグまたはクラス名配下に存在する要素を `_ingest_tr_specs`, `_ingest_dl_specs`, `_ingest_table_row_specs` の走査対象から除外。
  - ホームズ等のフッターナビ（利回りバナー、投資物件ナビゲーション）がスペック辞書に混入して `PropertyTypeDetector` が誤爆する現象を根絶。

### 6.34 クローラー4時間枠・一覧価格厳格抽出・athome拡張・タイムアウト発報内部設計 (Issue #635)
- **クローラータイムアウト4時間 (14400s) 延長とパイプライン連動**:
  - `terraform/variables.tf`: `crawler_timeout` default を `"14400s"`、validation 上限を `14400` に更新。
  - `terraform/scheduler.tf`: `ml_pipeline_job_scheduler` の cron を `"10 20 * * *"` (20:10 UTC / JST 05:10)、`safety_net_hourly_scheduler` を `"0 17-23 * * *"` に変更。
  - `terraform/database.tf`: バックアップ開始時刻を `"22:00"` (22:00 UTC / JST 07:00) に変更。
  - `src/crawler/scripts/ensure_resources_stopped.py`: `DEFAULT_HUNG_THRESHOLD_SEC` を 15000s (14400s + 600s) に変更。
  - `src/crawler/scripts/ops/run_pipeline.py`: `DEFAULT_TIMEOUT_SEC` を 14400.0 に変更。
- **アットホームのエリア拡大および並行度向上**:
  - `src/crawler/routes/athome_routes.py`: 開始 URL を東京 (`tokyo/city/`) だけでなく埼玉 (`saitama/city/`)、神奈川 (`kanagawa/city/`)、千葉 (`chiba/city/`)、愛知 (`aichi/city/`) へ展開。
  - `src/crawler/package/api/athome.py`: `DETAIL_PARARELL_LIMIT` を 1 から 3 へ引き上げ。
- **一覧カード価格抽出の厳格化と差分スキップ正常化**:
  - `src/crawler/package/parser/baseParser.py`: `_extract_card_price` において、カード内テキストから安易な数字を拾わず、単位「万円」「円」の表記を持つ正規表現（100万円以上）のみを価格として抽出。駅徒歩分数や階数・築年数の誤認を排除。
  - 各パーサーの一覧抽出ロジックで物件カードの価格要素を正確に捕捉し、既存物件の差分スキップ（キャッシュ確認）を100%機能させる。
- **タイムアウト・異常終了時の Slack 即時発報**:
  - `src/crawler/scripts/ops/run_pipeline.py`: `TimeoutError` や異常終了の捕捉箇所で `send_crawling_summary_alert` / `send_dev_report` を呼び出し、未完走タスク・エラー詳細を Slack へ即座に通知。

### 6.35 詳細取得非同期並行化・差分TTL30日・タイムアウト5時間枠・DB保護内部設計 (Issue #692)
- **詳細取得非同期並行化 (`src/crawler/package/api/api.py`)**:
  - `_handle_local_execution`: 直列同期待機（`t.join(1.0)`）を解消し、`asyncio.to_thread` を用いた非同期実行へ変更。呼出元の `_callApi` / `_fetchWithEachSession` のセマフォ制御下で、最大 `CLOUD_DETAIL_CONCURRENCY`（デフォルト 2）の並行数で安全に詳細パース・保存を実行。
  - プロセス内でのスレッド生成・DBコネクション破棄（`close_old_connections()` / `connections.close_all()`）を確実に担保し、DB接続リークを防止。
- **プロセス並行度抑制 (`src/crawler/scripts/ops/run_all_crawlers.py`)**:
  - `parse_args` の `default_parallel` を 35 から 6 に抑制。Cloud Run 8タスク同時稼働時の最大DB接続数を ProxySQL バックエンド上限（50）未満に制限。
- **差分クロール TTL 14日設定 (`src/crawler/package/api/differential.py`, `src/crawler/package/api/api.py` - Issue #1415 で 30日 ➔ 14日へ短縮)**:
  - `DIFFERENTIAL_TTL_DAYS` のデフォルトおよび `filter_differential_items` の `ttl_days` デフォルトを `14` に設定。
  - 一覧カードから抽出された価格がDB既存価格と一致しかつ最終詳細取得（`last_detail_fetched_at`）から14日以内の物件は詳細アクセスを完全にスキップ。
- **クローラータイムアウト5時間 (18000s) 延長とパイプライン連動**:
  - `src/crawler/scripts/ops/run_all_crawlers.py`: `timeout_sec` のデフォルトを 18000 に変更。
  - `src/crawler/scripts/ops/run_pipeline.py`: `DEFAULT_TIMEOUT_SEC` を 18000.0 に変更。
  - `src/crawler/scripts/ensure_resources_stopped.py`: `DEFAULT_HUNG_THRESHOLD_SEC` を 18600.0 (18000s + 600s) に変更。
  - `terraform/variables.tf`: `crawler_timeout` default を `"18000s"`、validation 上限を `18000` に更新。
  - `terraform/variables.tf`: `ml_pipeline_schedule_cron` default を `"10 21 * * *"` (21:10 UTC / 06:10 JST) に変更。
  - `terraform/database.tf`: バックアップ開始時刻 `start_time` を `"23:00"` (23:00 UTC / 08:00 JST) に変更。

### 6.36 MLパイプラインの学習スキップオプション・GCSモデル永続化同期およびジョブタイムアウト2時間延長内部設計 (Issue #698)
- **背景と課題**:
  - 日次の ML パイプライン実行（`run_ml_pipeline.py`）において、全体1時間（3600秒）枠のうち約42分をモデル再学習（`train.py`）が占有し、後続のバルク価格推定（`run_bulk_ml_evaluation.py`）がタイムアウトで途中終了する事象が発生していた。
  - 毎日モデルを再学習する必要はなく、通常運用では推論のみを実行可能とし、かつコンテナ再起動時にも最新学習済みモデルが消失しないよう GCS 経由でのモデル同期が必要となった。
- **改修内容**:
  1. **学習スキップオプション (`run_ml_pipeline.py`)**:
     - `--skip-train` CLI フラグおよび環境変数 `ML_PIPELINE_SKIP_TRAIN=true` を新設。
     - オプション指定時は Step 2/5 (ML Model Re-Training) をスキップし、Step 3/5 (Bulk ML Evaluation) を即時開始。
  2. **GCSモデル同期ユーティリティ (`package/utils/storage.py`, `package/ml/train.py`, `package/ml/predict.py`)**:
     - `ObjectStorageManager` に `upload_file(local_path, key)` および `download_file(key, local_path)` メソッドを整備。
     - `train.py` 完了時に `models/` 配下のすべての `*.joblib` を GCS `ml_models/` プレフィックスへアップロード。
     - `predict.py` または `run_ml_pipeline.py` において、ローカルの `models/` にモデルが存在しない場合は GCS から一括ダウンロードして推論を実行。
  3. **タイムアウト2時間 (7200s) 延長とバックアップ連動 (`terraform/cloud_run_job.tf`, `terraform/database.tf`)**:
     - `cloud_run_job.tf`: `ml_pipeline_job` の `timeout` を `"7200s"` に更新。
     - `database.tf`: Cloud SQL 自動バックアップ `start_time` を `"23:30"` に変更（ML 最遅終了 21:10 UTC + 7200s = 23:10 UTC より後）。
     - `test_crawler_timeout_4h_635.py`: バックアップ時刻アサーション（`start == 23 * 3600 + 1800`）を更新。

### 6.37 バルクML価格推定処理の高速化とDB・N+1ボトルネック解消内部設計 (Issue #704)
- **背景と課題**:
  - `run_bulk_ml_evaluation.py` の実行時、一次判定通過物件の重複検知（`find_duplicate_property`）において、比較対象候補 50 件ごとに `_get_real_property(cand)` が呼ばれ、都度 DB クエリ（N+1）が同期発行されていた。
  - これにより DB 往復待機（I/Oブロック）が CPU / メモリの大半を遊ばせ、推定処理全体の遅延要因（1000件で10分以上）となっていた。
- **改修内容**:
  1. **実物件レコード取得のインメモリキャッシュ (`package/utils/deduplication.py`)**:
     - `_get_real_property(eval_rec)` にプロセス内辞書または LRU キャッシュ（`_REAL_PROPERTY_CACHE` または `functools.lru_cache` 相当）を導入。
     - 同一 `(company, property_type, property_id)` に対する DB クエリを1回のみとし、2回目以降はキャッシュから即時取得して N+1 クエリを根絶。
     - 呼び出し元から `prop_b` が渡された場合は DB クエリ自体を完全にバイパス。
  2. **未処理物件走査の最適化 (`scripts/ops/run_bulk_ml_evaluation.py`)**:
     - `_filter_unprocessed_items` において、`existing_eval_map` に登録済みの URL を用いて、不要な重複 ORM インスタンス生成を抑制。
  3. **整合性およびテスト検証**:
     - 既存の `test_deduplication.py` および新規ベンチマーク/ユニットテストによる機能検証。

### 6.38 不整合物件 (needs_parser_fix) の分散再クローリングバッチ & 掲載終了連携内部設計 (Issue #735)
- **背景と課題**:
  - `validate_data.py` やクローリング時のリアルタイム検証で `needs_parser_fix=True` が付与された異常物件は、パーサー改修後やサイト仕様変更後に再クローリングして最新化・正常化する必要がある。
  - 通常の全件巡回 API とは異なり、異常物件のみをピンポイントで再取得し、正常取得時には `needs_parser_fix=False` を解除し、掲載終了（404・販売終了）時には `is_published=False` / `delisted_at=now()` を反映する仕組みが求められる。
  - また、対象が数千件規模に及ぶ場合でも、通常クローラーと同等の並列度（Cloud Run Jobs タスクアレイ 8 並列、プロセス内並行数 3）で安全・高速に分散実行できる必要がある。
- **改修内容**:
  1. **詳細パース基底クラスにおける掲載終了検知 (`package/api/api.py: ParseDetailPageAsyncBase`)**:
     - `_treatPage()` において `is_skipped`（`ListingEndedException` / `SkipPropertyException`）検知時、`PropertyEvaluation` の `is_published=False`, `delisted_at=timezone.now()`, `needs_parser_fix=False` を更新・保存。
  2. **分散再クローリングバッチ (`scripts/maintenance/recrawl_anomalies.py`)**:
     - `PropertyEvaluation.objects.filter(needs_parser_fix=True, is_published=True)` を走査。
     - Cloud Run Jobs タスクアレイ環境変数（`CLOUD_RUN_TASK_INDEX`, `CLOUD_RUN_TASK_COUNT=8`）および CLI オプション（`--task-index`, `--task-count`）による Modulo 分割（`property_id % task_count == task_index`）でタスク毎の担当物件を決定論的に抽出。
     - プロセス内並行数は通常クローラーと完全同一の `DETAIL_PARARELL_LIMIT = 3`（`CLOUD_DETAIL_CONCURRENCY` / `--concurrency` で上書き可能）でセマフォ制御。
     - 各物件の URL から `UrlRouter.create_parser(url)` でパーサーを動的解決し、詳細ページを取得・保存。
     - 正常取得時は既存の `_validate_and_tag_property_integrity()` により `needs_parser_fix=False` を解除。
  3. **再巡回専用 Cloud Run Job ＆ Cloud Workflows オーケストレーション (Issue #738)**:
      - **Cloud Run Job (`realestate-recrawl-anomalies-${var.environment}`)**:
        - タイムアウト上限は通常クローリングと完全同期の 5時間（`18000s`）。
        - 実行コマンド: `["python", "src/crawler/scripts/maintenance/recrawl_anomalies.py"]`
        - ProxySQL（VPC内部 10.0.0.10:6033）経由での安全な DB アクセス。
      - **Cloud Workflows (`realestate-recrawl-anomalies-pipeline-${var.environment}`)**:
        - `daily_pipeline.yaml` の堅牢運用パターンを踏襲:
          - Step 1: ProxySQL VM インスタンス自動起動
          - Step 2: systemd デーモン受付待機（25秒）
          - Step 3: Cloud Run Job 実行 & 5時間上限ポーリング監視（一時的 API 障害時のリトライ耐性付き）
          - Step 4: タイムアウト時能動キャンセル（`executions.cancel`）
          - Step 5: 二重 try-except による ProxySQL VM 停止の絶対保証（放置課金防止）
        - 実行時引数オーバーライド（`concurrency`, `limit`, `taskCount`）に対応。

---

## 7. 参照ドキュメント

- [データベース定義書 (Database Schema)](database_schema.md): 完全なテーブル・カラム定義
- [デプロイ時イメージ管理内部設計書](deploy_image_lifecycle_internal_design.md): deploy-production ワークフローにおけるステップ順序・Prune仕様 (Issue #593)
- [MySQL認証プラグイン移行内部設計書](mysql_auth_plugin_migration_internal_design.md): caching_sha2_password 移行・Terraform差分仕様 (Issue #572)
- [API構造ドキュメント (API Structure)](api_structure.md): エンドポイント構造と処理フロー
- [SonarGuardrail運用ガイド](../implementation/sonar_guardrail_guide.md): VSCode設定およびコーディングパターン集

---

**最終更新**: 2026年10月2日  
**バージョン**: 3.3 (本番デプロイ時イメージ管理・プルーニング安全化内部設計追記)







## 保存後データ品質チェックの共通化 (Issue #741)
- `package.utils.data_validator.tag_property_integrity` を単件保存・バッチ保存(`_afterRunProc`)の保存後に共通呼び出しし、NGなら `PropertyEvaluation.needs_parser_fix=True` (auto_heal_parsers 対象)、OKなら解消する。
- `PropertyDataValidator` は全ページ必須項目(物件名・住所・交通)、居住用(mansion/kodate)の間取り・築年月の欠損をNG判定する。

## 掲載終了・リダイレクト画面検知の適正化 (Issue #747)
- **アットホーム (`athomeParser.py`)**:
  - Playwright/DOM取得時の中間画面（タイトルに `【アットホーム】認証中` を含む、または `認証中` でスペックテーブル不在）を `ListingEndedException` として検知し、パース失敗（`StrictExtractionFailed`）による ERROR ログ出力を防止。
- **パナソニック ホームズ / リアリエ (`rearieParser.py`)**:
  - 物件終了時にトップページへリダイレクトされる仕様（タイトルに `- パナソニック ホームズ株式会社 - Panasonic` を含み、物件スペック `dl.table-view` 不在）を `ListingEndedException` として検知し、安全に掲載終了ステータスへと遷移させる。

## URLルーター網羅性と未解決ドメインの解消 (Issue #746)
- **大京穴吹不動産 (`daikyoParser.py`)**: `daikyo-anabuki.co.jp/buy/detail/` から `DaikyoMansionParser`, `DaikyoKodateParser`, `DaikyoTochiParser` を動的解決。
- **みずほ不動産販売 (`mizuhoParser.py`)**: `mizuho-re.co.jp/investors/` から `MizuhoInvestmentParser`, `mizuho-re.co.jp/buyers/` から Mansion/Kodate/Tochi パーサーを解決。
- **大和ハウスリアルエステート (`daiwaParser.py`)**: `dh-realestate.co.jp/buy/` から `DaiwaMansionParser`, `DaiwaKodateParser`, `DaiwaTochiParser` を解決。
- **東急リバブル (`tokyuParser.py`)**: 提携サイト `sumikae.ttfuhan.co.jp/` および投資用URL `/fudosan-toushi/` をカバー。
- **小田急不動産 (`odakyuParser.py`)**: `/invest/` から `OdakyuInvestmentParser`, その他各物件種別パーサーを解決。
- **電鉄系・ハウスメーカー系**: 京王 (`chukai.keiofudosan.co.jp`), 京急 (`keikyu-sumai.com`), 京成 (`keisei-land.co.jp`), 住友林業 (`suminavi.com`), アットホームその他 (`athome.co.jp/buy_other/`) を `ROUTES` に登録し未解決URLを根絶。

## 再クローリング時公開終了物件の不整合フラグ維持およびML学習データからの不整合物件除外 (Issue #773)
- **公開終了検知時のフラグ維持制御 (`ParseDetailPageAsyncBase._treatPage`)**:
  - `is_skipped=True` 検知時、`PropertyEvaluation` の `needs_parser_fix` を一律で `False` に上書きしていた処理を改修。既存レコードの `needs_parser_fix` が `True` の場合はその値をそのまま維持し、パーサー改修・原因追跡の監査性を保証する。
- **MLストリーミングデータローダーの除外キャッシュ (`data_loader.py`)**:
  - `get_evaluation_and_duplicate_caches()` において、`PropertyEvaluation` から `needs_parser_fix=True` または `data_quality_issue` が空でない（不整合検知済み）URLを `invalid_urls` として抽出。
  - `duplicate_urls`（重複物件URL）と `invalid_urls` を統合した `excluded_urls` を構築し、各モデルからの軽量レコード収集（`_collect_lightweight_records_for_ptype`）時にスキップさせることで、異常データによるモデル汚染を完全に遮断する。

## 6.32 指定サイト・種別絞り込みクローリングおよび不要コンテナ起動抑制内部設計 (Issue #801)
- **ジョブフィルタリングの拡張 (`package/utils/crawl_jobs.py`)**:
  - `filter_crawl_jobs(jobs, *, sites=None, company=None, property_type=None)` において、カンマ区切りによる複数サイト（`company="sumifu,mitsui"`）および複数種別（`property_type="mansion,kodate"`）のAND組み合わせフィルタを完全サポート。
- **タスク分散と動的タスク数計算 (`package/utils/task_distribution.py`)**:
  - 対象ジョブ件数と指定タスク数に基づく安全な割り当て。
  - `distribute_jobs(jobs, task_index, task_count)` において、割り当てジョブ数が0件の場合は空リストを返却。
- **コンテナ内ゼロジョブ即時正常終了 (`scripts/ops/run_pipeline.py` & `run_all_crawlers.py`)**:
  - `run_pipeline.py` の `main()` において、引数 `--company` / `--property-type` を受け取り。
  - Step 0（ProxySQL起動やDBマイグレーション）の実行前に、自タスク番号（`task_index`）の担当ジョブが存在するか判定。
  - 担当ジョブが0件の場合、「`Task {task_index}/{task_count}: 対象ジョブが0件のため即座に正常終了します。`」とログ出力し、リソース起動処理を行わずに `sys.exit(0)`。
  - これにより、意図せず立ち上がった余剰コンテナは数ミリ秒でExit 0し課金とリソース消費を防止。
- **Cloud Workflows オーケストレーション (`terraform/workflows/daily_pipeline.yaml`)**:
  - `args` より `company` / `propertyType` / `taskCount` を受け取る。
  - 引数が渡された場合、`runCrawlerTasks` の `containerOverrides` の `args` に `--company=${company}`、`--property-type=${propertyType}` を付与。
  - また、引数がある場合は `taskCount` を動的に制限（`min(target_task_count, 8)`）し、対象外のコンテナをそもそも起動させない。
- **日次MLパイプラインの学習スキップ標準化**:
  - 日次実行における `run_ml_pipeline.py` 呼び出し引数に `--skip-train` を反映（または環境変数 `ML_PIPELINE_SKIP_TRAIN=true`）。日次はバルク推論とお宝通知のみを実行し、学習は月次スケジュールに委譲。

## 6.33 日次定常巡回におけるポータル除外とタスク数動的最適化設計 (Issue #813)
- **Cloud Scheduler 定義 (`terraform/scheduler.tf`)**:
  - `crawler_daily_trigger` のリクエストペイロード `argument` に `"skipPortals": true` を追加。
- **Cloud Workflows 定義 (`terraform/workflows/daily_pipeline.yaml`)**:
  - `initVars`: `skipPortals` 引数（デフォルト: `true`）を取得。
  - `buildCrawlerArgs`:
    - `skipPortals == true` の場合、`crawlerArgs` に `"--skip-portals"` を追加。
    - `checkTaskCount`: `explicitTaskCount` 未指定時、`company/propertyType/sites` が指定されておらず、かつ `skipPortals == true` の場合は `effectiveTaskCount = 5` を設定（Task 0〜4 のみ起動し、ポータル担当の Task 5〜7 を起動抑止）。
  - `runMLAndEstimation`:
    - `skipPortals == true` の場合、ML Pipeline ジョブの引数に `"--skip-portals"` を渡す。

## 6.34 Cloud定期実行ポータル完全除外および件数規模順優先処理内部設計 (Issue #985)
- **Cloud実行環境判定およびポータルスキップ自動解決 (`package/utils/crawl_jobs.py`)**:
  - `is_cloud_environment()` ヘルパー関数を提供（`IS_CLOUD=true` または `CRAWL_SKIP_PORTALS=true` を検知）。
  - `run_pipeline.py`, `run_all_crawlers.py`, `run_ml_pipeline.py`, `run_bulk_ml_evaluation.py` の CLI オプションにおいて、`skip_portals` のデフォルト値を `is_cloud_environment()` で解決。`--no-skip-portals` で明示的に無効化可能。
  - ローカル実行環境（`IS_CLOUD` 未定義）ではデフォルト `skip_portals=False` を維持し、ローカル本番実行での104ジョブ全件巡回を保証。
- **件数規模順優先ソート (Longest-Job-First) (`package/utils/crawler_scheduler.py`)**:
  - `calculate_job_priority(company, property_type)`: サイトの取扱物件規模（ポータル / 主要仲介 / その他）および種別重み（mansion > kodate > tochi > invest）に基づく優先度タプルを算出。
  - `COMPANY_ESTIMATED_VOLUME` / `get_company_volume_score(company)` (Issue #2744): 本番 DB の実測総物件数に基づく会社別ボリュームスコア（降順: `century21` 最優先、`mitsui`, `sumifu`, `tokyu`, `nomura`, `fukuya`, `mizuho`, `daikyo`, `mec`, ...、一般サイトも `kenbiya` / `totate` / `sumirin` / ... の総量降順）を定義し、`_job_sort_key` のタイブレーカー `(pri, type_order, volume_score)` として適用することで、同一ティア・同一種別内でも総量の多いサイトから先頭投入しロングテールを解消する。
  - `sort_jobs_by_priority(jobs)`: 各端末（ローカルまたは各タスクコンテナ）に割り当てられたジョブキューをスコア降順にソート。
  - `run_all_crawlers.py` のキュー初期化時に `job_queue = sort_jobs_by_priority(list(target_jobs))` を適用し、件数の多いサイトから優先して並行ワーカーに投入。
- **集約レポート整合性 (`pipeline_coordinator.py`, `run_ml_pipeline.py`)**:
  - Cloud定期実行時（5タスクまたは8タスク）に、集約レポートの母数がポータル除外後の実効ジョブ数と完全合致し、未実行誤警報を排除。

---

### 6.33 本番デプロイ時イメージ管理・プルーニング安全化内部設計 (Issue #593)
- **ステップ順序の再定義**:
  - `.github/workflows/deploy-production.yml` において、`Prune old images (Keep latest 3 versions)` をすべての Cloud Run Job および Cloud Run Service の更新ステップの後（末尾）に配置。
  - マイグレーションやサービス更新が失敗した場合は Prune が呼び出されず、稼働中のコンテナイメージが保護される。
### 6.34 クローラー巡回件数過少・ページネーション停止および0件取得包括復旧内部設計 (Issue #676)
- **0件取得失敗 (Zero Count Failure) 解消設計**:
  - `sumifu_investment.py` (`ParseSumifuInvestKodateStartAsync`): `urlList` を最新の戸建て収益物件パラメータまたは一覧取得URLに更新し、カード抽出を担保。
  - `nomura_investment.py` (`ParseNomuraInvestKodateStartAsync`): `nomu.com/pro/house/` のDOMレイアウトに適合するパース・セレクターを定義。
- **1ページ目打ち切り (Pagination停止) 解消設計**:
  - `misawaParser.py`: `parseNextPage` において `li.next a` に加え、`.pager a[rel='next']`, `.pagination-next a`, ページ番号インクリメントのフォールバックチェーンを実装。
  - `sekisuiParser.py`: `parseNextPage` で `a` タグの完全一致だけでなく、`rel='next'`, クラス名、矢印リンク、クエリパラメータ更新による多段階リンク探索を実装。
  - `odakyuParser.py`: `parseNextPage` のセレクターチェーンに `.paging li.next a`, `a.next-page`, `a.page-link` 等を追加。
- **実行時クラッシュ・極小件数サイトの防御的設計**:
  - `homesParser.py`: 一覧パースおよび詳細パースで属性抽出時の例外を安全に捕捉・フォールバックし、プロセス全体の早期クラッシュを排除。
  - `sumirinParser.py`, `daiwaParser.py`: 一覧ページからの詳細リンクパターン（正規表現）の許容性を高め、取りこぼしを根絶。
- [Cloud定期実行ポータル除外および件数順優先処理内部設計書](../internal_design/cloud_skip_portals_and_prioritized_crawl_internal_design_985.md): Cloudポータル除外・件数規模順優先処理仕様 (Issue #985)


---

## 7. 3層エンジニアリング・ハーネス ＆ Unified Site Registry 詳細設計 (Issue #1151)

### 7.1 Antigravity 3層エンジニアリング・ハーネス
1. **Layer 1 (Cognitive & Hierarchical Rules)**:
   - ルート `.agents/AGENTS.md` に加え、`src/crawler/package/models/AGENTS.md`、`src/crawler/package/parser/AGENTS.md`、`src/crawler/package/ml/AGENTS.md`、`docs/AGENTS.md` のディレクトリ階層別ルールを配置し、該当レイヤー編集時にリファレンス実装と不変条件を自動注入する。
2. **Layer 2 (Lifecycle Hooks & Architectural Fitness Functions)**:
   - `.agents/hooks.json` (`scripts/hook_guard.py`) により、`Docker Desktop.exe` 等の GUI 起動（原則1違反）、メインワークツリー直接編集（原則3違反）、`production` 直接 push（原則6違反）を `PreToolUse` で機械的に遮断する。
   - `src/crawler/tests/unit/test_architecture_harness.py` により、①ドキュメントSSOT＆重複ゼロ、②モデル4基底継承・フィールド型統一＆パーサー禁止構文ゼロ、③`SiteRegistry` 10箇所完全配線、④物件種別誤判定0%＆ML `GroupKFold` 強制を自動検証する。
3. **Layer 3 (Runtime Observability & Self-Healing)**:
   - `FailureReporter` のマルチエラー保持および `job_metrics.py` / `newrelic_helper.py` のフィールド別充填率ドリフト監視と `/auto-healing` スキルを連動させる。

### 7.2 `InvestmentBaseModel` ＆ `TochiBaseModel` 型統一
- `src/crawler/package/models/base.py` に `InvestmentBaseModel(PropertyBaseModel)` を新設し、投資用共通フィールド（`rimawari`, `kaisu`, `tatemono_menseki`, `tochi_menseki`, `kenpei`, `youseki`, `kozo`, `chikunengetsu` 等）を標準定義する。
- `TochiBaseModel` の `kenpei`・`youseki` を `IntegerField(null=True, blank=True)` に統一し、全社モデル間の型不一致を解消する。

### 7.3 Unified Site Registry (`src/crawler/package/site_registry.py`)
- 各サイトのメタデータ（`company`, `display_name`, `property_types`, `models`, `parsers`, `api_keys`, `url_domains`, `ml_enabled`）を一元管理し、`CRAWL_JOBS`・`ApiRegistry`・`main.py`・`task_distribution.py`・`UrlRouter`・`ml/constants.py:COMPANIES`・`ml/evaluation/targets.py` との完全整合性を検証・保証する。


---

## 4. 全量時系列・2050年将来予測・立地適正化計画マスタ設計 (Issue #1210)

全国1,741自治体および全国全駅を100%全量網羅し、過去10年の推移と2050年までの将来予測、立地適正化計画GISデータを結合する内部設計。

```mermaid
erDiagram
    UnifiedPropertyListing ||--o{ MunicipalFuturePotential : "1741自治体 2025-2050推計"
    UnifiedPropertyListing ||--o{ MunicipalYearlyPotential : "1741自治体 過去10年推移"
    UnifiedPropertyListing ||--o{ StationYearlyPotential : "全国全駅 過去10年推移"
    UnifiedPropertyListing ||--o{ UrbanInductionZoneMaster : "国交省GIS 誘導区域判定"

    MunicipalFuturePotential {
        string prefecture PK
        string city PK
        int target_year PK
        int projected_population
        float pop_change_rate_from_2020
        float working_age_ratio
        float elderly_ratio
        int projected_households
        float single_household_ratio
    }

    MunicipalYearlyPotential {
        string prefecture PK
        string city PK
        int year PK
        int total_population
        float population_growth_rate
        int average_income
        float income_growth_rate
        float income_3y_cagr
        float population_density
    }

    StationYearlyPotential {
        string station_name PK
        string railway_line PK
        int year PK
        int passenger_volume
        float volume_yoy_growth
        float volume_3y_cagr
    }

    UrbanInductionZoneMaster {
        string prefecture PK
        string city PK
        string town_name PK
        boolean is_urban_induction_zone
        boolean is_residential_induction_zone
    }
```

---

## 5. 自律治癒（Closed-Loop Self-Healing）ステートマシン＆一貫リカバリ内部設計 (Issue #1410)

不整合データの発見からパーサー修正、自動再クローリング、ML再推論、およびお宝物件通知候補への復帰までを人手介入ゼロの閉ループ（Closed Loop）として完結させる内部設計。

### 5.1 ステートマシン定義 (`PropertyEvaluation.heal_status`)

```mermaid
stateDiagram-v2
    [*] --> healthy : 初回正常パース & 検証OK
    healthy --> detected : パース例外 / バリデーションNG
    detected --> heal_requested : auto_heal_parsers.py (GCS & Slack発報)
    detected --> ready_for_recrawl : 新 git_sha デプロイ検知
    heal_requested --> ready_for_recrawl : 新 git_sha デプロイ検知
    detected --> recrawled_pending_ml : 再クロール正常化
    heal_requested --> recrawled_pending_ml : 再クロール正常化
    ready_for_recrawl --> recrawled_pending_ml : recrawl_anomalies / differential 再取得OK
    recrawled_pending_ml --> healthy : run_bulk_ml_evaluation 再推論完了
    detected --> source_data_invalid : 3世代以上の異なる git_sha で連続バリデーションNG
    heal_requested --> source_data_invalid : 3世代以上の異なる git_sha で連続バリデーションNG
    ready_for_recrawl --> source_data_invalid : 3世代以上の異なる git_sha で連続バリデーションNG
    source_data_invalid --> recrawled_pending_ml : 14日TTL再確認で元データ修正検知
```

### 5.2 追加スキーマ項目 (`PropertyEvaluation` / Migration `0073`)
| カラム名 | 型 | 既定値 | 役割 |
|---|---|---|---|
| `heal_status` | `CharField(30, db_index=True)` | `"healthy"` | `healthy` / `detected` / `heal_requested` / `ready_for_recrawl` / `recrawled_pending_ml` / `source_data_invalid` |
| `failed_git_sha` | `CharField(40, db_index=True)` | `""` | 異常検知時の稼働コミットSHA（`APP_GIT_SHA` / `GITHUB_SHA`）。同一SHAへの無駄な再クロール連打を防止し、新SHAデプロイ後のみ自動再取得させる |
| `recrawl_attempts` | `IntegerField` | `0` | 異常サイクル内の再取得試行回数（異なる3世代以上のSHAで連続失敗した物件を `source_data_invalid` へ自動隔離） |
| `last_recrawled_at` | `DateTimeField(null=True)` | `None` | 最終再クローリング実行日時 |
| `last_detail_fetched_at` | `DateTimeField(null=True, db_index=True)` | `None` | 詳細ページ実取得日時。`differential.py` の一覧スキップ処理（`updateDateTime` 更新）と完全分離し、14日TTLを確実に満了させる |

### 5.3 状態遷移・データ保護不変条件 (`apply_integrity_transition`)
1. **`is_slack_notified` 汚染の完全禁止**:
   - 異常検知時（`tag_property_integrity` / `validate_data.py`）に `is_slack_notified = True` を流用セットしてはならない。お宝通知からの除外は `needs_recrawl=False, needs_parser_fix=False, heal_status="healthy"` 条件で担保する。
2. **異常時の予測値無効化と修復後の強制再推論**:
   - 異常検知時は `first_stage_predicted_price = None`, `second_stage_predicted_price = None`, `dcf_theoretical_price = None`, `is_first_stage_passed = False` に無効化する。
   - 再クロールで正常化した際は `heal_status = "recrawled_pending_ml"` に遷移させ、`targets._should_skip_item` が `force=False` の通常日次評価でも確実に再推論対象として抽出し、`build_or_update_eval_record` 完了時に `heal_status = "healthy"` へ復帰させる。
3. **既存正常スペックの上書き汚染防止 (`api.py`)**:
   - 物件テーブルに既存の正常レコード（`validate_property == True`）が存在する場合、後続クロールで一時的なDOM崩れ等により不正値（`validate_property == False`）がパースされた際は、物件テーブル側の正常値を不正値で上書きせず、`PropertyEvaluation` への異常記録とエラーHTML保存のみを行う。
4. **`SiteRegistry` による全登録サイトの完全一元解決**:
   - `SiteRegistry.get_all_property_model_entries()` / `resolve_model_class()` / `detect_company_from_model()` を単一の真実（SSOT）とし、`validate_data.py`・`auto_heal_parsers.py`・`api.py` における会社別ハードコード辞書を全廃する。

### 5.4 三段構えの自動再クローリング ＆ 残骸クリーンアップ設計
1. **本番デプロイ連動**: `deploy-production.yml` で全ジョブに `APP_GIT_SHA=${{ github.sha }}` を注入し、`src/crawler/package/parser/` 変更を含むリリース時に `realestate-recrawl-anomalies-pipeline-prod` を非同期自動起動する。
2. **日次MLパイプライン先頭連動**: `run_ml_pipeline.py` のデータ検証前ステップとして `recrawl_anomalies.py --include-needs-recrawl --skip-same-sha` を自動実行し、修復済み物件をその日のバルクML推論・お宝通知へ即時合流させる。また `validate_data.py` 失敗時も例外を捕捉して `auto_heal_parsers.py --failed-steps` を確実に実行する。
3. **通常差分クロール連動 (`differential.py`)**:
   - `_query_existing_records_sync` で `PropertyEvaluation` の異常状態・`failed_git_sha`・`last_detail_fetched_at` を一括参照する。
   - 異常フラグ付きかつ `failed_git_sha != current_git_sha`（かつ `source_data_invalid` 以外）の物件は価格一致時でもスキップを解除して詳細再取得する。
   - TTL判定基準を `last_detail_fetched_at or inputDateTime or updateDateTime` とし、一覧キャッシュ更新（`updateDateTime=now`）でTTLが永久リセットされる不具合を解消する。
4. **`recrawl_anomalies.py` の構造健全化**:
   - タスク分散を `F("property_id") % task_count` から主キー `F("id") % task_count` に変更し、`property_id=0`（初回パース例外レコード）の Task 0 集中を解消する。
   - 再クロール時に物件種別が切り替わった場合（例: 戸建→マンション）、旧種別モデルの残骸レコードを自動削除する。

---

## 8. 14日TTL経過物件の全件直接URL再クロール ＆ 掲載終了フラグ更新・ローカル本番日次実行内部設計 (Issue #1415)

### 8.1 設計背景
- 一覧ページ起点の差分クロール（`filter_differential_items`）は「現在一覧ページに掲載されているURL」のみを検査するため、成約・取下げにより一覧から消滅した物件の URL には到達せず、`PropertyEvaluation.is_published=True` のまま残存する。
- これを解消するため、詳細TTLを **14日** に短縮した上で、DB 内の全公開中物件のうち詳細取得から 14日を超過した URL を直接開いてクロールし、掲載終了時は `is_published=False` を記録し、掲載継続時は通常どおり物件情報を最新化する日次バッチ [`run_ttl_expired_recrawl.py`](../../src/crawler/scripts/ops/run_ttl_expired_recrawl.py) を実装する。

### 8.2 対象抽出ロジック (`collect_ttl_expired_targets`)
1. **評価済み公開中レコードからの抽出**:
   - `PropertyEvaluation.objects.filter(is_published=True)` のうち、`last_detail_fetched_at < cutoff`（`now - timedelta(days=ttl_days)`、既定 `14` 日）のレコードを抽出する。
   - `last_detail_fetched_at IS NULL` のレガシー公開中レコードについては、対応する物件テーブルの `inputDateTime`（不在時は `updateDateTime`）を参照し、`cutoff` より古い場合（または元レコード不在の場合）に対象へ含める。
2. **未評価物件レコードからの補完抽出**:
   - `SiteRegistry.get_all_property_model_entries(skip_portals=skip_portals, skip_uncrawled=True)` で全登録物件モデルを走査し、`PropertyEvaluation` が未作成かつ `inputDateTime < cutoff`（`inputDateTime IS NULL` 時は `updateDateTime < cutoff`）の物件 URL も漏れなく対象に含める（既に `is_published=False` と判定済みの正規化 URL は除外）。
3. **正規化 URL 重複排除 ＆ ドメインインターリーブ**:
   - `UrlMatcher.normalize(url)` で一意化した上で、同一サイトへのバーストアクセスを避けるため会社（ドメイン）単位のラウンドロビン順（インターリーブ）に整列する。
4. **コールドブート直後の ProxySQL 再起動競合に対する自動再接続リトライ (Issue #1421)**:
   - GCE `proxysql-instance-prod` の `metadata_startup_script`（`terraform/proxysql.tf`）はインスタンス起動終盤に `systemctl restart proxysql` を実行するため、初回テーブル全件走査中に一時的な MySQL 接続切断（`OperationalError` / `InterfaceError` コード `2002` / `2006` / `2013`）が発生し得る。
   - `_fetch_target_snapshots_with_retry` により、これらの一時的接続リセットを検知した際は `connection.close()` で壊れたコネクションを破棄して待機後に最大 4 回まで自動リトライし、コールドブート 1 回目でも確実に全件抽出を完遂する。

### 8.3 直接URLクロール ＆ ステータス遷移・固定ワーカープール (`crawl_ttl_expired_recrawl` / `crawl_ttl_expired_targets_async`)
- **固定サイズ非同期ワーカープール ＆ 共有 `aiohttp.ClientSession` 再利用 (Issue #1421)**:
  - 15万件超のバックログ対象に対しても全件分のコルーチンフレームを一括生成せず、`deque(targets)` から固定ワーカータスクが順次ポップして処理する構造とし、メモリ消費量を定数オーダーに制限する。
  - ワーカープール全体で単一の共有 `aiohttp.ClientSession`（Keep-Alive 接続プール付き `TCPConnector`）を再利用し、URL 毎の TLS コンテキスト・コネクタ生成破棄による CPU 負荷と Windows エフェメラルポート枯渇を防止する（GC 回収は 250 件毎の間欠実行に抑制する）。
- **Static HTTP / Playwright 分離ワーカープール・サイト別ドメイン並列制御 ＆ 100件バッチDB永続化フラッシュ機構 (Issue #1424, #1427, #1430)**:
  - **独立2系統キュー＆ワーカープール分離**: Chromium 描画・WAF 回避を伴う企業（`PLAYWRIGHT_HEAVY_COMPANIES = {"athome", "mizuho", "sekisui", "smtrc", "kenbiya"}`）と通常の軽量 HTTP サイトをそれぞれ独立した `deque` とワーカープールに分離する（Static HTTP プール: `--concurrency` 既定 `40`、Playwright プール: `--playwright-concurrency` 既定 `2`）。
  - **サーバースペックに応じたサイト（会社）別ドメイン並列数制御 (`resolve_company_domain_concurrency`, Issue #1430, #1435)**: 大手ポータル・主要大手仲介4社（`STRONG_STATIC_COMPANIES = {"homes", "mitsui", "sumifu", "tokyu", "nomura"}`）には `--domain-concurrency`（既定 `3`）を適用し、特に応答が脆弱なサイト（`SINGLE_CONCURRENCY_COMPANIES = {"ietan"}`）には同一ドメイン直列（`1`）を強制し、その他の中堅・電鉄・ハウスメーカー・信託系サイト群（`sotetsu`, `odakyu`, `sumai1`, `sumirin`, `misawa`, `reguide`, `daiwa`, `afr`, `totate`, `heim`, `rearie`, `keio`, `seibu`, `keikyu`, `keisei`, `daikyo`, `haseko`, `adcast`, `toho` 等）には `--weak-domain-concurrency`（既定 `2`、`min(domain_concurrency, weak_domain_concurrency)`）を適用することで、タイムアウト（`transient_skipped`）を最小化する。Playwright 系サイトは `--playwright-concurrency`（既定 `2`）を上限とする。また特定サイトの一時障害・夜間ダウン時にワーカー占有を回避できるよう `--exclude-company` による一時除外指定をサポートする。
  - **100件バッチ DB 一括書き込み (`--db-batch-size 100` / `_TtlDbBatchBuffer`) ＆ マルチスレッド DB 実行 (`_BoundedDbExecutor`)**: 各ワーカーは詳細フェッチ・パース結果（掲載継続アイテム・掲載終了・パース例外）を単件ごとに DB 往復させず、メモリバッファに蓄積して **`db_batch_size`（既定 `100` 件）到達時および全ワーカー完了時**に専用の固定サイズ `ThreadPoolExecutor`（`--db-concurrency` 既定 `8`）へフラッシュする。100件分の `PropertyEvaluation` を `property_url__in` で一括照会して PK 昇順ソートの `bulk_update(..., batch_size=100)` / `bulk_create(..., batch_size=100)` で反映し、各社物件モデルもモデルクラス別に既存行一括照会・上書き保護判定・`PropertyPriceHistory.objects.bulk_create`・`bulk_update` / `bulk_create` を実行することで、IAP トンネル越しの RTT を約 1/100 に圧縮する。バッチ終了時には全ワーカースレッドのスレッドローカル接続（`connections.close_all()`）を確実に解放する。
  - **JST デッドライン時刻でのグレースフル停止 (`--stop-at-jst HH:MM`, Issue #1427)**: 毎日 `01:00 JST` に開始する Cloud Run 本番定期クローリングとの競合を防止するため、`--stop-at-jst 00:50` 指定時は次回 `00:50 JST` 到達時点で全ワーカーが新規 URL 取得を即時停止し、進行中リクエスト完了後に未フラッシュ残バッチをすべて DB へ永続化して正常終了する。
- 各対象 URL に対し `UrlRouter.create_parser(url)` でパーサーを解決し、`ParseDetailPageAsyncBase` サブクラスを実行する：
  - **掲載終了検知**（`ListingEndedException` / HTTP 404・410・健美家 HTTP 403 `<body id="not_found">` ページ [Issue #2167]）: `_handle_skipped_property` ➔ `_sync_persist_delisted` により `PropertyEvaluation.is_published = False`、`delisted_at = now_utc`、`needs_recrawl = False` を保存する（結果区分: `delisted`）。健美家（`KenbiyaParserBase`）では HTTP 403 レスポンス本文および BeautifulSoup パース時に `id="not_found"` / `error_datalayer_parameter_notfound` / 「ページが見つかりませんでした」を検知した場合、Playwright フォールバックや通常パースを行わず即座に `ListingEndedException` を送出する。
  - **掲載継続・正常パース**: `_handle_saved_property` ➔ `_save_property_and_price_history` ➔ `tag_property_integrity` により物件スペック更新・価格改定履歴（`PropertyPriceHistory`）記録・`PropertyEvaluation.last_detail_fetched_at = now` 更新・`is_published = True` 維持を一貫実行する（結果区分: `refreshed` / バリデーションNG時は `invalid_saved`）。
  - **一時障害・メンテ・アクセス遮断保護**: `SiteMaintenanceException` / `AccessBlockedException` / `ServerBusyException` / タイムアウト発生時は `_classify_fetch_exception` が `is_listing_ended=False` を返すため、`is_published=True` が厳格に維持され誤掲載終了は発生しない（結果区分: `transient_skipped`）。

### 8.4 ローカル本番実行インフラ制御 (`LocalProdInfraContext` - 原則 1.1 & 原則 1 準拠)
- `--ensure-local-prod-infra` 指定時、クロール本体実行前に以下の事前準備・稼働中監視・事後クリーンアップを完全ヘッドレス（`CREATE_NO_WINDOW`）で行う：
  1. ローカル Docker（MinIO `localhost:9000`）未起動環境でもエラー HTML 等を本番クラウドへ安全退避できるよう、`STORAGE_BACKEND` 未指定時は自動的に `gcs`（`GCS_BUCKET_NAME=realestate-images-sumifu-prod`）を既定設定する。
  2. GCE `proxysql-instance-prod`（`asia-northeast1-a`, project `sumifu`）の状態を `gcloud.cmd compute instances describe` で確認し、`RUNNING` 以外の場合は `gcloud.cmd compute instances start` を実行して `RUNNING` 到達後に `metadata_startup_script` の `systemctl restart proxysql` 完了を見込む安定化待機（`POST_START_SETTLE_SEC = 25s`）を行う（Issue #1421）。
  3. ローカル `127.0.0.1:6033` への TCP 接続を確認し、未開放の場合は `gcloud.cmd compute start-iap-tunnel proxysql-instance-prod 6033 --local-host-port=127.0.0.1:6033 --zone=asia-northeast1-a --project=sumifu` をコンソール非表示（`CREATE_NO_WINDOW`）で起動し、ポート開放までポーリング待機する。`stderr` には `subprocess.PIPE` ではなく管理された一時ログファイル（既定 `DEVNULL`）を渡してパイプ詰まりデッドロックを防止し、さらに数時間に及ぶ大規模実行中の IAP WebSocket セッション切断に備えてバックグラウンド監視スレッド（`ensure_tunnel_alive`）が自己起動トンネルの異常終了を検知・自動再起動する（Issue #1418, #1421）。
  4. Django DB コネクションで `SELECT 1` を実行し、失敗時は放置・空転させず即座に例外送出（Fail-Fast）する。またクロール中の単発保存・掲載終了更新・結果照会においても一時的な DB 接続リセット（`2002` / `2006` / `2013`）時は `close_old_connections()` の上で自動再試行する。
  5. `finally` ブロックで、監視スレッドを停止して自身が起動した IAP トンネルプロセスのみを安全に終了し、`ensure_resources_stopped.py`（共有インフラ保護原則準拠）を呼び出して他 Cloud Run ジョブがない場合のみ ProxySQL を安全停止する。また `--stop-proxysql-on-exit` 指定時（日次 `00:50 JST` 停止時を含む）は、起動前から `proxysql-instance-prod` が `RUNNING` だった場合や直近の自己 IAP トンネル通信量が Cloud Monitoring の 10分ウィンドウに残っている場合でも、`--skip-traffic-check` を渡すことで稼働中 Cloud Run ジョブを保護しつつ確実に `proxysql-instance-prod` を `STOPPED` へ遷移させる（Issue #1427）。

---

## 9. お宝物件リコメンドにおける借地権・定期借地権の多層除外設計 (Issue #1941, #2096)

- **一次スクリーニング (`send_recommendations.py`: `is_leasehold_property`)**:
  - テキスト検査対象フィールド（`tochiKenri`, `tochikenri`, `landRight`, `kenri`, `propertyName`, `title`, `name`, `bukkenName`, `chidaiStr`, `other`, `biko`, `comment`, `remarks`, `catchCopy`, `appealPoint`）に対して、否定表現除去後に借地権キーワード（`定期借地`, `旧法借地`, `新法借地`, `転借地`, `借地権`, `借地`, `賃借権`, `地上権`, `底地` に加え、`定期地上`, `普通地上`, `旧法地上`, `新法地上`, `定期賃借`, `普通賃借`, `旧法賃借`, `新法賃借`, `一般定期`, `事業用定期`, `建物譲渡特約付` 等の「権」省略表記）を照合する。
  - さらに `PropertyBaseModel` 共通フィールドの `chidai`（月額地代・数値円）が正の値（`> 0`）である物件も借地権物件として除外する。
- **二次スクリーニング (`report_generator.py`: `detect_unsuitable_text_reason`)**:
  - Web本文 (`site_text`) に対する `_SITE_LEASEHOLD_RE` も同一の省略表記パターンを適用し、`exclude_from_pickup: True` を補完付与する。
- **配信直前ガード (`send_recommendations.py`: `_get_saved_ai_exclusion_reason`)**:
  - DBに既保存の `eval_rec.ai_evaluation_summary` を利用し新規AIレポート生成をスキップした場合（`cached_rep is None`）でも、保存済みサマリー内に `exclude_from_pickup: true` または借地権・定期借地権の記載が含まれていればSlack配信をスキップする。

---

## 10. Next.js 閲覧画面向け物件一覧API (`GET /api/viewer/properties`) 内部設計 (Issue #2152)

- **Blueprint 構成**:
  - `src/crawler/routes/viewer_api_routes.py` に `viewer_api_bp` を定義し、`src/crawler/main.py` に登録する。CORS ヘッダー `Access-Control-Allow-Headers` に `X-Viewer-User-Email` を含める。
- **認証・認可 (`before_request`)**:
  - `OPTIONS` プリフライトは即座に `200` を返却。
  - 既存の `X-API-KEY`（`ESTIMATION_API_KEY`）認証を適用（`IS_CLOUD` 環境で未設定時は `500`、不一致・欠落時は `401`）。
  - 環境変数 `ALLOWED_GOOGLE_EMAILS`（カンマ区切り）が設定されている場合、`X-Viewer-User-Email` ヘッダーを小文字正規化＋定数時間比較（`hmac.compare_digest`）で照合し、不一致または未指定時は `403` を返却する。
- **N+1 回避バッチ結合フロー**:
  1. `PropertyEvaluation.objects.filter(is_published=True, duplicate_of__isnull=True)` を `company` / `property_type`（エイリアス展開対応）で絞り込み、`F("total_investment_score").desc(nulls_last=True), "-id"` でソートして取得する（`q` 未指定時は最大200件、`q` 指定時は上位候補ウィンドウをバッチ結合後にフリーテキスト照合し最大200件に絞り込む）。
  2. 評価レコードを `(company, property_type)` 単位にグルーピングし、`SiteRegistry.resolve_model_class(company, property_type)` で各社モデルを解決。モデルごとに `pk__in`（未ヒット分は `pageUrl__in`）の1クエリで物件本体を一括取得する。
  3. 抽出された `(prefecture, city)` 集合に対して `MunicipalPotential` を `prefecture__in` / `city__in` で一括取得し、最寄り駅名集合に対して `StationPotential` を `station_name__in` で一括取得してメモリ上で結合する。
- **レスポンス形式**:
  - `{"items": [...], "syncedAt": "<UTC ISO-8601>"}` を返却し、各要素に物件基本属性・`routes`・`evaluation`（30項目）・`municipalPotential`（7項目）・`stationPotential`（3項目）を含める。

---

## 11. 外部公開 API セキュリティ強化 内部設計 (Issue #2176)

- **外部公開ルート制限 (`src/crawler/main.py`: `enforce_api_authentication`)**:
  - 環境変数 `API_PUBLIC_ONLY` が `true` / `1` の場合、許可プレフィックス（`/`, `/health`, `/api/health`, `/docs`, `/api/openapi.yaml`, `/api/evaluation/`, `/api/viewer/`）以外のパスを `403 Forbidden` で遮断する。
  - `terraform/cloud_run_api_service.tf` の `realestate-api-*` コンテナ環境変数に `API_PUBLIC_ONLY=true` を設定する（`realestate-crawler-worker-*` の `/api/crawl/task` は影響を受けない）。
- **定数時間比較 & 本番 Swagger 保護 (`src/crawler/main.py`)**:
  - `X-API-KEY` の照合に `hmac.compare_digest(request_key, api_key)` を使用する。
  - `IS_CLOUD` が `true` / `1` の場合は `/docs`, `/docs/*`, `/api/openapi.yaml` を認証除外から外し、`X-API-KEY` 認証を強制する。
- **CORS オリジン制御 (`src/crawler/main.py`: `add_cors_headers`)**:
  - 環境変数 `CORS_ALLOWED_ORIGINS`（カンマ区切り）が設定されている場合、リクエストの `Origin` ヘッダーが許可リストに含まれる場合のみ `Access-Control-Allow-Origin: <origin>` と `Vary: Origin` を設定する（未設定時は従来通り `*`）。
- **Google ID トークン検証 (`src/crawler/routes/viewer_api_routes.py`: `_verify_google_id_token`)**:
  - `Authorization: Bearer <token>` ヘッダーが存在する場合、`google.oauth2.id_token.verify_oauth2_token(token, google_requests.Request(), audience=os.getenv("GOOGLE_OAUTH_CLIENT_ID") or None)` で署名検証し、`email_verified` が真かつ `email` が `ALLOWED_GOOGLE_EMAILS`（設定時）に含まれることを検証する。
  - `REQUIRE_GOOGLE_ID_TOKEN=true` 設定時は `Authorization: Bearer` が必須となり、平文 `X-Viewer-User-Email` のみのリクエストは `401 Unauthorized` で拒否する。
- **Cloud Run IAM 認証必須化 (`terraform/cloud_run_api_service.tf`, Issue #2184)**:
  - `google_cloud_run_v2_service_iam_member.estimation_api_public_access`（`member = "allUsers"`）を削除する。
  - `google_cloud_run_v2_service_iam_member.estimation_api_invoker` により `crawler_runner` SA に `roles/run.invoker` を付与し、追加の呼び出し元（Next.js サーバー SA / GAS SA 等）は `var.estimation_api_invoker_members`（`set(string)`）経由の `for_each` で個別に許可する。
- **物件ビューワー専用 SA & OIDC 認証付きヘルスチェック (Issue #2189)**:
  - `terraform/cloud_run_api_service.tf` に `google_service_account.viewer_invoker`（`viewer-api-invoker-${var.environment}`）を定義し、`estimation_api_viewer_invoker` および `estimation_api_scheduler_invoker` に `roles/run.invoker` を付与する。
  - `terraform/scheduler.tf` に `google_cloud_scheduler_job.estimation_api_healthcheck`（5分間隔・`GET /health`・`oidc_token` 認証）を追加し、`src/crawler/scripts/setup_new_relic_synthetics.py` に `--disable` オプションを追加する。

### Safety-Net ProxySQL 連続稼働上限 20時間化・CLI/環境変数設定対応 (Issue #2216)
- **背景**: 日次本番クローラー（ローカル/リモート実行含む）は朝〜`--stop-time=21:30` JST まで最大約 15.5〜19 時間稼働するため、`ensure_resources_stopped.py` の旧 `DEFAULT_MAX_UPTIME_SEC = 28_800.0` (8時間) が稼働中に誤発火し `proxysql-instance-prod` を強制停止する事象が発生した。
- **設計変更 (`src/crawler/scripts/ensure_resources_stopped.py`)**:
  - `DEFAULT_MAX_UPTIME_SEC` を `72_000.0`（20時間）へ引き上げ、日次フルクロール窓および ML パイプライン実行中の誤停止を防止する。
  - `--max-uptime-sec` CLI 引数（デフォルト: 環境変数 `PROXYSQL_MAX_UPTIME_SEC` または `DEFAULT_MAX_UPTIME_SEC`）を追加し、`check_and_stop_proxysql_instance` および `check_and_stop_proxysql_mig` フォールバック経路へ伝播する。
  - 20時間未満かつ Cloud Run Job 0件時は従来通り直近10分間ネットワーク受信量（閾値 1 MB）でアイドル判定し即時停止するため、アイドル課金は増加しない。


### 健美家 PPPoE 高速ローテーション・WAF Chrome 常駐化 (#2469)
- `reconnect_wan_pppoe()` は `ifup` 後に 0.5 秒間隔で IPv4 付与をポーリングし、`/usr/local/bin/start_<iface>_proxy.sh` が存在する場合は直接実行して Tinyproxy を即時再起動する（未存在時のみ `/etc/init.d/vpn-policy-routing reload` へフォールバック）。これにより 1 回のローテーション時間を約 38 秒から約 3 秒へ短縮する。
- `KenbiyaParserBase._get_persistent_waf_browser()` / `_fetch_chrome_waf_cookies()` は WAF Cookie 取得用 Chrome ブラウザをプロキシ単位で常駐保持し、IP ローテーション時は新規コンテキストのみ作成・エラー時は自動再起動する。


### 健美家 PPPoE ローテーション時のフォロワー待機短縮 (#2472)
- `KenbiyaParserBase._handle_503_with_pppoe_recovery()` のフォロワー待機ループを最大 1.0 秒刻みポーリングに変更し、リーダーの高速ローテーション完了（`rotating_until=0.0`）直後に即復帰できるようにした。
- `KenbiyaProxyRetry` の `Peer PPPoE rotation in progress` 待機時間を `min(max(1.0, rot_rem), 2.0)` に上限設定し、10〜32 秒の過剰スリープを解消した。


### 健美家 curl_cffi TLS/UA 整合性・自然な Referer / Sec-Fetch ヘッダ付与 (#2474)
- WAF Cookie と User-Agent を実 Chrome から取得しているため、`KenbiyaParserBase._IMPERSONATE_PROFILES` を Chrome 系プロファイルのみに統一し、Safari/Firefox TLS フィンガープリントとの矛盾による 503 ブロックを防止する。
- 詳細ページ取得時の `Referer` を親一覧パス（例: `/pp3/s/tokyo/setagaya-ku/`）から自然導出し、標準の `Sec-Fetch-Site/Mode/Dest/User` ナビゲーションヘッダを付与する。
- `_select_impersonate_for_ua()` により実 Chrome UA のメジャーバージョンに一致（なければ直近以下）するプロファイルを選択する（`#2822`、`KENBIYA_IMPERSONATE` 指定時はそちらを優先）。
- HTTP 503 受信時は `_log_503_diagnostics()` により `impersonate` / `User-Agent` / 主要レスポンスヘッダ / 本文先頭 400 文字を `[Kenbiya503Diag]` として警告ログに記録する（`#2822`）。

### 全外部公開 API の Swagger (OpenAPI 3.0) 恒久同期 ＆ ハーネス Gate 7 仕様 (Issue #2493)
- **背景**: フロントエンド（EstateScope 等）と API 分離構成で開発するにあたり、リクエスト／レスポンス仕様のズレを構造的に防ぐため、`docs/api/openapi.yaml`（`/docs` Swagger UI および `/api/openapi.yaml` で配信）を全外部公開 API の唯一の正本（SSOT）として恒久管理する。
- **対象ルート網羅**:
  - `src/crawler/scripts/generate_swagger_spec.py` は `/api/evaluation/*` に加え、`/api/viewer/properties`・`/api/viewer/tax-profile/schema`・`/api/viewer/tax-simulate` を含むすべての外部公開 API のパス・HTTPメソッド・認証スキーム（`ApiKeyAuth`, `BearerAuth`, `ViewerUserEmail`）・リクエスト／レスポンススキーマを出力する。
- **機械的強制（Architecture Harness Gate 7）**:
  - `src/crawler/tests/unit/test_architecture_harness.py` の `test_gate7_all_public_api_routes_documented_in_openapi` により、`src/crawler/routes/evaluation_routes.py` および `src/crawler/routes/viewer_api_routes.py` に登録された全 `/api/*` ルートおよびメソッド（`OPTIONS` 除く）が `docs/api/openapi.yaml` に定義済みであり、かつ `generate_swagger_spec.py` の生成結果と完全一致することを CI / ローカルで常時検証する。

### EstateScope Phase 1 基盤仕様（外れ値隔離・高速リードモデル・IAP JWT認証・ユーザー状態永続化API）(Issue #2504)
1. **外れ値自動隔離・上流サニティガード (`dcf_valuation.py`, `investment_evaluator.py`, `package/ml/anomaly_detector.py`)**:
   - `dcf_valuation.py:_resolve_rent_areas()` に物件種別ごとの物理面積上限キャップ（区分 `500㎡`、戸建 `1,500㎡`、土地/一棟 `10,000㎡`）を導入し、面積桁ズレによる `dcf_theoretical_price` 数百億円爆発を発生源で遮断する。
   - `investment_evaluator.py:_calculate_investment_scores()` において `sekisan_ratio > 500%` の異常積算比率をスコア加算対象から制限し、`total_investment_score = 100.0` 独占を防止する。
   - `package/ml/anomaly_detector.py:evaluate_property_anomaly()` により、`heal_status != 'healthy'`・`needs_parser_fix`・売出価格異常（`<= 50万` / `>= 50億`）・予測乖離異常（`> 3.0倍` / `< 0.33倍`）・DCF乖離異常（`> 4.0倍`）・積算比率異常（`> 500%`）・投資表面利回り異常（`< 1%` / `> 35%`）を一元判定し、`isAnomaly` / `anomalyReason` として隔離する。
2. **高速検索リードモデル ＆ ユーザー永続化テーブル (`package/models/viewer.py`, Migration `0078`)**:
   - `ViewerPropertyIndex` (`viewer_property_index`): `PropertyEvaluation` と 1:1 で価格・エリア・駅徒歩・構造・築年・室数・利回り・P10割安度・積算比率・CF・DSCR・値下げ履歴集計・異常値/リスクフラグを非正規化保持し、複合 B-Tree インデックスにより 14秒 filesort を解消する。`package/ml/viewer_index_sync.py` および `scripts/maintenance/backfill_viewer_property_index.py` で同期・初期バックフィルを行う。
   - `ViewerSearchProfile` (`viewer_search_profile`): ユーザー単位の事前条件3点セット（`constraints_json`, `financing_json`, `criteria_json`）を複数プロファイル永続化。
   - `ViewerPropertyTriage` (`viewer_property_triage`): `(user_email, evaluation)` 単位で `status`（`unreviewed|shortlisted|watching|passed`）・`pass_reason`・`target_bid_price_man`・`reappear_price_man`・`brief_status` を永続化。
   - `ViewerPropertyNote` (`viewer_property_note`): 仲介回答・現地メモ・銀行打診ログを永続化。
3. **Cloud Run IAP JWT 認証対応 (`routes/viewer_api_routes.py`)**:
   - `X-Goog-IAP-JWT-Assertion` を Google IAP JWK 公開鍵および環境変数 `IAP_AUDIENCE` で署名検証し、`flask.g.viewer_user_email` へ格納する。
   - 認証優先順は `1. X-Goog-IAP-JWT-Assertion` > `2. Authorization: Bearer <Google ID Token>` > `3. X-API-KEY + X-Viewer-User-Email`（`REQUIRE_IAP_AUTH=true` 時は IAP JWT 必須）。全ユーザー単位 API は `g.viewer_user_email` で厳格パーティション隔離する。
4. **Phase 1 Viewer API エンドポイント群（Swagger Gate 7 完全同期）**:
   - `GET /api/viewer/properties`: `ViewerPropertyIndex` 優先検索（未同期環境・既存テスト向けフォールバック互換維持）、異常値既定除外（`include_anomalies`）、`profile_id` / `tab` / `cursor` / `limit` 対応、`riskFlags` / 値下げ集計 / `triage` / `qualificationTier` / `targetBidPriceMan` / `summary` / `nextCursor` を返却。
   - `POST /api/viewer/properties/count`: 事前条件ドラフトに対する即時合格件数・指値準合格件数・異常値隔離件数・公開総件数を返却。
   - `GET / POST /api/viewer/profiles`、`PUT / DELETE /api/viewer/profiles/{profile_id}`: ユーザー別事前条件プロファイル CRUD。
   - `PUT /api/viewer/triage/{evaluation_id}`: ユーザー別仕分け状態 upsert 永続化。

### EstateScope ローカルデザインシステム詳細仕様（DADS v2.18.5 トークン・WCAG 2.2 自動検証・Figma 同期）(Issue #2547)
1. **機械可読デザイントークン正本 (`config/design_system/estatescope_dads_tokens.json`)**:
   - `@digital-go-jp/design-tokens@2.1.0` のプリミティブ値を参照し、旧 Figma `Wireframe Tokens`（Collection `4:2`, 21トークン）の後方互換キーをすべて維持しつつ、DADS 準拠コントラスト値へ刷新する。
   - **主要な刷新点**:
     - `border/default`: 旧 `#d1d5db`（白背景コントラスト `1.47:1`）→ DADS `solid-gray-420 (#949494)`（白背景 `3.03:1`）へ引き上げ、`bg/canvas (#f2f2f2)` 上の枠線用に `border/canvas: #7f7f7f`（`solid-gray-500`, `3.55:1`）を追加。
     - `text/primary`・`text/secondary`・`text/muted`: DADS `solid-gray-900 (#1a1a1a)`・`solid-gray-700 (#4d4d4d)`・`solid-gray-600 (#666666)` へ統一（すべて白背景 `5.74:1` 以上）。
     - キーカラー追加: `brand/primary (#00428c, light-blue-1000)`・`brand/primary-hover (#00316a)`・`brand/primary-active (#00234b)`・`brand/secondary (#0055ad)`・`brand/surface-subtle (#f0f9ff)`・`brand/surface-muted (#dcf0ff)`・`brand/border (#0066be)`。
     - セマンティック刷新: 合格 `pass`（`#115a36` / `#e6f5ec` / 枠 `#1d8b56`）、要注意 `warn`（`#8b3200` / `#fbf5e0` / 枠 `#927200`）、危険・異常隔離 `danger`（`#a90000` / `#fdeeee` / 枠 `#ce0000`）、情報 `info`（`#1a1a1a` / `#f2f2f2` / 枠 `#767676`）。
     - 機能カラー追加（変更禁止）: `focus/outline (#000000)`、`focus/ring (#ffd43d)`、`link/default (#00118f)`、`link/visited (#5109ad)`。
2. **CSS / Tailwind CSS v4 テーマ (`config/design_system/estatescope_dads_theme.css`)**:
   - `@digital-go-jp/tailwind-theme-plugin/v4` と併用可能な `@theme` / `:root` 定義を提供し、`--es-*` セマンティック変数、`es-focus-ring`（Black + Yellow-300 2重枠）、`es-numeric`（`tabular-nums`）、`es-table-dense`、および `@media (forced-colors: active)` 強制カラーモード保護を標準化する。
3. **Figma 5画面への適用方針と同期スクリプト (`config/design_system/figma_sync_estatescope_dads.js`)**:
   - 対象ファイル: `5mz0A5nzt3RctsNkGUNYeJ`（`EstateScope × realestate_crawler Wireframes`）。
   - **画面01 (`5:3`) / 画面03 (`5:207`)**: フォームラベル `16px`、必須接頭辞 `※`、エラー接頭辞 `＊`、タップ領域 `44×44px` 以上、フォーカス枠適用。
   - **画面02 (`5:110`)**: 仕分けカードの枠線 `3:1` 以上、異常値隔離バッジを `danger`/`info` 規約＋アイコン併用、下部3択アクションボタン `44px` 以上。
   - **画面04 (`6:39`)**: 4件横並び比較テーブルに DADS `Dense`（`14px/130%`）＋ `tabular-nums`＋ストライプ枠線 `3:1` 以上を適用。
   - **画面05 (`7:68`)**: KPI 4項目カードに枠線 `3:1` 以上、散布図の凡例・ポイントに色＋形状の併用（色覚多様性対応）を義務付け。
   - スクリプトは Figma Plugin API（`use_figma` または Figma Quick Actions / Plugin Console）上で実行し、Collection `4:2` の全変数更新・追加を冪等に反映する。
4. **WCAG 2.2 & DADS 不変条件の自動テスト (`src/crawler/tests/unit/test_estatescope_design_system.py`)**:
   - 全テキスト×背景ペアの相対輝度コントラスト比 `>= 4.5`、全非テキスト×背景ペアのコントラスト比 `>= 3.0`、フォーカスカラー不変性、ターゲットサイズ `>= 44`、JSON↔CSS 値完全同期、および旧 `Wireframe Tokens` 21変数の後方互換を CI で常時機械検証する。





### RE-Guide Playwright フォールバック文字コード正規化 (#2463)
- `ReguideInvestmentParser._reguide_fetch_with_playwright` は `page.content()`（Python `str`）を UTF-8 バイト列へエンコードする前に、HTML 内の `<meta charset="EUC-JP">` 等の非 UTF-8 宣言を `utf-8` へ正規化する（`_normalize_playwright_html_charset`）。
- これにより、後段の `BeautifulSoup(..., "lxml")` が UTF-8 バイト列を EUC-JP として誤解釈し最初の日本語文字で HTML パースを打ち切る（192 バイト化・0 件失敗）不具合を防止する。


### クローラー・インフラ技術的再発防止策 (#2623)
- **Kenbiya 503 リカバリの `wan_pp2` 早期切替**: `KenbiyaParserBase._rotate_pppoe_ip` は `wait_sec > 30s`（`wan_pp1` 600秒待機）を15秒チャンクに分割して `resolve_kenbiya_route_for_url(trigger_url).interface` を再評価し、一覧巡回完了により `wan_pp2` が利用可能になった時点で `wan_pp1` 待機ループを即座に打ち切る。
- **Playwright 文字コード正規化の共通化**: `package.utils.playwright_utils.normalize_playwright_html_charset` として共通化し、`ReguideInvestmentParser` 等の非 UTF-8 サイトで `lxml` 途中打ち切りを防止する。
- **安全なルーター PPPoE 確認・切替ツール**: `src/crawler/scripts/ops/router_pppoe_tool.py` を用意し、`.env` 自動読込・読み取り専用 `--status` 確認・`uci.apply(0)`＋再読み取り検証付き `--swap` を提供する。
