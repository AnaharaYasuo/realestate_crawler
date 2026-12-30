# TTL再クロール URL正規化重複回避 ＆ TohoMansionParser 所在階抽出仕様 (#1989, #1995)

## 1. 背景
日次14日TTL経過物件再クロールにおいて以下の2件のコード・パーサー起因の不具合が発生した：
1. **`TohoMansionParser` (`invalid_saved: 31`)**: `toho-house.co.jp` の物件詳細ページでは所在階のラベルが `所在階／階数`（例: `3階／地上8階`）となっているが、`_parseFloor` が `所在階数` / `所在階` / `構造・階建て` のみを参照していたため所在階が未抽出となった。
2. **`run_ttl_expired_recrawl.py` (`item_error: 1`)**: DB上に同一物件の「正規化済みURL行」と「クエリ付きURL行」の両方が存在する場合、`_index_existing_by_norm_url` がクエリ付きURL行を選択して `bulk_update` で `pageUrl` を正規化済みURLへ更新しようとし、MySQL の UNIQUE 制約違反（`IntegrityError 1062 Duplicate entry`）が発生した。

## 2. 仕様変更
- **`TohoMansionParser._parseFloor`**:
  - 参照キーに `所在階／階数` および `所在階/階数` を追加し、先頭の `<数字>階` を抽出する。
- **`run_ttl_expired_recrawl._index_existing_by_norm_url`**:
  - 同一正規化キーに対して複数行が存在する場合、既に正規化済みURL（`raw == UrlMatcher.normalize(raw)`）を保持する行を優先してマップに登録する。
- **`run_ttl_expired_recrawl._updatable_model_field_names` (#2003)**:
  - `bulk_update` の更新対象フィールドからユニークキー `pageUrl` を除外し、既存レコード更新時の `1062 Duplicate entry` 衝突を構造的に防止する。
- **`ParseDetailPageAsyncBase._classify_fetch_exception` (#2003)**:
  - `IncompatiblePropertyTypeException` を `SkipPropertyException` より先に分岐し、正常な種別不一致フィルタリングによるサーキットブレーカー（`CIRCUIT_BREAKER_OPEN`）およびクールダウンの誤発動を防止する。

---

## Playwright 永久ハング防止・定時停止ワーカー強制キャンセル仕様 (Issue #2035)

- **背景**: 日次TTL再クロール実行中、Playwright による `athome` ページ取得時に Chromium IPC ハングが発生すると、`asyncio.gather(*workers)` が定時停止時刻（`--stop-at-jst 12:00`）到達後も終了せず、最終バッチフラッシュおよび ProxySQL 停止へ進めない事象が発生した。
- **仕様**:
  1. `AthomeParser._getContent` は `_athome_fetch_with_playwright` を `asyncio.wait_for(..., timeout=90)` でラップし、タイムアウト時は例外を捕捉して基底 HTTP フェッチャーへフォールバックする。
  2. `run_ttl_expired_recrawl._process_one_deque_target` は 1URL あたりのハードタイムアウト（`max(90, timeout_sec * 3)` 秒）を適用し、タイムアウト時は `transient_skipped` として記録してワーカーを継続稼働させる。
  3. `run_ttl_expired_recrawl._await_workers_with_deadline_grace` は `deadline_utc` 到達後、猶予時間（`max(60, timeout_sec * 2)` 秒）内に完了しないハングワーカーを `task.cancel()` で強制回収し、確実に `batch_buffer.flush_remaining()` を実行して終了する。


---

## 追記 (2026-12-10 / Issue #2092): ProxySQL 停止時トラフィック保護 ＆ 再クロール4件のパーサー・ルーティング修正

### 1. ProxySQL 停止時の他プロセス・トラフィック保護 (`run_ttl_expired_recrawl.py`)
- `--stop-proxysql-on-exit` 指定時であっても、`LocalProdInfraContext.__exit__` は以下を必ず検証する：
  1. `_has_other_active_crawler_processes()` が `True` の場合（他のローカルクローラー/DBプロセスが稼働中）、ProxySQL の停止チェックを実行せず維持する。
  2. `_run_safe_proxysql_stop_check(skip_traffic_check=False)` を常に `skip_traffic_check=False` で呼び出し、Cloud Run ジョブ稼働有無およびネットワークトラフィック有無の双方を確認した上で安全に停止判定する。

### 2. パーサー・ルーティング修正
- `baseParser.py` (`_soup_from_content`): 巨大HTMLでの `len(str(soup))` 全シリアライズによる `MemoryError` を防止し、`html.parser` フォールバック時は `bytes` を `str` に安全デコードして `ParserRejectedMarkup` を回避する。
- `tohoParser.py` (`TohoKodateParser`): 建物面積のラベルが `延床面積` となっている物件に対してフォールバック抽出する。
- `mizuhoParser.py` (`MizuhoMansionParser`): 物件名に `店舗` / `事務所` 等の事業用キーワードが含まれる物件を `SkipPropertyException(permanent=True)` で除外する。

---

## 追記 (2026-12-15 / Issue #2220): 純 Python GCE REST API ＆ IAP WebSocket v4 トンネル自動フォールバック仕様

### 1. 背景
Antigravity Remote VM 等のサンドボックス環境では、環境側ガード（`gcloud-wrapper`）により `gcloud auth activate-service-account` 等の手動 `gcloud` 認証がブロックされる一方、`GOOGLE_APPLICATION_CREDENTIALS`（サービスアカウント JSON）および `GCP_SA_KEY_JSON` による HTTPS/WSS 通信は利用可能である。

### 2. 仕様
- **純 Python モジュール (`src/crawler/package/utils/gcp_iap_tunnel.py`)**:
  - `GceRestClient`: `google-auth` の認証情報（`GOOGLE_APPLICATION_CREDENTIALS` / `GCP_SA_KEY_JSON` / ADC）で Compute Engine REST API v1 を呼び出し、`get_instance_status` / `start_instance` / `set_machine_type` および `ZONE_RESOURCE_POOL_EXHAUSTED` 時の `e2-small` リトライを提供する。
  - `PurePythonIapTunnelServer`: ローカル TCP プロキシ（例: `127.0.0.1:6033`）として待受け、クライアント接続ごとに GCP IAP TCP Forwarding v4 WebSocket（`wss://tunnel.cloudproxy.app/v4/connect`、サブプロトコル `relay.tunnel.cloudproxy.app`）へ接続し、バイナリフレーム（`0x0001` SID、`0x0004` DATA 16 KiB チャンク、`0x0007` 累計受信バイト ACK）で双方向転送を行う。
- **`LocalProdInfraContext` (`src/crawler/scripts/ops/run_ttl_expired_recrawl.py`)**:
  - CLI オプション `--infra-backend {auto,gcloud,python}`（デフォルト: `auto`）を追加する。
  - `auto` モードでは、`gcloud` CLI が未導入または認証ガード等で失敗し、かつ `google-auth` 認証情報が利用可能な場合、自動的に純 Python バックエンドへフォールバックする。
  - `ensure_tunnel_alive()` ウォッチドッグおよび `__exit__` クリーンアップは純 Python トンネルの死活監視・再起動・停止も一貫して管理する。

---

## 追記 (2026-12-16 / Issue #2232): `run_all_crawlers.py` への純 Python GCE/IAP トンネル＆SA認証自動展開の統合

### 1. 背景
`run_all_crawlers.py` をクラウド/サンドボックス環境（Antigravity Remote VM 等）で実行する際、これまでプロンプト側で `GCP_SA_KEY_JSON` の手動 JSON 書き出しおよび `gcloud auth activate-service-account` / `gcloud compute start-iap-tunnel` を実行する必要があったが、環境側ガードにより手動 `gcloud` 認証がブロックされる。

### 2. 仕様
- **`ensure_gcp_credentials_env()` (`src/crawler/package/utils/gcp_iap_tunnel.py`)**:
  - `GOOGLE_APPLICATION_CREDENTIALS` が既に有効なファイルを指している場合はそのまま返す。
  - 未設定かつ `GCP_SA_KEY_JSON`（生 JSON または Base64 エンコード JSON）が設定されている場合、パーミッション `0600` の一時ファイルへ安全に展開し、`os.environ["GOOGLE_APPLICATION_CREDENTIALS"]` に設定してパスを返す。これにより子プロセス（`main.py` の GCS アップロード、`ensure_resources_stopped.py` 等）も `gcloud` 認証なしで自動的に SA 認証を利用できる。
  - `LocalProdInfraContext.__enter__` の冒頭でも本関数を呼び出す。
- **`run_all_crawlers.py` への統合**:
  - CLI オプション `--ensure-local-prod-infra`、`--infra-backend {auto,gcloud,python}`（デフォルト: `auto`）、`--no-stop-proxysql-on-exit` を追加する。
  - `--ensure-local-prod-infra` 指定時、DB クエリ実行前（`--dry-run` 判定後）に `LocalProdInfraContext` を開始し、ProxySQL VM 起動確認・IAP トンネル開設（`auto` 時は `gcloud` 不可なら純 Python バックエンドへ自動フォールバック）・`SELECT 1` 検証を行い、終了時にトンネル停止およびアイドル時 ProxySQL 安全停止を一貫実行する。
  - `DbLivenessMonitor` にオプショナル引数 `infra_context` を追加し、設定時は `_try_local_proxysql_recovery()` で `infra_context.ensure_tunnel_alive()` を優先呼び出しして純 Python トンネルの自動復旧を行う。

---

## 追記 (2026-12-16 / Issue #2235): 東急リバブル `/kounyu/bunjou/` 非対象分類 ＆ GCE フォールバック拡張

### 1. 背景
- 東急リバブルの新築分譲プロジェクトページ（`https://www.livable.co.jp/kounyu/bunjou/D.../`）は `TokyuKodateParser._reject_non_property_url` で非対象として意図的に除外されており、`UrlRouter` でもルーティング対象外である。しかし、`run_ttl_expired_recrawl.py` の未解決URL判定では `("/jigyo/", "/buyers/business/")` のみが `business_excluded` 扱いだったため、DB上の既存分譲URLが毎回 `unresolved_url` として計上されていた。
- `asia-northeast1-a` で `t2d-standard-1` と `e2-small` が同時に `ZONE_RESOURCE_POOL_EXHAUSTED` となった際、`_start_proxysql_python()` が `e2-small` 1回のみのフォールバックで失敗した。

### 2. 仕様
- **非対象URLセグメントの共通化 (`_EXCLUDED_NON_PROPERTY_URL_SEGMENTS`)**:
  - `("/jigyo/", "/buyers/business/", "/kounyu/bunjou/")` を共通定数として定義し、`_fetch_and_enqueue_batch_target` および `crawl_single_ttl_target` の双方で `parser is None` 時に `business_excluded` を返す。
- **GCE マシンタイプ・フォールバックチェーン (`_PROXYSQL_FALLBACK_MACHINE_TYPES`)**:
  - `_start_proxysql_python()` で `ZoneResourcePoolExhaustedError` 発生時、`("e2-small", "e2-medium", "n2-standard-2", "n2d-standard-2")` を順次試行し、起動成功した時点で処理を継続する。全候補枯渇時のみ例外を再送出する。

---

## 追記 (2026-12-17 / Issue #2255): VM サスペンド / クロック飛び時の Watchdog 誤検知防止 ＆ 親管理 IAP トンネル下での子プロセス `gcloud` 呼び出し抑止

### 1. 背景
- リモート VM やホスト OS が一時停止（サスペンド）して復帰した際、親プロセス監視ループの 1 ティックでウォールクロック `now` が大きく飛ぶ（例: 825 秒）。従来の `run_all_crawlers.py` / `crawler_watchdog.py` はこのジャンプを補正せず `now - last_act > HANG_THRESHOLD_SEC` を評価していたため、正常稼働中の全アクティブジョブが復帰直後に一斉に `HangSilentFailure` として SIGKILL されていた。
- 親プロセスが `LocalProdInfraContext`（純 Python IAP トンネル）で `127.0.0.1:6033` を管理している状態で子プロセスが一時的な MySQL 切断（2013）に遭遇すると、`package/api/differential.py` 経由で `package/api/kenbiya.py` の `_ensure_proxysql_tunnel_ready()` が実行され、認証ガードでブロックされる `gcloud` CLI 実行および 30 秒スリープを繰り返していた。

### 2. 仕様
- **Watchdog クロック飛び補正 (`adjust_watchdog_for_clock_jump` in `src/crawler/package/utils/crawler_watchdog.py`)**:
  - 既定閾値 `DEFAULT_CLOCK_JUMP_THRESHOLD_SEC = 60.0`（環境変数 `CRAWLER_CLOCK_JUMP_THRESHOLD_SEC` で上書き可能）。
  - 親ループの前回時刻 `prev_loop_now` と現在時刻 `now` の差分 `delta = now - prev_loop_now` が閾値を超過した場合、全アクティブジョブの `start_t`、`last_act`（上限 `now`）、`last_check_t` を `+delta` シフトしてサスペンド時間を無進捗・タイムアウト経過時間から除外する（サスペンド前の実無進捗時間はそのまま維持するため、真にハングしているジョブの検知能力は損なわない）。
  - `run_all_crawlers.py` の監視ループ冒頭（`update_watchdog_progress` / `check_job_hung` 実行前）で本関数を毎ティック呼び出す。
- **親管理 IAP トンネル環境変数 (`CRAWLER_PARENT_MANAGES_PROXYSQL_TUNNEL=1`)**:
  - `run_all_crawlers.py` で `infra_context` が有効な間、`os.environ["CRAWLER_PARENT_MANAGES_PROXYSQL_TUNNEL"] = "1"` を設定して子プロセスへ伝播する（終了時に復元）。
  - `package/api/kenbiya.py` の `_ensure_proxysql_tunnel_ready()` は、本環境変数が有効（`1`/`true`/`yes`）な場合、`gcloud` CLI を一切起動せず、親管理トンネルの復旧を短時間リトライ（既定 3 回 × 2 秒間隔の `SELECT 1`）で確認して即座に制御を返す。

---

## 追記 (2026-12-17 / Issue #2274): Playwright Chromium バイナリ自動フォールバック（`smtrc` / `mizuho` Exit Code 1 根治）

### 1. 背景
クラウド / リモート VM 環境で `pip install -r src/crawler/requirements.txt` を実行すると、導入された `playwright` パッケージが期待する Chromium リビジョン（例: `chromium-1259` / `chromium_headless_shell-1259`）と、環境側 `PLAYWRIGHT_BROWSERS_PATH` にプリインストール済みのリビジョン（例: `chromium-1255`）が不一致となり、`smtrc`（4 種別）および `mizuho`（4 種別）等の Playwright 起動が `BrowserType.launch: Executable doesn't exist`（Exit Code 1）でクラッシュする事象が発生した。

### 2. 仕様
- **共通ユーティリティ (`src/crawler/package/utils/playwright_utils.py`)**:
  - `resolve_chromium_executable_path(browser_type=None, headless=True) -> str | None`:
    1. 環境変数 `PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH` が指定され実在する場合はそれを返す。
    2. `browser_type.executable_path` が実在し、かつ `headless=True` 時に対応する `chromium_headless_shell` も存在するか非ヘッドレスであれば `None`（Playwright 標準動作）を返す。
    3. 既定バイナリが不在の場合、`PLAYWRIGHT_BROWSERS_PATH`（および `~/.cache/ms-playwright`）配下の既存 `chromium-*` バイナリ（最新リビジョン優先）➔ システム導入済み `google-chrome` / `google-chrome-stable` / `chromium` / `chromium-browser` の順で実在する実行ファイルを返す。
  - `build_chromium_launch_kwargs(browser_type=None, **kwargs) -> dict[str, Any]`:
    - `executable_path` 未指定（または指定先が不在）の場合に `resolve_chromium_executable_path()` の結果を自動補完する。
- **全 Playwright 起動箇所への統一適用**:
  - `smtrcParser.py`、`mizuho_bypass.py`、`reguideParser.py`、`athomeParser.py`、`kenbiyaParser.py`、`router_controller.py`、`crawl_smoke_engine.py` の全 `chromium.launch(...)` で `build_chromium_launch_kwargs()` を使用する。

---

## 追記 (2026-12-19 / Issue #2322): Python コードベースからの `gcloud` CLI 直接呼び出しの完全撤廃

### 1. 背景
Issue #2220 / #2232 で純 Python の GCE REST API / IAP WebSocket v4 トンネル（`GceRestClient` / `PurePythonIapTunnelServer`）を導入したが、`kenbiya.py`・`gcp_resources.py`・`run_ttl_expired_recrawl.py`・`run_all_crawlers.py` に `gcloud` CLI をサブプロセス起動する経路（および `--infra-backend=gcloud` / `auto` の CLI 優先分岐）が残存していた。

### 2. 仕様
- **純 Python GCP API への完全統一**:
  - `src/crawler/package/utils/gcp_iap_tunnel.py`:
    - `GceRestClient.get_instance_status_and_machine_type(project_id, zone, instance_name)` を追加し、`status` と `machineType` ベース名を Compute Engine REST API v1 で直接取得する。
  - `src/crawler/package/utils/gcp_resources.py`:
    - `gcloud` CLI 依存の `retry_start_with_fallback_machine_types_gcloud` を削除し、純 Python REST クライアントを用いる `retry_start_with_fallback_machine_types_rest` へ置換する。
  - `src/crawler/package/api/kenbiya.py`:
    - ProxySQL VM の起動・フォールバック（`_start_proxysql_vm_if_needed`）および IAP トンネル起動（`_launch_proxysql_iap_tunnel`）を `GceRestClient` + `PurePythonIapTunnelServer` の純 Python 実装へ完全移行し、`gcloud` サブプロセス起動を全廃する。
  - `src/crawler/scripts/ops/run_ttl_expired_recrawl.py` ＆ `src/crawler/scripts/ops/run_all_crawlers.py`:
    - `LocalProdInfraContext` から `gcloud` CLI サブプロセス起動経路（`_resolve_gcloud_binary` / `_spawn_iap_tunnel_process` / `gcloud` 分岐）を完全削除し、常時純 Python バックエンド（`--infra-backend=python` 固定）で動作させる。
- **アーキテクチャ・ハーネスによる再発防止**:
  - `src/crawler/tests/unit/test_architecture_harness.py` に、`src/crawler/` 配下の実行コード（`tests/` 除く）で `gcloud` / `gsutil` / `bq` CLI をサブプロセス呼び出しするコードが混入していないことを AST 静的検査で常時検証するゲートを追加する。

---

## 追記 (2026-12-20 / Issue #2335): Kenbiya ルーター未設定時 PPPoE スリープ抑止・`TtlDirectDetailProc` サーキットブレーカー適用・クロスパス/投資売地パーサー修正

### 1. 背景
14日TTL経過物件の本番日次再クロールにおいて以下のコード・パーサー起因の障害が発生した：
1. **Kenbiya 503 PPPoE スリープ連鎖 (`kenbiyaParser.py`)**: ルーターパスワード未設定のリモートVM/クラウド環境で HTTP 503 を受信した際、`_handle_503_with_pppoe_recovery()` がルーター認証情報の有無を確認せず無操作の `disconnect_wan_pppoe()` 後に 600 秒スリープし、`Hard timeout (180s)` を毎 URL 踏んで Playwright プール（2ワーカー）を閉塞させていた。
2. **`TtlDirectDetailProc` のサーキットブレーカー未参照 (`run_ttl_expired_recrawl.py`)**: 共有 `ClientSession` 経由の `_execute_single_detail_fetch()` で `_detail_circuit_breaker.is_open(host)` 判定が抜けており、`CIRCUIT_BREAKER_OPEN` 後も `toushi.homes.co.jp` や `re-guide.jp`（Playwright）へリクエストし続けていた。また `ServerBusyException` 受信時にホスト単位ブレーカーへ記録されず、グローバル `_server_busy_abort_event` で他社へ波及するリスクがあった。
3. **`MitsuiTochiParser` / `MitsuiKodateParser` クロスパス直接再クロール誤拒否 (`mitsuiParser.py`)**: 初回クロール時に `PropertyTypeSwitch` により正しいモデルテーブルへ保存されたクロスパス物件（例: `/buy/kodate/` の土地、`/buy/tochi/` の戸建）を直接再クロールした際、`_switched_from_property_type` 未設定のため URL パスだけで `SkipPropertyException` を送出し、誤サーキットブレーカー発動を引き起こしていた。
4. **Sumifu / Odakyu 投資用売地の永久除外漏れ (`sumifuParser.py`, `odakyuParser.py`)**: オーナーチェンジ/想定賃料記載の売地が投資パーサーへスイッチされた際に `permanent=False` の `SkipPropertyException` となり、`transient_skipped` として毎回残留していた。

### 2. 仕様
- **`KenbiyaParserBase._handle_503_with_pppoe_recovery()` (`src/crawler/package/parser/kenbiyaParser.py`)**:
  - `get_router_host()` および `get_router_password()` のいずれかが未設定の場合は PPPoE ローテーション不能環境とみなし、スリープ・ロック取得を行わず即座に `False` を返す。
- **`TtlDirectDetailProc` (`src/crawler/scripts/ops/run_ttl_expired_recrawl.py`)**:
  - `_execute_single_detail_fetch()` の先頭で `_detail_circuit_breaker.is_open(host)` を検証し、オープン中のホストは即座に `None` を返してスキップする。取得成功時は `_detail_circuit_breaker.record_success(host)` を呼ぶ。
  - `_classify_fetch_exception()` をオーバーライドし、`ServerBusyException` 受信時はグローバル `_server_busy_abort_event` を発火せず、当該ホストに対して `_detail_circuit_breaker.record_skip(host)` を記録して `(None, False, None)` を返す。
- **`MitsuiTochiParser` / `MitsuiKodateParser` (`src/crawler/package/parser/mitsuiParser.py`)**:
  - URL パスガードで弾く前に、HTML のタイトル・本文・スペックから `PropertyTypeDetector.detect(url="", ...)` が自パーサーの `property_type`（`tochi` / `kodate`）と一致するか確認し、一致する場合は正当なクロスパス物件としてパースを許可する。
- **`SumifuParser._check_sumifu_url_guard()` & `OdakyuInvestmentParser` (`sumifuParser.py`, `odakyuParser.py`)**:
  - クロスタイプ URL 拒否（`SumifuParser._check_sumifu_url_guard`）および `OdakyuInvestmentParser` での利回り/賃料欠損スキップに `permanent=True` を付与し、非対象レコードの永久除外（`delisted` 遷移）とサーキットブレーカー誤カウント防止を徹底する。

---

## 追記 (2026-12-20 / Issue #2338): Athome / Mizuho の非対象・異常データ除外スキップへの `permanent=True` 統一適用

### 1. 背景
14日TTL経過物件の本番日次再クロールにおいて、`AthomeInvestmentApartmentParser._athome_reject_residential_shumoku()` が `permanent=False` で 10 連続 `SkipPropertyException` を送出した結果、`www.athome.co.jp` に対して `[CIRCUIT_BREAKER_OPEN]` が誤発動し、残り約 1,100 件の正常な物件が巻き添えスキップされた。また、`AthomeMansionParser` / `AthomeKodateParser` / `AthomeTochiParser` の面積欠損・異常低価格・タウンハウス除外および `MizuhoKodateParser`（事業用事務所/店舗・`/investors/` URL）・`MizuhoInvestmentParser`（利回り/賃料欠損）も `permanent=False` のため `transient_skipped` に残留していた。

### 2. 仕様
- **`src/crawler/package/parser/athomeParser.py`**:
  - データ品質・種別非対象に基づくすべての `SkipPropertyException`（`AthomeMansionParser` の面積/所在階/低価格/タウンハウス、`AthomeKodateParser` の `buy_other` 面積欠損、`AthomeInvestmentApartmentParser` の居住用混在/両面積欠損、`AthomeTochiParser` の土地面積欠損）に `permanent=True` を統一付与する。
- **`src/crawler/package/parser/mizuhoParser.py`**:
  - `MizuhoKodateParser` の `/investors/` URL 拒否および事業用キーワード（事務所・店舗・工場・倉庫・ビル・アパート等）拒否、ならびに `MizuhoInvestmentParser` の利回り/賃料欠損スキップに `permanent=True` を統一付与する。

---

## 追記 (2026-12-21 / Issue #2349): 健美家（`kenbiya`）TTL再クロールのローカル専用独立化

### 1. 背景
健美家（`kenbiya`）はクラウド環境からのアクセス時に HTTP 503 を返すため、ローカル環境のルーター PPPoE ローテーション経由で実行する必要がある。従来の全社共通 `run_ttl_expired_recrawl.py` に健美家が混在していると、クラウド日次TTL再クロール時に無駄な 503 スキップ・Playwright ワーカー消費が発生し、ローカル側でも健美家単体の独立スケジュール管理ができない。

### 2. 仕様
- **全社／クラウド用ランナー (`src/crawler/scripts/ops/run_ttl_expired_recrawl.py`)**:
  - `DEFAULT_LOCAL_ONLY_COMPANIES = frozenset({"kenbiya"})` を定義し、`--company` 未指定（全社実行）かつ `--include-kenbiya` 未指定時はデフォルトで `kenbiya` を除外リスト（`exclude_company`）へ自動合流させる。
  - `--company kenbiya` 明示時、または `--include-kenbiya` 指定時は従来どおり `kenbiya` を対象に含める（後方互換維持）。
- **健美家専用ローカル独立ランナー (`src/crawler/scripts/ops/run_kenbiya_ttl_recrawl.py`)**:
  - `run_ttl_expired_recrawl` の共通エンジン（`LocalProdInfraContext` / `_run_job_body`）を再利用し、対象会社を `kenbiya` 固定、並列度をレートリミット耐性のある `1` 固定デフォルト（`concurrency=1`, `domain_concurrency=1`, `weak_domain_concurrency=1`, `playwright_concurrency=1`）、日次平準化デフォルト `--ttl-days 14 --company-ratio-quota 14` で実行する。
  - `--dry-run` および `--no-router-pppoe` 以外の実クロール時は、開始前に `ensure_router_pppoe_reconnected()`、終了時（`finally`）に `ensure_router_pppoe_disconnected()` を安全に実行する。
- **ローカル定期実行タスク登録 (`src/crawler/scripts/ops/setup_daily_kenbiya_ttl_recrawl_task.ps1`)**:
  - Windows タスクスケジューラに `RealEstateCrawler_DailyKenbiyaTtlRecrawl` として健美家専用 TTL 再クロールをヘッドレス独立登録する。
  - 既存の `setup_daily_ttl_recrawl_task.ps1` にも `--exclude-company kenbiya` を明示する。

---

## 追記 (2026-12-26 / Issue #2509): 重複・未正規化 `PropertyEvaluation` 行のバッチフラッシュ時自動退避（無限再クロール防止）

### 1. 背景
`PropertyEvaluation` テーブルに同一正規化URLの旧クエリ付きレコード（例: `https://www.athome.co.jp/buy_other/1000513491/?BKLISTID=001LPC&SEARCHDIV=1&sref=list_simple`, `is_published=True`, `last_detail_fetched_at=None`）と正規化済みレコード（`https://www.athome.co.jp/buy_other/1000513491/`）が併存する場合、従来の `_flush_fetched_batch_sync_once` は以下2点の不備により旧クエリ付きレコードを一切更新せず放置していた：
1. `all_urls` に `item.pageUrl` のみを採用し `target.property_url` および `target.evaluation_id`（PK）を検索条件に含めていなかった。
2. `_index_existing_by_norm_url` で正規化済み代表行 1 件のみを取り出して更新し、同一正規化キーに属する重複行を破棄していた。

その結果、旧クエリ付き重複行が毎回 `is_published=True, last_detail_fetched_at=None` のまま残留し、同一URL群が日次TTL再クロールで無限に再取得され続けていた。

### 2. 仕様
- **`_build_url_lookup_candidates` (`src/crawler/scripts/ops/run_ttl_expired_recrawl.py`)**:
  - 元URL・正規化URL（末尾スラッシュ有無）に加え、クエリ文字列付きURLのパス末尾スラッシュ有無バリエーション（`path/?query` ⇄ `path?query`）も検索候補に含める。
- **`_flush_fetched_batch_sync_once` (`src/crawler/scripts/ops/run_ttl_expired_recrawl.py`)**:
  - `all_urls` に `entry.target.property_url` と `entry.item.pageUrl` の双方を含め、`PropertyEvaluation` の一括検索条件に `Q(property_url__in=url_candidates) | Q(pk__in=eval_ids)` を適用する（`eval_ids` が空の場合は従来通り `property_url__in` のみで後方互換維持）。
  - 同一正規化URLキーに属する全 `PropertyEvaluation` 行および `entry.target.evaluation_id` 該当行のうち、正規化済み代表行（`canonical_eval`）へ最新状態（`active`/`delisted`/`parser_failed`）を反映した上で、残余の重複行すべてを `is_published=False`・`delisted_at` 設定・`last_detail_fetched_at=now_ts`・`needs_recrawl=False` で自動退避（`bulk_update`）する。

---

## 追記 (2026-12-26 / Issue #2513): 14日TTL超過物件の日次再クロールにおける 1/14・日次上限クォータ制限の撤廃（全件対象化）

### 1. 背景
初期の大量未更新物件スパイク消化が完了し、定常運用フェーズでは 14日TTL を超過した掲載中物件を毎日全件対象としても処理可能となったため、全社 1/14 平準化制限（`--company-ratio-quota 14`）および日次上限（`--daily-quota 8500`）を標準運用から撤廃する。

### 2. 仕様
- **標準日次運用方針**:
  - 14日TTL（`--ttl-days 14`）を超過している掲載中物件は、全社・全件を毎日の再クロール対象とする（`--company-ratio-quota` / `--daily-quota` は標準運用では指定しない）。
  - CLI オプション（`--company-ratio-quota`, `--daily-quota`, `--company-quota`）自体は緊急時の手動制御および後方互換性のために引き続き保持する（デフォルト `None`）。
- **健美家専用ローカルランナー (`src/crawler/scripts/ops/run_kenbiya_ttl_recrawl.py`)**:
  - `DEFAULT_KENBIYA_COMPANY_RATIO_QUOTA` を `14` から `None` に変更し、未指定時は 14日超過した健美家物件を全件対象とする。
- **定期タスク登録スクリプト (`setup_daily_ttl_recrawl_task.ps1`, `setup_daily_kenbiya_ttl_recrawl_task.ps1`)**:
  - `--company-ratio-quota 14` および `--daily-quota 8500` を引数から削除し、`--ttl-days 14` 全件対象で登録する。

---

## 追記 (2026-12-28 / Issue #2571): WAFブロック対象 3 社（`homes`, `reguide`, `keikyu`）の TTL 再クロールデフォルト除外

### 1. 背景
14日TTL超過物件の本番日次再クロールにおいて、実HTTPレスポンス確認の結果、以下の 3 社が恒常的に WAF ブロック（AWS WAF HTTP 202 / Cloudflare WAF HTTP 403）により全件スキップ（計約 2 万件の `transient_skipped`）となっていることが確認された：
- `homes`（`toushi.homes.co.jp`: AWS WAF HTTP 202）
- `reguide`（`re-guide.jp`: AWS WAF HTTP 202）
- `keikyu`（`www.keikyu-sumai.com`: Cloudflare WAF HTTP 403）

### 2. 仕様
- **`src/crawler/scripts/ops/run_ttl_expired_recrawl.py`**:
  - `DEFAULT_WAF_BLOCKED_COMPANIES: frozenset[str] = frozenset({"homes", "reguide", "keikyu"})` を定義する。
  - CLI オプション `--include-waf-blocked`（デフォルト `False`）を追加する。
  - `_resolve_effective_exclude_company()` は `--company` 未指定（全社実行）かつ `--include-waf-blocked` 未指定時、`DEFAULT_WAF_BLOCKED_COMPANIES` を自動的に `exclude_company` へ合流させる。
  - `--company homes` 等の明示指定時、または `--include-waf-blocked` 指定時は従来どおり対象に含める。


## Update (#2661): Permanent Local Phase 3 WAF Sites
- Added `LOCAL_PHASE3_WAF_SITES = ("homes", "smtrc", "keikyu", "reguide")` as SSOT in `src/crawler/package/utils/crawl_jobs.py` because `homes`, `smtrc`, and `keikyu` are blocked by WAF from Cloud Run IPs.
- Added `--phase3-local-waf` flag to `src/crawler/scripts/ops/run_all_crawlers.py` (equivalent to `--sites=homes,smtrc,keikyu,reguide --no-skip-portals`).
---

## 追記 (2026-12-30 / Issue #2659): WAFブロック対象への `smtrc` 追加（4 社デフォルト除外）

### 1. 背景
直近 10 日間（2026-12-21 〜 2026-12-30）の GCS 失敗テレメトリ（`runs/*/failures/`）において、`smtrc`（三井住友トラスト不動産）がクラウド IP からの WAF チャレンジ（144 bytes ブロック）および HTTP 503 により 10/10 日連続で失敗していることが確認された。

### 2. 仕様
- **`src/crawler/scripts/ops/run_ttl_expired_recrawl.py`**:
  - `DEFAULT_WAF_BLOCKED_COMPANIES: frozenset[str] = frozenset({"homes", "reguide", "keikyu", "smtrc"})` へ `smtrc` を追加する。
  - `--company` 未指定かつ `--include-waf-blocked` 未指定の全社実行時は `smtrc` も自動的に除外対象へ合流する。
  - `--company smtrc` の明示指定時、または `--include-waf-blocked` 指定時は従来どおり対象に含める。

