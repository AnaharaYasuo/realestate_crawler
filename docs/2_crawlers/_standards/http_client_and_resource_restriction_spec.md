# 共通HTTPクライアント設計・MIME制限・リクエスト集約仕様書 (http_client)

## 1. 概要と背景
これまでのクローラーシステムでは、`baseParser.py`、`api.py`、および各個別パーサー（`keioParser`, `rearieParser`, `mizuhoParser` 等）に HTTP リクエスト処理（`aiohttp.ClientSession.get`, `requests.get` 等）が散逸していた。
これにより以下の問題が生じていた：
1. **リクエストヘッダー（`Accept`, `Accept-Language`）の不統一**：サーバー側で最適な圧縮形式（gzip/br）が選択されないリスクや、ブラウザ互換性の欠落によるWAF誤検知。
2. **不要な巨大バイナリ（PDF、動画、zipなど）の無制御ダウンロード**：HTML一覧/詳細ページを巡回する過程で誤ってPDFパンフレットや巨大ファイルを踏んだ場合、数十MBの無駄な通信とメモリを消費する。
3. **リクエスト遮断（Fast Abort）・タイムアウト・リトライ制御の重複と不統一**。

本仕様では、上記を一元管理する共通HTTPクライアントモジュール `package.utils.http_client` を新設し、全クローラー・パーサーのリクエスト処理をここに集約・統一する。

---

## 2. 内部設計

### 2.1 モジュール構成
- ファイルパス: `src/crawler/package/utils/http_client.py`
- 主なインターフェース:
  1. `async_fetch_html_or_data(session, url, ...)`: 非同期HTML/JSON取得関数（パーサー・クローラー用）
  2. `fetch_image_bytes(url, ...)`: 画像専用取得関数（画像解析・ダウンロード用）
  3. `FastAbortNonHtmlException`: 許可されていない Content-Type（PDF等）を検出した際の早期切断例外
  4. `MaxPayloadExceededException`: 許容サイズ（デフォルト10MB）を超過した際のメモリ防衛例外

### 2.2 リソース制限 ＆ 最適化仕様
1. **最適化ヘッダーの自動注入**:
   ```python
   DEFAULT_HEADERS = {
       "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
       "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,application/json;q=0.8,*/*;q=0.7",
       "Accept-Language": "ja,en-US;q=0.9,en;q=0.8",
   }
   ```
2. **`Content-Type` 早期切断（Fast Abort）**:
   - `session.get` 直後、ボディ（Body）をダウンロードする前に `response.headers.get("Content-Type")` を検査。
   - 許可ホワイトリスト:
     - `text/html`
     - `application/xhtml+xml`
     - `application/json`
     - `text/xml`
     - `application/xml`
     - `text/plain`
   - 禁止バイナリ（`application/pdf`, `video/*`, `application/zip`, `application/octet-stream` など）が返された場合、即座に `response.close()` して切断し、ボディをダウンロードしない。
3. **最大ペイロード長ガードレール**:
   - HTML等のテキストであっても、10MBを超える巨大レスポンスはストリーミング読み込みで遮断し、OOM（Out of Memory）を防止する。
4. **画像取得（`fetch_image_bytes`）の防衛**:
   - `Content-Length` を事前検査し、5MBを超える巨大画像は取得をスキップ。
   - `Content-Type` が `image/` で始まることを検証。

---

## 3. 呼び出し箇所の集約

| 呼び出し元 | 従来の処理 | 集約後の処理 |
|---|---|---|
| `package.parser.baseParser.ParserBase._getContent` | 独自 `session.get` ループ | `async_fetch_html_or_data` を呼出 |
| `package.parser.keioParser.KeioMansionParser._fetchJson` | `requests.get` (同期) | `async_fetch_html_or_data` を呼出 |
| `package.parser.rearieParser.RearieParser` | 独自 `session.get` | `async_fetch_html_or_data` を呼出 |
| `package.parser.reguideParser.ReguideParser` | 独自 `session.get` | `async_fetch_html_or_data` を呼出 |
| `package.parser.mizuhoParser.MizuhoParser` | 独自 `session.get` | `async_fetch_html_or_data` を呼出 |
| `package.parser.kenbiyaParser.KenbiyaParser` | 独自 `session.get` | `async_fetch_html_or_data` を呼出 |
| `package.utils.image_handler._fetch_single_pil_image` | 独自 `requests.get` | `fetch_image_bytes` を呼出 |
| `scripts.ops.run_ttl_expired_recrawl.crawl_ttl_expired_targets_async` | 共有 `ClientSession` に旧 `api.header` (UAのみ) | `http_client.DEFAULT_HEADERS` を共有セッション標準ヘッダーに統一 (#1439) |

---

## 4. 期待効果
- **ネットワーク転送量削減**: 不要バイナリ（PDFなど）の誤取得時のトラフィックとメモリ消費を 0% に削減。
- **保守性と可観測性の向上**: ヘッダー仕様変更やWAF対策、プロキシ対応などを `http_client.py` 1箇所で制御可能に。


---

## メモリ最適化およびルーティング保護仕様（Issue #2072）

### 1. Playwright ブラウザ再利用・同時数制限・不要アセット遮断
- `AthomeParser` はリクエストごとに `async_playwright()` / `chromium.launch()` を起動せず、イベントループ単位で共有の Playwright ドライバおよび単一 Chromium ブラウザを再利用する。
- 同時ページ数は環境変数 `LOCAL_DETAIL_CONCURRENCY` / `DETAIL_CONCURRENCY`（デフォルト `1`）に連動した `asyncio.Semaphore` で制限する。
- HTML 解析に不要な静的アセット（`image`, `media`, `font`, `stylesheet`）は `page.route("**/*", ...)` により `route.abort()` で遮断し、レンダラメモリと通信量を最小化する。

### 2. 起動時遅延ロード（Lazy Import）および DOM 即時解放
- `property_type_detector.py` の `google.genai` および `storage.py` の `boto3` / `botocore` はトップレベル import を廃止し、実使用時のみ遅延ロードする（起動時 RSS 約 136MB → 99MB）。
- `api.py` で `item._soup` を破棄する直前に `soup.decompose()` を呼び出し、BeautifulSoup DOM ツリーの循環参照を即時切断してから `gc.collect()` を実行する。

### 3. 共通詳細 URL パターンの誤ルーティング防止
- `UrlRouter` において、ミサワホーム不動産の全種別共通詳細 URL（`realestate.misawa.co.jp/search/sale/detail/`）を `MisawaMansionParser` に強制マッチさせず、一覧クエリ（`bukken_type=9` 等）に限定することで、`MisawaTochi` 等の詳細ページ誤判定を防止する。


## 健美家由来レジリエンス・省リソース施策の全社汎用化（Issue #2117）
- `src/crawler/package/parser/baseParser.py` に `TransientServerErrorException(LoadPropertyPageException)` を追加し、HTTP 500 / 502 / 504 発生時に `ServerBusyException` による全詳細ワーカー一斉中断を行わず、指数バックオフ付きリトライ後に該当URLのみスキップするよう全社共通化（健美家 PR #1994 の汎用化）。
- `src/crawler/package/parser/smtrcParser.py` および `src/crawler/package/utils/mizuho_bypass.py` の Playwright ページ生成時に `image` / `media` / `font` リソースを `page.route("**/*", ...)` で遮断し、帯域・Chromium メモリ消費を削減（健美家 PR #1485 / #1487 の汎用化）。
## ローカル実行時の Windows メモリ検知と詳細ワーカー並列度上限（Issue #2113）
- `src/crawler/package/utils/resource_limiter.py` の `detect_available_memory_mb()` に Windows 向け空きメモリ検知（`_read_windows_mem_mb()`、`GlobalMemoryStatusEx` 利用）を追加し、Windows ホスト環境でも `Undetermined` にならず実メモリ量を判定できるようにする。
- `apply_memory_safe_worker_env(env, avail_mb)` を新設し、空きメモリが 8192 MB 以下のローカル実行時に未指定の `LOCAL_DETAIL_CONCURRENCY` および `LOCAL_CRAWLER_LOCAL_WORKER_CONCURRENCY` へ健美家運用と同様の省メモリ上限値（`2`）を自動適用する。
- `src/crawler/scripts/ops/run_all_crawlers.py` の子プロセス起動時に上記ヘルパーを適用し、`homes` 等の大規模非健美家クローラー並列実行時の OOM を防止する。

## AdaptiveConcurrencyController の全環境・全サイト共通適用と実測キャップ統合（Issue #2901）
- `src/crawler/package/api/api.py`:
  - `_getPararellLimit()` の `IS_CLOUD` 限定ガードを撤廃し、Cloud / リモート VM / ローカルホストの全環境・全サイトの詳細ページで `AdaptiveConcurrencyController.get_effective_concurrency(company=company)` を共通適用する（`CLOUD_DETAIL_CONCURRENCY` / `LOCAL_DETAIL_CONCURRENCY` / `DETAIL_CONCURRENCY` の明示環境変数は引き続き最優先）。
  - `_get_local_worker_concurrency()` の未指定時デフォルト上限を `3` → `8` へ引き上げ、動的並列度制御と整合させる（明示環境変数は最優先）。
- `src/crawler/package/api/adaptive_concurrency.py`:
  - `SITE_CONCURRENCY_CAPS` に 2027-01-02 実測ベンチマーク結果（全件 `200 OK` / エラー 0 件）に基づく上位サイト上限を一元集約：`mitsui: 8`, `nomura: 8`, `sumifu: 8`, `century21: 8`, `mec: 6`, `daikyo: 6`, `tokyu: 4`, `fukuya: 4`, `totate: 4`（既存 WAF 保護上限 `smtrc: 2`, `kenbiya: 1` および脆弱1並列サイト `ietan: 1` を集約）。

## TTL再クロール・異常再クロールへの AdaptiveConcurrencyController 共通適用（Issue #2906）
- `src/crawler/scripts/ops/run_ttl_expired_recrawl.py`:
  - `resolve_company_domain_concurrency()` を `AdaptiveConcurrencyController.SITE_CONCURRENCY_CAPS` および DB 過負荷スロットリング（`is_throttled()` → `THROTTLED_CONCURRENCY = 2`）参照へ共通化する。未登録サイトのみ既存の strong/weak/playwright フォールバックを維持する。
- `src/crawler/scripts/maintenance/recrawl_anomalies.py`:
  - `--concurrency` 未指定時のデフォルト並列度算出に `AdaptiveConcurrencyController.get_effective_concurrency(company=args.company)` を共通適用する。
