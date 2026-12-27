# 三井住友トラスト不動産 (smtrc.jp) サイト構造・パーサー仕様

## 1. 対象URL・パーサー構成
- **ベースURL**: `https://smtrc.jp`
- **詳細ページURL形式**: `https://smtrc.jp/detail/CompareDetails?propertyCode=<CODE>&pageId=D010`
- **パーサー**: `src/crawler/package/parser/smtrcParser.py`
  - `SmtrcMansionParser` (`SmtrcMansion`)
  - `SmtrcKodateParser` (`SmtrcKodate`)
  - `SmtrcTochiParser` (`SmtrcTochi`)
  - `SmtrcInvestmentParser` (`SmtrcInvestment`)
- **セレクタ設定**: `config/selectors/smtrc.yaml`

## 2. 投資物件（`SmtrcInvestmentParser`）の利回り・賃料抽出仕様 (Issue #775, #2507)
1. **スペック表専用キー優先抽出**:
   - 利回り: `利回り` / `表面利回り` / `想定利回り` / `現行利回り` / `予定利回り` / `満室想定利回り` / `実質利回り`
   - 年間収入: `想定年間収入` / `年間想定収入` / `想定収入` / `現行年間収入` / `年間賃料` / `年間収入`
2. **備考・特記事項フォールバック抽出 (Issue #2507)**:
   - オーナーチェンジ戸建等（例: `A01260145`）ではスペック表に専用欄がなく、`備考` または `特記事項` 欄に全角数字や `約` 付きで記載される場合がある（例: `・年間賃料７８０，０００円　・現行利回り約７．２２％`）。
   - `unicodedata.normalize("NFKC", ...)` で正規化した上で、利回り・年額賃料（`万円`/`円`）・月額賃料（`万円`/`円` → 年額×12算出）をフォールバック抽出する。
3. **非投資・事業用物件の恒久スキップ (Issue #2507)**:
   - 専用キーおよび `備考` / `特記事項` のいずれからも利回り・年間賃料・月額賃料を取得できない自己利用・事業用物件は `SkipPropertyException(..., permanent=True)` を送出し、TTL再クロールにおける `transient_skipped` 滞留とサーキットブレーカー誤加算を防止する。

## Playwright プロキシ透過および curl_cffi 指紋フォールバック仕様 (#2083, #2212, #2214, #2215)
- `SmtrcParser._smtrc_fetch_with_playwright` は `SMTRC_PROXY_URL` / `RESIDENTIAL_PROXY_URL` が設定されている場合、認証情報を含めて Playwright Chromium の `proxy` オプションへ引き渡す。
- `SmtrcParser._sync_smtrc_curl_cffi_get` は `chrome124` で WAF ブロック（<1000 bytes または非 200）が発生した場合に `chrome120` での再試行を行う。
