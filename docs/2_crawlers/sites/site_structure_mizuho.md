# サイト構造: みずほ不動産販売 (Mizuho)

## 概要
- **サイト名:** みずほ不動産販売 (mizuho-re.co.jp)
- **ベースURL:** `https://www.mizuho-re.co.jp`
- **タイプ:** 居住用（中古マンション, 一戸建て, 土地）および投資用（一棟アパート・マンション、ビル等）

## URLパターン

### 1. スタート・検索結果 (一覧ページ)
- **中古マンション:** `https://www.mizuho-re.co.jp/buyers/search/area/type_Mansion/pref_13/list/`
- **一戸建て:** `https://www.mizuho-re.co.jp/buyers/search/area/type_House/pref_13/list/`
- **土地:** `https://www.mizuho-re.co.jp/buyers/search/area/type_Land/pref_13/list/`
- **投資用:** `https://www.mizuho-re.co.jp/investors/search/area/all_apartment-building-dormitory-office-store-warehouse-factory-land-other/pref_13/list/`
- **注意点:** 
  - 市区町村コード（`city_13102` 等）で指定したエリアに対象物件が0件の場合、みずほサーバーは検索結果0件画面ではなく **HTTP 404 (Not Found)** を返却する仕様となっている。そのため、巡回起点URLは都道府県レベル（`pref_13/list/`）を標準とし、404によるクローラー停止を防止する。
  - 一覧ページはAzure/ASP.NETのWAFおよびJavaScriptレンダリングを要求し、静的HTTPクライアントには`<title>403</title>`（JS有効化要求）を返す。そのため、一覧取得はPlaywright Stealthバイパス（`mizuho_bypass.py`）により動的実行する。

### 2. 詳細ページ
- **居住用URLパターン:** `https://www.mizuho-re.co.jp/buyers/property/[12桁数字]/`
- **投資用URLパターン:** `https://www.mizuho-re.co.jp/investors/property/[12桁数字]/`
- **特徴:** 物件詳細ページは静的HTML取得（aiohttp）で正常に取得可能。

## セレクタ (詳細ページ)

### 共通基本情報
| 項目 | セレクタ | 備考 |
| :--- | :--- | :--- |
| **物件名** | `.detailTitle .h3Title`, `.detailTitle h4` | NEWマーク等のimgを除去 |
| **価格** | テーブル内 `th="価格"` の `td` | 「ローンシミュレーション」等のボタン除去 |
| **所在地** | テーブル内 `th="所在地"` の `td` | 「周辺地図」等のボタン除去 |
| **交通** | テーブル内 `th="交通"` の `td` | |

### 物件スペック (`table`)
テーブル行に複数の `th` と `td` が並ぶ構造（例: `<tr><th>建物面積</th><td>...</td><th>土地面積</th><td>...</td></tr>`）。
`ParserBase._get_specs` により各ペアを辞書化して抽出。

#### 抽出ルール
- **尚早な検証の排除**: 基底パーサー（`MizuhoParser`）では `clean_parsed_item` を呼び出さず、各派生クラス（`MizuhoMansionParser`, `MizuhoKodateParser`, `MizuhoTochiParser`）が種別固有フィールド（間取り、面積、構造等）を設定し終えた後、または `_parsePageCore` / `baseParser` の末尾で一括検証する。
- **Playwright終了処理の安全性**: `mizuho_bypass.py` において、`async with async_playwright()` による自動終了後の二重クローズ例外を安全に処理し、偽陽性のERRORログを出力させない。
- **戸建パーサーの投資用・非住宅混入ガード (Issue #1955)**: `MizuhoKodateParser._parsePropertyDetailPage` では URL に `/investors/` が含まれる場合、または物件名に非戸建・一棟キーワード（`一棟`, `工場`, `倉庫`, `アパート`, `ビル`, `事務所`, `店舗`）が含まれる場合に `SkipPropertyException` を送出し、一棟収益物件や工場の戸建テーブル混入を防止する。
- **交通アクセス所要時間未記載ガード (Issue #1955, #1956)**: 居住用物件（戸建・マンション）において、元HTMLの「交通」欄がバス停名・駅名のみで所要時間（徒歩・バス・車・距離等）の記載自体が存在しない場合は、`SkipPropertyException` を送出して不完全データの登録を防止する。
- **Playwright バイパス時の HTTP 404/410 掲載終了判定 (Issue #2305)**: `aiohttp` で WAF により HTTP 403 を受けた後に `mizuho_bypass.get_mizuho_page_html()` で WAF を通過して HTTP 404/410（かつタイトルに `403` を含まない）を受信した場合、`interpret_mizuho_detail_fetch()` から `ListingEndedException` を直接送出し、`MizuhoParserBase._playwright_bypass_or_raise()` がそのまま伝播する（WAF ブロックや空 HTML 返却時は従来通り `LoadPropertyPageException` を維持して誤売止を防止する）。


## 2026-12-20 Auto-Heal 仕様更新 (#2295, #2296, #2297, #2298)
- 一覧ページ URL（`/search/` または `/list`）取得時に Playwright バイパスが WAF ブロック（`RuntimeError`）となった場合、即座にジョブ失敗とせず空 HTML を返却して `parseRootPage` の公式サイトマップフォールバック（`get_mizuho_links_from_sitemap`）へ遷移させる。

## 2026-12-22 Auto-Heal 仕様更新 (#2295, #2296, #2297, #2298)
- `www.mizuho-re.co.jp` は AkamaiGHost (Akamai Bot Manager) の TLS/JA3 フィンガープリント検査により、標準 `aiohttp` や headless Chromium (`Playwright`) からのアクセスに対して `sitemap_detail_*.xml` および一覧・詳細ページで HTTP 403 を返却する。
- そのため、`mizuho_bypass.py` の `_fetch_sitemap_text()` および詳細ページフォールバック `get_mizuho_page_html()` において、`curl_cffi` (`impersonate="chrome124"`) によるブラウザ TLS 偽装取得を最優先で実行し、失敗時のみ従来の `aiohttp` / Playwright へフォールバックする。

## 2026-12-23 Auto-Heal 仕様更新 (#2295, #2296, #2297, #2298)
- Cloud Run 等のデータセンター IP 環境において Akamai WAF が `curl_cffi` サイトマップ・`aiohttp` サイトマップ・Playwright 一覧ページのすべてに対して HTTP 403 / `<title>403</title>` を返却した場合、`mizuho_bypass.py` (`get_mizuho_links`) および `MizuhoParser._execute_playwright_bypass_links()` は 0 件のまま握りつぶさず `ServerBusyException` を送出し、パイプライン側で正常な WAF 一時ブロック（graceful skip）として終了させる。
