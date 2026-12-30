# サイト構造定義書: アットホーム (athome)

## 1. 概要
- ポータル名: アットホーム (athome.co.jp)
- 対象物件種別: マンション (mansion), 一戸建て (kodate), 土地 (tochi), 投資用 (invest_apartment, invest_kodate, invest_other)
- パーサークラス: `AthomeParser`, `AthomeMansionParser`, `AthomeKodateParser`, `AthomeInvestmentApartmentParser`, `AthomeTochiParser`

## 2. スペック抽出仕様 (パーサー定義)

### 2.1 土地 (AthomeTochiParser)
- **建ぺい率 / 容積率**:
  - `specs` のキーとして「建ぺい率」「容積率」「建蔽率」を参照する。
  - アットホームの区画・土地詳細ページにおいて、`建蔽率/容積率`（または `建ぺい率/容積率` 等）として単一セル（例: ` -/- 60％・200％`）に結合されて表示される場合がある。
  - 単一キーが未抽出またはハイフンのみの場合、複合キー（`建蔽率/容積率` 等）から正規表現 `r'(\d+(?:\.\d+)?)\s*[%％]'` により建ぺい率・容積率を抽出し、`kenpeiStr`, `kenpei`, `yousekiStr`, `youseki` を補完する (Issue #1402)。

### 2.2 マンション (AthomeMansionParser)
- **所在階 / 階建**:
  - `specs` のキー（`階建/階`, `所在階/階建`, `所在階`, `階建` 等）から抽出。
  - スペックテーブルに所在階が存在しない場合、物件名またはタイトルから階数を正規表現マッチングする。
  - タイトル・スペックテーブルいずれにも所在階表記が存在せず、「タウンハウス」「テラスハウス」等の低層連棟住宅（`物件種目` がタウンハウス）である場合は、居住用戸建類似物件として `SkipPropertyException` でスキップし、パースエラー・必須項目欠損アラートの誤検知を防止する (Issue #1402)。

### 2.3 投資用アパート (AthomeInvestmentApartmentParser) (Issue #2500)
- **利回り・年間賃料の表記揺れ抽出 (`_athome_parse_yield_str`, `_athome_parse_rent_str`)**:
  - スペックテーブルのキー（`利回り`, `表面利回り`, `想定利回り`, `予定利回り`, `現行利回り`, `満室想定利回り`, `実質利回り` 等）から利回り文字列を抽出する。
  - スペックテーブルに専用項目がない場合、備考欄（`備考`）から正規表現により抽出する。`【利回り】 7.68％` や `［想定利回り］: 8.5%` 等の括弧（`【】`, `［］`, `[]`）付き表記に対応する。
  - 年間賃料についてもスペックテーブルのキー（`想定賃料`, `想定年間収入`, `年間想定収入`, `年間予定賃料収入`, `年間予定収入`, `満室想定年収`, `満室時想定年収`, `年間想定家賃収入`, `年間収入` 等）から抽出する。
  - 備考欄（`備考`）から正規表現により、`【年間予定賃料収入】 422.4万円` や `満室想定年収4,224,000円` 等の万円単位・円単位表記に対応する。
- **利回り・賃料非開示物件の安全スキップ (`_parsePropertyDetailPage`)**:
  - ページ内（スペックテーブル・備考欄）に `grossYield`, `annualRent`, `monthlyRent` のいずれも記載されていない物件（利回り・賃料未定または非開示の一棟物件）は、投資収益情報欠損として `SkipPropertyException(..., permanent=True)` を送出して安全に除外する。

## PropertyTypeSwitch 後の `/buy_other/` ガード仕様 (#1808)
- `AthomeMansionParser._parsePropertyDetailPage`: 区分マンションには土地面積が不要なため、`_check_buy_other_land_area` 呼び出しを行わない。
- `AthomeKodateParser._parsePropertyDetailPage`: `PropertyTypeSwitch` により `invest_kodate` 等へスイッチされた場合（`_switched_from_property_type` が設定されている場合）は、`PATH_BUY_OTHER` / `PATH_TOUSHI` による一律スキップを適用しない。
- `AthomeParser._extract_walk_minutes` / `_apply_bus_minutes_to_item`: 分譲地・複数区画物件等で表記されるレンジ形式の所要時間（例: `徒歩19～20分`, `徒歩1500～1600m`, `バス10～12分`）の下限値を確実に抽出し、`railwayWalkMinute*` / `busWalkMinute*` の欠損を防ぐ。
- `AthomeKodateParser._parsePropertyDetailPage`: 種別スイッチ（`_switched_from_property_type`）経由で `/buy_other/`（売その他）が戸建パーサーへ流入した場合、`tatemonoMenseki` または `tochiMenseki` が欠損・5.0㎡以下（`0.0㎡` 等）の物件は `SkipPropertyException` で除外する。
- **価格異常・面積過大・単価異常ガード (Issue #1463)**: `AthomeKodateParser._parsePropertyDetailPage` において、価格が100万円未満（`0 < price < 1_000_000`、例: 1万円・78万円・99万円の異常低価格）、建物面積・土地面積が10,000㎡超（例: `25,527.1㎡` の非住宅用・過大面積）、または平米単価が1,000円/㎡未満（`price / max(tochiMenseki, tatemonoMenseki) < 1000.0`、例: 地方広大地戸建ての単価77円/㎡）の物件は `SkipPropertyException(..., permanent=True)` で除外する。
- **交通アクセス所要時間の網羅抽出 (Issue #1800)**: `AthomeParser._parseTraffic` は複数の「交通」セルを結合して所要時間情報の取りこぼしを防ぎ、`_extract_walk_minutes` / `_apply_bus_minutes_to_item` は「徒歩約○分」「バス約○分」「バス(○分)」表記に対応する。また `PropertyDataValidator._has_traffic_minutes` は `transport1` および第2路線以降の所要時間も検証対象とする。
- **埋め込みJSON `accessInfo.tohoJikan` による徒歩所要時間補完 (2026-12-10 #1800)**: `AthomeParser._parseTransport1` でテーブルの「交通」セルから取得した文字列に所要時間（`分` 等）が含まれない場合、HTML内の埋め込みJSON `accessInfo[].tohoJikan`（例: `"9分"`）から徒歩所要時間を抽出し、`{transport} 徒歩{tohoJikan}` として補完する。
- **マンション専有面積 10.0㎡以下スキップガード (2026-12-12 #1800)**: `AthomeMansionParser._parsePropertyDetailPage` において、`PropertyDataValidator` のマンション面積異常基準（10㎡以下）と整合させ、`senyuMenseki <= 10.0`（例: 9.5㎡等のトランクルーム・極小非居住区画）を `SkipPropertyException` でスキップし、面積異常データのDB混入を防止する。

## 3. Playwright 動的メモリ連動並列制御仕様 (Issue #2389)
- **デフォルト並列数の引き下げ**: `AthomeParser._athome_get_pw_concurrency()` は `ATHOME_PLAYWRIGHT_CONCURRENCY` 未設定時のデフォルトを `1` とし、`LOCAL_DETAIL_CONCURRENCY` が高く設定されていても 8GB RAM 環境での OOM を防止する。
- **動的スロットリングと自動緩和 (`_DynamicMemoryConcurrencyGate`)**:
  - 各 Playwright リクエストの実行直前にシステム空きメモリ（`psutil.virtual_memory().available`）を評価し、以下の通り並列上限を動的に調整する：
    - **Critical (`< ATHOME_MEM_CRITICAL_MB`、既定 768MB)**: 並列上限を `0`（一時停止）とし、空きメモリ回復まで待機する（デッドロック防止のため `ATHOME_MEM_PAUSE_MAX_WAIT_SEC` 既定 60 秒超過かつ実行中 0 件時は 1 枠のみ許可）。
    - **Severe (`< ATHOME_MEM_SEVERE_MB`、既定 1536MB)**: 並列上限を `1` へ引き下げる。
    - **Normal (`>= ATHOME_MEM_SEVERE_MB`)**: 一気に上限へ戻さず、クールダウン間隔（`ATHOME_MEM_RELAX_COOLDOWN_SEC`、既定 60 秒）ごとに **`+1` ずつ段階的に緩和**（AIMD 方式）し、タブ一斉起動によるメモリスパイクを防止する。
  - **起動直後の OOM 防止**: `_athome_fetch_with_playwright()` は Chromium ブラウザ起動（`_athome_get_shared_browser()`）より **前** にゲートを取得するため、アットホーム開始直後にすでにメモリ逼迫状態（`< 768MB`）であっても、Chromium を起動せずに待機してから安全に起動する。
  - **監視間隔**: 各 Playwright リクエスト開始時（`__aenter__`）に毎回リアルタイムで空きメモリを実測し（逼迫時は即座に引き下げ）、待機中は **2 秒間隔**（`_ATHOME_MEM_POLL_INTERVAL_SEC`）で再チェックする。


## Update (#2646)
- Extracted `SharedPlaywrightBrowserPool` into `package/utils/playwright_utils.py` to pin warm Chromium browser reuse to a single process-wide background event loop with `atexit` cleanup.
- `AthomeParser` delegates Playwright browser lifecycle management to `SharedPlaywrightBrowserPool`, eliminating per-event-loop `node.exe` and Chromium process leaks under local fire-and-forget execution.


## Update (#2650)
- Added optional `proxy` configuration to `SharedPlaywrightBrowserPool` and `ATHOME_PROXY` pass-through in `AthomeParser`.
- Added automatic GL-MT3000 PPPoE IP rotation (`GL_ROUTER_ATHOME_INTERFACE`, default `wan_pp2`) with cooldown deduplication and retry when athome returns a challenge/busy page.
