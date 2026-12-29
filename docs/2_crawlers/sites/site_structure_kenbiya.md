# 健美家 (Kenbiya) サイト構造および通信仕様仕様書

## 1. 概要
健美家（Kenbiya）は、一棟アパート・一棟マンション・区分マンション・戸建て・土地等の収益・投資用不動産を中心とした大手ポータルサイトである。
本ドキュメントでは、健美家のURL体系、F5 BIG-IP WAFによるレートリミット挙動（HTTP 429）、およびクローラー・価格推定APIでの耐障害性向上仕様を定義する。

## 2. URL体系およびクロール対象エリア (Issue #1762)
- クロール対象エリア（全5種別共通：区分マンション `/pp1/`、一棟アパート `/pp2/`、一棟マンション・ビル `/pp3/`、土地 `/pp5/`、戸建賃貸 `/pp8/`）:
  - 東京都: `https://www.kenbiya.com/<category>/s/tokyo/`
  - 神奈川県: `https://www.kenbiya.com/<category>/s/kanagawa/`
  - 埼玉県: `https://www.kenbiya.com/<category>/s/saitama/`
  - 愛知県: `https://www.kenbiya.com/<category>/t/aichi/`
- 物件詳細URL: `https://www.kenbiya.com/pp2/s/<prefecture>/<city>/.../re_<property_id>/`
- メール通知URL: `https://www.kenbiya.com/.../?utm_source=newmail&utm_medium=email&utm_campaign=newmail`
- 追跡用クエリパラメータ（`utm_*`, `mail_*` 等）は物件特定には無関係であり、パースおよび保存前に `UrlMatcher.normalize()` により除去・正規化を行う。
- ただし物件識別子がクエリに載るサイト（Rearie の `?id=` 等）では識別子クエリを保持する（Issue #317）。

## 3. WAF & レートリミット (HTTP 429) / IPブロック対策と住宅用Proxy運用仕様
### 3.1 挙動
- 健美家のフロントには F5 BIG-IP WAF が配置されており、短時間の連続アクセスやデータセンターIP等に対して `HTTP 429 Too Many Requests` や `HTTP 403 Forbidden`（IPブロック）を返却する。
- 429/403発生時は一時的なIP制限状態となり、極めて短いスリープ（2〜4秒）では解除されない。

### 3.2 回避・ハンドリング仕様
1. **User-Agent ローテーション**:
   - 古いハードコードUA（Chrome 123等）を廃止し、最新のモダンブラウザUA（Chrome 130+, Safari 17+, Firefox 132+）をリクエスト毎にローテーション適用する。
2. **住宅用Proxy（Residential Proxy）の選択的適用 (Issue #1486)**:
   - 従量課金の住宅用Proxyを健美家に限定して投入できるように、`KENBIYA_PROXY_URL`（またはフォールバックとして `RESIDENTIAL_PROXY_URL`）環境変数をサポートする。
   - `KenbiyaParserBase._getContent` の `aiohttp.ClientSession.get(..., proxy=...)` に設定済みProxyを自動注入する。
   - Proxy未設定時（デフォルト）は従来通り直接アクセスを行い、既存動作との完全な後方互換性を維持する。
3. **Playwright フォールバック時の Proxy 連動 ＆ ギガ浪費防止ガード**:
   - HTTP 403検知時に発動する Playwright ヘッドレスブラウザ処理（`_fetch_with_playwright`）にも同一Proxy設定を連動させる。
   - 従量課金通信量を最小化（1件あたり50〜70KBを死守）するため、Playwright ページ内での画像・メディア・フォント・スタイルシート等の静的リクエストをルート遮断（`page.route("**/*", abort)`）する。
4. **RateLimitedException の導入**:
   - HTTP 429 を単なるタイムアウト（504）や一般的パース失敗（422）と混同せず、`RateLimitedException` として明示的に捕捉・分類する。
5. **API レスポンスマッピング**:
   - `/api/evaluation/predict-by-url` において `RateLimitedException` を検知した場合、HTTP 429 `TARGET_SITE_RATE_LIMITED` を返却し、呼び出し元に適切な待機・再試行を促す。
4. **Playwright フォールバック時の静的アセット取得遮断 (Issue #1484)**:
   - WAFブロック時の Playwright ステルス取得において、画像（png, jpg, webp 等）、CSS、フォント（woff, ttf 等）、メディア等の静的アセットへのリクエストを `page.route` で即座に `abort()` 遮断する。
   - これにより、健美家サーバーおよび WAF への通信負荷を最小化し、ページ描画時間とメモリ使用量を大幅に低減する。



## curl_cffi TLSプロファイル・ヘッダー分散仕様
- `KENBIYA_IMPERSONATE` 環境変数が未設定の場合、`_IMPERSONATE_PROFILES`（`safari15_5`, `edge101`, `chrome124`, `chrome110`, `safari17_0`）からランダムに選択する。
- `Accept-Language` ヘッダーも `_ACCEPT_LANGUAGES` からランダムに選択し、単一プロファイルによる 429 レートリミット遮断を回避する。

## 4. HTTP 503 検知時の `wan_pppoe` 10分間隔 IP 変更確認ループおよび ProxySQL 自動復旧仕様 (Issue #1826, #1832)
- HTTP 503 検知時、リーダープロセスは切断前にルーター上の `wan_pppoe` の現在 IPv4 アドレス（`_get_wan_pppoe_ip()`）を取得したうえで `ifdown wan_pppoe` を実行し、デフォルト **600秒（10分）**（`KENBIYA_PPPOE_ROTATE_WAIT_SEC`）待機後に再接続・ルーティングリロードを行う。
- 再接続後に再度 `_get_wan_pppoe_ip()` で IP を確認し、**旧 IP から変更されていれば即座に再開**する。
- **IP が変わっていない場合**は、全プロセス共有の `rotating_until` を延長したうえで再度 `ifdown wan_pppoe` → 10分待機 → 再接続 → IP 確認のサイクルを IP が変わるまで繰り返す（安全上限: `KENBIYA_PPPOE_ROTATE_MAX_ATTEMPTS`、デフォルト 24 回）。
- フォロワープロセスは共有状態の `rotating_until` が解除（`0.0`）されるまでループ待機し、リーダーの複数サイクル延長にも一体連動して追従する。
- `wan_pppoe` 再接続時（503 ローテーション復帰・定期クールダウン復帰）には、必ず `_ensure_proxysql_tunnel_ready()` により `127.0.0.1:6033` へ `SELECT 1` で疎通確認を行い、未起動・切断状態であれば `proxysql-instance-prod` の起動および IAP トンネルの再確立を自動実行する。

## 5. WAF Cookie TTL 管理・HTTP 200 フォールバック検知・PPPoE 待機定数統一仕様 (Issue #1857, #1860)
- **curl_cffi `AsyncSession` 再利用 (Issue #1860)**: パーサーインスタンス単位で `curl_cffi.requests.AsyncSession` を再利用し、サーバーからの `Set-Cookie` と TLS セッションを維持する。WAF Cookie の TTL 満了・403・429・503 ローテーション・フォールバック検知時は `_invalidate_waf_cookies()` によりバージョンを更新し、次回リクエストでセッションを安全に再生成する。
- **WAF Cookie TTL 管理**: `_warmup_waf_cookies()` で取得した WAF Cookie の取得時刻（`_waf_cookies_fetched_at`）を保持し、`KENBIYA_WAF_COOKIE_TTL_SEC`（デフォルト `1200` 秒 = 20分）経過時に約30分の失効前に自動で再取得する。
- **HTTP 200 東京都1ページ目フォールバック検知 (`_is_stale_tokyo_fallback`)**: WAF Cookie 失効や IP シャドウバン時に健美家側が HTTP 200 のまま「東京都1ページ目（`li.next a` / `a[rel="next"]` が `/ppX/s/tokyo/n-2/` または `<h1>` が `東京都の`）」を返す挙動を、2ページ目以降（`/n-2/`〜）および東京以外のエリア（神奈川・埼玉・愛知）に対して検知し、1回目は Cookie 再取得リトライ、2回目以降（`attempt >= 1`）も解消しない場合は自動で `_handle_503_with_pppoe_recovery()`（PPPoE IP ローテーション）へフォールバックする。
- **PPPoE 待機定数・ルーター操作の統一**: デフォルト待機時間を `DEFAULT_KENBIYA_PPPOE_WAIT_SECONDS = 600.0`（10分）に集約し、定期クールダウン（`COOLDOWN_REST_SECONDS`）と 503 ローテーション（`KENBIYA_PPPOE_ROTATE_WAIT_SEC`）の双方から参照する。また `disconnect_wan_pppoe()` / `reconnect_wan_pppoe()` を共通ヘルパーとして利用する。
- **詳細取得ワーカー待機タイムアウト延長 ＆ 共有 IAP トンネル保護・自動復旧 (Issue #1865 / #1899)**: PPPoE ローテーションを複数回挟む大規模クロールで途中打ち切りにならないよう、`CRAWLER_FIRE_AND_FORGET_WAIT_TIMEOUT` のデフォルトを `86400.0` 秒（24時間）に設定する。また、`run_ttl_expired_recrawl.py` の `LocalProdInfraContext.__exit__` では他のクローラープロセス稼働中は共有 IAP トンネル（`127.0.0.1:6033`）を終了せず維持し、`api.py` の詳細保存処理（`_save_with_db_recovery`）でも `OperationalError` 検知時に ProxySQL / IAP トンネル自動復旧＋リトライを行う。
- **2フェーズ一覧優先クロール (Issue #1873, #1876)**: `_KenbiyaStartBase` で `_defer_detail_dispatch_until_list_complete() -> True` を有効化し、`kenbiya_routes.py` から東京・神奈川・埼玉・愛知の4都県 URL を1回の `.main((...))` 呼び出しでまとめて渡すことで、**4都県すべての一覧ページを先に全件巡回して全URLを積み上げ切ってから**（東京の詳細キューによる他3県一覧の阻害や詳細ワーカーとのレート競合を排除してから）、4都県分の差分判定および詳細取得フェーズへ一括投入する。
- **種別URL防衛ガード (`KenbiyaKodateParser` / Issue #1797)**: `KenbiyaKodateParser._parsePropertyDetailPage` において、`pageUrl` に土地種別パス `/pp5/` が含まれる場合は `SkipPropertyException` を送出し、土地物件が戸建てモデルへ混入して `建物面積が未抽出` 異常となることを防止する。
- **広大土地・築古マンション低価格バリデーション (Issue #1461, #1798)**: `PropertyDataValidator` において、10,000㎡以上の広大な低価格土地（山林・原野等）は平米単価 1円/㎡ 以上を許容し、築40年以上かつ50万円以上の実在する築古マンションも正当な低価格物件として許容する。
- **借地権フォールバック抽出および ML 特殊ネガティブ条件特徴量強化 (Issue #2029)**:
  - `KenbiyaParserBase._parseRights` はスペック表の `土地権利`・`権利形態`・`権利`・`敷地権利`・`土地権利形態` を優先参照し、未記載時はページ本文から否定表現（`借地権なし` 等）を除外した上で `定期借地権`・`旧法借地権`・`普通借地権`・`借地権`・`賃借権`・`地上権`・`底地` をフォールバック抽出する。
  - `package/ml/features/building.py` の `extract_bm_and_text_flags` において、`is_leasehold` の判定を否定表現除外＋広範な借地系語彙（`定期借地|旧法借地|新法借地|転借地|借地権|借地|賃借権|地上権|底地`）へ拡張し、さらに特殊ネガティブ条件バイナリ特徴量 `has_negative_special_condition`（`2棟あり|2棟一括|複数棟|残置物|ボロ戸建|解体前提|要解体|傾斜地|急傾斜|不整形地|事業用地|投資用|現況渡し`）を追加して全4種別の `FEATURE_SETS` に組み込む。
  - `send_recommendations.py` の `is_leasehold_property` の参照フィールドに小文字 `tochikenri` を追加し、Kenbiya モデル等の借地権物件の取りこぼしを防止する。

## Auto-Heal 仕様追記 (#1797)
- **一覧抽出時のカテゴリパス厳格化**: `KenbiyaParserBase.parsePropertyListPage` において、`property_type == "kodate"` は `/pp8/` のみ、`property_type == "tochi"` は `/pp5/` のみを抽出対象とし、サイドバー等の別カテゴリURL（土地 `/pp5/` が戸建てへ混入する等）の誤キューイングを防止する。

## Auto-Heal 仕様追記 (2026-12-10 #1797)
- **PropertyTypeDetector における `/pp5/` 土地カテゴリ判定**: `PropertyTypeDetector._detect_from_url` で `kenbiya.com` の `/pp5/` パスを明示的に `"tochi"` と判定し、タイトルに「隣接戸建2棟」等の戸建語彙が含まれる土地物件であっても、建物・専有面積が未記載であれば最優先で `tochi` に振り分ける（`KenbiyaKodateParser` への混入・建物面積欠損を防止）。

## Auto-Heal 仕様追記 (2026-12-13 #1460, #2039, #2057)
- **非戸建URLの恒久非公開化 (`permanent=True` / #2039)**: `KenbiyaKodateParser._parsePropertyDetailPage` で `/pp5/`（土地）URLを検知した際は `SkipPropertyException(..., permanent=True)` を送出し、既存DBに残存する誤登録レコードを再クロール時に自動非公開化（Delisting）する。
- **想定賃料・想定利回りパースの定型文/但し書きノイズ除去 (#2057)**: `KenbiyaParserBase` の `_parseGrossYield` / `_parseAnnualRent` / `_parseMonthlyRent` において、「想定利回り」「想定年収」「想定年間収入」「想定賃料」ラベルをサポートし、`※...` や注記括弧などの但し書き定型文を除去してから数値抽出を行うことで収益還元価値の誤認識を防止する。
- **新築予定マンション築年数上限の調整 (#1460)**: `PropertyDataValidator._validate_age` の未来年上限を現在年 `+ 5` 年へ引き上げ、大規模再開発タワー等の竣工3〜5年前販売物件（例: 2026年時点で2030年3月完成予定）の誤検知を防止する。

## 仕様追記 (2026-12-14 #2165)
- **バス利用交通表記のパース対応 (`KenbiyaParserBase._parse_traffic` / `BaseParser._extract_bus_stop_from_text`)**:
  - 健美家詳細ページの `交通` 欄に記載される `JR横浜線 橋本駅 バス32分 徒歩5分（バス：関停留所）` のようなバス利用表記を `KenbiyaParserBase._parse_traffic` で抽出し、`railway{N}`・`station{N}`・`busUse{N}=1`・`busWalkMinute{N}`・`busWalkMinute{N}Str`・`busStation{N}`・`railwayWalkMinute{N}`・`walkMinutes{N}` を設定する。
  - `BaseParser._extract_bus_stop_from_text` で `（バス：XXX停留所）` 形式のバス停名を `_extract_standalone_bus_stop` 経由でフォールバック抽出する。
- **全サイト交通領域のバス文言チェック・抽出保証 (2026-12-14 #2172)**:
  - `adcastParser.py` / `hasekoParser.py` / `ietanParser.py` / `tohoParser.py` の全種別 `_parsePropertyDetailPage` で `self._populateTraffic(item, item.traffic)` を明示呼び出しする。
  - `KenbiyaParserBase._parse_traffic` で `"バス" in traffic_text` かつ `busUse1` 未設定時は `self._apply_bus_fields` へフォールバックする。
  - `BaseParser._apply_bus_fields` で1行目に駅名のみ・2行目に `バスN分` がある複数行テキストもフォールバック抽出する。

## 仕様追記 (2026-12-18 #2299)
- **HTTP 403 偽装 `not_found` ブロックページによる誤 Delist 防止**:
  - 健美家はクラウド IP 等からのアクセスをブロックする際、トップページ（`https://www.kenbiya.com/`）や一覧ページを含めた全 URL に対して HTTP 403 と偽装 404 HTML（`id="not_found"` / `ページが見つかりませんでした`）を返す。
  - `KenbiyaParserBase._handle_response_or_403` は HTTP 403 レスポンスを `ListingEndedException` と判定せず、`ServerBusyException`（アクセスブロック／一時スキップ）として扱う。
  - `KenbiyaParserBase._fetch_with_playwright` / `_goto_with_home_warmup` は Playwright の `page.goto()` が返す HTTP ステータス（ホームウォームアップ・ターゲット URL 双方）を検証し、`403` / `429` の場合は偽装 `not_found` HTML を返却せず `ServerBusyException` を送出する。真の掲載終了（`ListingEndedException`）は HTTP 404 または HTTP 200 上の `not_found` / 終了文言ページのみに限定する。

## Auto-Heal 仕様追記 (2026-12-29 #2598)
- **Cloud Run 等でのシステム Chrome 不在時における Playwright バンドル Chromium への自動フォールバック (`KenbiyaParserBase._launch_waf_browser`)**:
  - `KenbiyaParserBase._get_persistent_waf_browser` および `_fetch_chrome_waf_cookies` は、まず実 Chrome（`channel="chrome"`, `headless=False`）の起動を試行する。
  - Cloud Run コンテナ等の `/opt/google/chrome/chrome` 不在またはヘッドレス環境で起動が失敗した場合は、自動的に Playwright バンドル Chromium（`channel` なし、`headless=True`、`--no-sandbox`、`--disable-dev-shm-usage`）へフォールバックして WAF Cookie ウォームアップを継続する。

## 仕様追記 (2026-12-29 #2631)
- **健美家 Playwright プロセス管理・段階的動的 OOM 制御・`curl_cffi.AsyncSession` リーク防止**:
  - **OS 物理空き＋Windows コミット残量のデュアル監視 (`package.utils.resource_limiter.detect_memory_headroom_mb` / `compute_dynamic_playwright_slots`)**:
    - Windows 環境では `GlobalMemoryStatusEx` から物理空きメモリ（`ullAvailPhys`）とコミット残量（`ullAvailPageFile`）の最小値を取得し、Linux/Cloud Run では cgroup 残量と `MemAvailable` の最小値を取得して、`STATUS_COMMITMENT_LIMIT`（`0xc00001ad`）および物理 OOM（`0xe0000008`）を事前防止する。
    - 保護枠（`PLAYWRIGHT_MIN_RESERVE_MB`、既定 `1024 MB`）未満では新規起動スロットを `0`（一時停止）とし、余裕に応じて `PLAYWRIGHT_MB_PER_BROWSER`（既定 `512 MB`）単位で起動可能数を動的算出する。
  - **段階的起動（Slow-Start）・起動スタッガリング・プロセス横断予約 (`package.utils.playwright_utils.DynamicPlaywrightSlotGate` / `CrossProcessPlaywrightCoordinator`)**:
    - 初回起動は必ず `1` スロットから開始し（`PLAYWRIGHT_SLOW_START=true`）、クールダウン（既定 `45秒`）経過後の実測メモリに余裕がある場合のみ `+1` ずつ増枠する。メモリ圧迫検知時は即時縮小し、危険域（`PLAYWRIGHT_HARD_FLOOR_MB`、既定 `512 MB`）継続時は `PlaywrightMemoryExhaustedError` により安全中断する。
    - 連続起動間は `PLAYWRIGHT_LAUNCH_STAGGER_SEC`（既定 `3.0秒`）のスタッガ待機を入れ、さらにプロセス横断のファイルロック付き共有状態（`playwright_memory_gate_state.json`）で起動直後の予約メモリを OS 空きメモリから先行差し引きして同時起動スパイクを防ぐ。
  - **厳格なブラウザプロセス回収 (`managed_playwright_browser`)**:
    - `KenbiyaParserBase._fetch_with_playwright` および `_fetch_chrome_waf_cookies` を `managed_playwright_browser()` 経由へ統一し、タイムアウト付きクローズ（`asyncio.shield`）と起動前後の子プロセス PID 差分追跡による残存ブラウザ／ドライバ強制回収（`atexit` 保護付き）を適用する。
    - `_warmup_waf_cookies` / `_warmup_detail_waf_cookies` にイベントループ単位の `asyncio.Lock`（Double-Checked Locking）を導入して複数ワーカーによる多重ブラウザ起動（Thundering Herd）を防止する。
  - **`curl_cffi.AsyncSession` のイベントループ単位共有再利用**:
    - 1 URL 毎にパーサーインスタンスが新規生成される TTL 再クロール等での大量セッションリークを防ぐため、`KenbiyaParserBase._shared_cffi_sessions` で一覧用・詳細用セッションをイベントループ単位に共有再利用し、WAF Cookie バージョン更新・プロキシ切替・ジョブ終了時に確実に `close()` する。
  - **`run_kenbiya_ttl_recrawl.py` の起動時メモリクランプ**:
    - 起動時に `--playwright-concurrency` を `compute_dynamic_playwright_slots` の結果へ自動クランプし、8 GB RAM 等の低メモリ環境での過並列を防止する。

## Auto-Heal 仕様追記 (2026-12-30 #2567)
- **土地物件の1万円未満プレースホルダー価格スキップ (`KenbiyaTochiParser._parsePropertyDetailPage`)**:
  - 健美家土地（`/pp5/`）において、土地面積が通常サイズ（5㎡超）であっても価格が 1万円未満（`0 <= price < 10,000`、例: `1円` / `0.0万円` 等のダミー・相談用プレースホルダー価格）で掲載される物件が存在する。
  - `KenbiyaTochiParser._parsePropertyDetailPage` では、`0 <= float(item.price) < 10_000` の場合に `SkipPropertyException` を送出して DB 登録および価格異常・平米単価異常の混入を防止する。





