# LIFULL HOME'S サイト構造仕様書 (`site_structure_homes.md`)

## 1. サイト概要
- **サイト名**: LIFULL HOME'S / LIFULL HOME'S 不動産投資
- **会社識別コード**: `homes`
- **対象URL**:
  - マンション: `https://www.homes.co.jp/mansion/`
  - 一戸建て: `https://www.homes.co.jp/kodate/`
  - 土地: `https://www.homes.co.jp/tochi/`
  - 不動産投資: `https://toushi.homes.co.jp/`

---

## 2. 不動産投資 (`toushi.homes.co.jp`) のパーサー仕様

### 2.1 区分マンション判定とオーバーライド (`_apply_homes_unit_mansion_override`)
投資用物件一覧・詳細（`HomesInvestmentApartmentParser`）において、以下の条件のいずれかを満たす場合は「区分マンション（`Mansion`）」として扱い、専有面積をセットした上で土地面積（`tochiMenseki`）をクリアする：
1. タイトルまたは物件名に「区分」を含む。
2. テーブルに「所在階」が存在し、「階建」を含まない単一階数表記（例: 「3階」）である。
3. テーブルヘッダー「専有面積」「壁芯面積」に **数値としてパース可能な有効面積文字列**（例: 「52.01㎡」）が存在する。

> [!IMPORTANT]
> **専有面積が「不明」と記載されている一棟貸家・アパート物件の防衛**:
> ヘッダーに「専有面積(最小 - 最大)」が存在して値が「不明」となっている場合、これは区分マンションではなく土地・建物面積を持つ一棟投資物件（アパート・貸家等）である。
> 単にヘッダータグが存在するだけで無条件に区分判定してはならず、`converter.parse_menseki` により正の有効数値が抽出できた場合のみ区分判定を発動させ、土地面積（`tochiMenseki`）が意図せず消去されるバグを防止する（Issue #1544）。

### 2.2 項目マッピング表
| 項目名 | DBフィールド名 | 抽出方法・備考 |
|---|---|---|
| **物件名** | `propertyName` | `h1` または `div.mod-bukkenName` |
| **販売価格** | `price` | `converter.parse_price` |
| **土地面積** | `tochiMenseki` | `土地面積`, `敷地面積` から抽出 |
| **建物面積** | `tatemonoMenseki` | `建物面積`, `延床面積` から抽出 |
| **想定利回り** | `grossYield` | `converter.parse_ratio` |
| **想定年収** | `annualRent` | `満室想定年収`, `想定年収` から抽出 |


## ページネーション仕様 (parseNextPage)
- 一覧ページの次ページリンク抽出（`_homes_find_next_anchor_url`）において、`href` が `javascript:` で始まるリンクや `#` のみのプレースホルダリンクは無効なリンクとして除外し、有効な次ページURLが存在しない場合は空文字を返して `_homes_increment_canonical_page` へフォールバックする。

## 更新履歴 (Auto-Heal Batch #2043)
- `HomesInvestmentApartmentParser._parsePropertyDetailPage`: タイトルまたは物件名に「投資用土地」「事業用土地」「売地」が含まれ、かつ建物面積が未抽出の土地単体物件を `SkipPropertyException` で除外。

## Auto-Heal 仕様追記 (#2043)
- **投資用ポータル超低価格物件の単価バリデーション整合**: `toushi.homes.co.jp` 上の実在する1万円物件（広大な投資用土地・戸建賃貸等）について、`DataValidator._resolve_min_unit_price` で `low_price_ok` かつ投資系種別（`investmentapartment` 等）かつ `price <= 10万円 & area >= 1000㎡` の場合は下限単価を `1.0円/㎡`、さらに `price <= 10万円 & area >= 10000㎡` の超広大物件（例: 1万円・17,084㎡ = 0.58円/㎡）では下限単価を `0.1円/㎡` とし、正常データの誤検知を防止する。

## Auto-Heal 仕様追記 (2026-12-10 #2039)
- **PropertyTypeDetector における投資用土地・事業用土地の Yield Guard 優先制御**: `toushi.homes.co.jp` 等で `specs` に「利回り」項目が存在しても、タイトルに「投資用土地」「事業用土地」が含まれ、かつ建物・専有面積が未記載の土地単体物件は `PropertyTypeDetector._detect_rule_based` で `"tochi"` と判定し、`HomesInvestmentApartmentParser` への混入・単価異常検知を根本防止する。
- **HomesInvestmentApartmentParser における土地単体物件（物件名末尾「土地」・現況「更地」）の除外ガード**: `HomesInvestmentApartmentParser._parsePropertyDetailPage` で `tatemonoMenseki` が未抽出かつ、タイトル/物件名に土地キーワード（「投資用土地」「事業用土地」「売地」）が含まれる場合に加え、物件名が「土地」で終わる場合または現況（`currentStatus` / `genkyo`）が「更地」の場合も `SkipPropertyException` で除外し、`_ensure_homes_invest_area` による土地面積の建物面積への誤転写・平米単価異常（10円/㎡未満等）を防止する。


## Update (#2644)
- `homes:invest_apartment` start URLs are scoped to the 5 target prefectures (Tokyo `addr11=13`, Kanagawa `addr11=14`, Saitama `addr11=11`, Chiba `addr11=12`, Aichi `addr11=23`) while preserving explicit POST pagination URLs.
- `HomesParser._homes_find_next_anchor_url` excludes `/bukkendetail/` links and restricts text fallback to pagination/search links so property titles containing `次` cannot hijack pagination.
- `HomesParser._validate_homes_price_sanity` skips placeholder / 1-yen / ultra-low unit-price listings (`price < 10,000 JPY` or `price / area_m2 < 10 JPY/m2`, e.g., `0.0001万円` or `1万円 / 1639.46㎡`) with `SkipPropertyException` in `HomesParser`, `HomesKodateParser`, and `HomesTochiParser` (Issue #2669, #2670).

## Update (#2716)
- **`homes_invest_apartment_start` の入力サニタイズおよび戻り値統一**:
  - `request.get_json()` から取得したページネーション URL（`payload["url"]`）は `https://toushi.homes.co.jp/bukkensearch/` で始まる安全な URL のみ許可し、不正な形式や外部ドメインはスキップ・拒否する。
  - レスポンスの戻り値を一貫して `("finish", 200)` に統一し、リクエスト由来のデータがレスポンスに流出する XSS 脆弱性（Snyk Code SAST `python/XSS`）を根本解消する。

