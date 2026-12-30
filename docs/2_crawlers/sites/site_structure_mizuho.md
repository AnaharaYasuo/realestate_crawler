# サイト構造: みずほ不動産販売 (Mizuho)

## 概要
- **サイト名:** みずほ不動産販売 (mizuho-re.co.jp)
- **ベースURL:** `https://www.mizuho-re.co.jp`
- **タイプ:** 居住用（中古マンション, 一戸建て, 土地）および投資用（一棟アパート・マンション、ビル等）

## URLパターン

### 1. スタート・検索結果 (一覧ページ)
- **中古マンション:** `https://www.mizuho-re.co.jp/buyers/search/area/type_Mansion/pref_13/`
- **一戸建て:** `https://www.mizuho-re.co.jp/buyers/search/area/type_Kodate/pref_13/`（※正しい種別スラッグは `type_Kodate` であり、旧仕様の `type_House` は不可）
- **土地:** `https://www.mizuho-re.co.jp/buyers/search/area/type_Tochi/pref_13/`（※種別スラッグは `type_Tochi`）
- **投資用:** `https://www.mizuho-re.co.jp/investors/search/area/all_apartment-building-dormitory-factory-mansion-office-others/part_mansion-office-others/area_11-12-13-14-15-16-17-18-19-1a-1b-21-22-23-24-25-26-27-28-29-2a-2b-2c-31/list/`
- **構造と巡回仕様:**
  - みずほ不動産販売の居住用検索では、都道府県直下の `/pref_13/list/` は存在せず、アクセスすると Akamai WAF により HTTP 403 または 404 が返却される。
  - 正規のナビゲーションは都道府県エリア選択画面（`/pref_13/`）であり、この画面からAjaxにより各市区町村リンク（例: `/buyers/search/area/type_Mansion/pref_13/city_13101/list/`）と物件件数（`千代田区(59件)` 等）が展開される。
  - クローラーおよび `mizuho_bypass.py` は、エリア選択画面から物件が存在する市区町村一覧を展開し、各市区町村の一覧ページ（1ページ20件、`?page=N` ページネーション）から物件詳細URL（`/buyers/property/\d+/`）を抽出する。
  - 投資用検索は、全一棟（`all_*`）および全区分所有（`part_*`）かつ東京都全域（23区 `area_11-...-2c` および都下 `31`）の一括一覧URLにより、直接ページネーション巡回を行う。
  - 一覧ページは Akamai Bot Manager の WAF および JavaScript レンダリングを要求するため、Playwright Stealth バイパス（`mizuho_bypass.py`）により動的実行する。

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

## 2026-12-23 根本原因是正 仕様更新 (#2392)
- **原因解明と誤前提の破棄**: サイトマップ（`sitemap_detail_*.xml`）および都道府県直下の一覧URL（`.../pref_13/list/`）はみずほ側で恒常的に WAF 遮断（HTTP 403）または存在しないため、従来の「サイトマップ最優先＋403時にServerBusyExceptionで空転させる」対症療法は0件取得・ジョブ失敗の温床となっていた。
- **市区町村展開 ＆ URL自動正規化**:
  1. 戸建の種別スラッグを `type_Kodate` に修正（旧 `type_House` は全滅）。
  2. 居住用スタートURLをエリア選択画面（`/buyers/search/area/type_{type}/pref_13/`）に改定。
  3. `mizuho_bypass.py` に二段階リンク展開ロジック（エリア選択画面 ➔ 市区町村リンク展開 ➔ 物件詳細URL抽出）を実装。件数が0件の市区町村を事前除外した上で優先順に詳細URLを収集する。
  4. 投資用スタートURLを有効な東京都全域一括URL（`all_*` + `part_*` + `area_11-...-31/list/`）に刷新。
  5. 旧形式URL（`type_House`, `type_Land`, `pref_13/list/`, 旧投資用URL）が渡された場合でも `normalize_mizuho_url` により自動正規化して安全に巡回を継続する。

## HTTP 503 WAF バイパス仕様 (#1955, #1956, #2295-#2298, #2534)
- `www.mizuho-re.co.jp` は Akamai EdgeSuite WAF によりボット判定時に HTTP `503` (`Access Denied`) を返す場合がある。
- `MizuhoParser._handle_http_status` は `403 / 404 / 410` に加えて `503` も `_playwright_bypass_or_raise(url, status)`（`curl_cffi` ➔ Playwright ➔ 一覧ページは sitemap フォールバック）へルーティングする。
- `mizuho_bypass.py` の Playwright 遷移タイムアウトをトップページ `35000ms` / ターゲットページ `45000ms` に引き上げ、Cookie 確立用のトップページ `goto` がタイムアウトした場合は warning ログを記録してターゲット URL への直接遷移へフォールバックする（Issue #2296）。
