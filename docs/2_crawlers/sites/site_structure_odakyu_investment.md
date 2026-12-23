# サイト構造: 小田急不動産 (投資用)

## 概要
- **サイト名:** 小田急不動産 投資用 (LIFESCAPE1)
- **ベースURL:** `https://ls1.odakyu-chukai.com`
- **一覧ページ:** `https://ls1.odakyu-chukai.com/properties`

## 種別別 URL・並列化パラメータ (biz_kinds)
小田急投資物件サイトの検索フォームで定義されている `biz_kinds` パラメータに基づき、種別ごとの完全並列巡回を実施。

| 種別名 | パラメータ値 (`biz_kinds`) | スタートURL |
| :--- | :--- | :--- |
| **マンション（区分）** | `104` | `https://ls1.odakyu-chukai.com/properties?rest_record_filter[matching_attributes][0][key]=biz_kinds&rest_record_filter[matching_attributes][0][pattern]=in&rest_record_filter[matching_attributes][0][value][]=104` |
| **マンション（一棟）** | `103` | `https://ls1.odakyu-chukai.com/properties?rest_record_filter[matching_attributes][0][key]=biz_kinds&rest_record_filter[matching_attributes][0][pattern]=in&rest_record_filter[matching_attributes][0][value][]=103` |
| **アパート（一棟）** | `105` | `https://ls1.odakyu-chukai.com/properties?rest_record_filter[matching_attributes][0][key]=biz_kinds&rest_record_filter[matching_attributes][0][pattern]=in&rest_record_filter[matching_attributes][0][value][]=105` |
| **その他（ビル・土地・店舗等）** | `101,102,106,107,108` | `https://ls1.odakyu-chukai.com/properties?rest_record_filter[matching_attributes][0][key]=biz_kinds&rest_record_filter[matching_attributes][0][pattern]=in&rest_record_filter[matching_attributes][0][value][]=101,102,106,107,108` |

## URLパターン

### 1. 一覧ページ
- **一覧URL:** `https://ls1.odakyu-chukai.com/properties`
- **次ページURL:** `https://ls1.odakyu-chukai.com/properties?page=[PAGE_NUM]`

### 2. 詳細ページ
- **URLパターン:** `https://ls1.odakyu-chukai.com/properties/[PROPERTY_ID]` (例: `https://ls1.odakyu-chukai.com/properties/177378`)

## セレクタ・抽出仕様 (詳細ページ `物件概要` DL)
`OdakyuInvestment` モデルに対応する全フィールドの抽出定義。

### 基本情報
| 項目名 | モデルフィールド | セレクタ / ソース (dt / dd) | 備考 |
| :--- | :--- | :--- | :--- |
| **物件名** | `propertyName` | `h1` | ページメイン見出し |
| **価格** | `price`, `priceStr` | `dt:contains('価格') + dd` | 万単位から数値変換 (例: 15,000万円 -> 150000000) |
| **所在地** | `address`, `address1..3` | `dt:contains('所在地') + dd` | 都道府県・市区町村分割 |
| **交通** | `traffic`, `railway1..5`, `station1..5`, `railwayWalkMinute1..5`, `busWalkMinute1..5`, `busStation1..5`, `busUse1..5` | `dt:contains('交通') + dd` | `<br>` 区切りの複数路線を個別展開。バス利用物件（例: `小田急線「海老名」駅バス9分 国分寺台第８ 停歩7分`）では `busUse{i}=1`, `busWalkMinute{i}=9`, `busStation{i}='国分寺台第８'`, `railwayWalkMinute{i}=7`（停歩分数）を分離格納し、バス分数を駅徒歩分数と誤認しないこと (Issue #1336) |

### 投資指標 (Investment Metrics)
| 項目名 | モデルフィールド | セレクタ / ソース | 備考 |
| :--- | :--- | :--- | :--- |
| **表面利回り** | `grossYield` | `dt:contains('想定利回り') + dd` | `%` 表記を数値化 (例: 5.16% -> Decimal('5.16')) |
| **年間想定賃料** | `annualRent` | 表面利回り × 価格より逆算 | `int(price * grossYield / 100)` |
| **月額想定賃料** | `monthlyRent` | `annualRent // 12` | |
| **現況** | `currentStatus` | `dt:contains('現況') + dd` | 賃貸中・空室等 |
| **オーナーチェンジ** | `ownerChange` (または備考/現況) | `dt:contains('オーナーチェンジ') + dd` | あり / なし |

### 建物・土地スペック (`dt:contains(...) + dd`)
| 項目名 (dt) | モデルフィールド | 処理ルール |
| :--- | :--- | :--- |
| **建物(専有)面積** | `tatemonoMensekiStr`, `tatemonoMenseki` | ㎡数値を抽出 |
| **土地面積** | `tochiMensekiStr`, `tochiMenseki` | ㎡数値を抽出 |
| **間取り** | `madori` | 1R, 1K等 |
| **総戸数** | `totalUnits` (または備考) | 戸数数値 |
| **建物構造** | `tatemonoKozo` | 木造, RC, 鉄骨造等 |
| **築年月** | `chikunengetsuStr`, `chikunengetsu` | 日付パース |
| **用途地域** | `youtoChiiki` | 第一種低層住居専用等 |
| **建ぺい率 / 容積率** | `kenpeiRitsu`, `yousekiRitsu` | %パース |
| **物件番号** | `propertyId` | 英数字コード (例: VD0121) |

---

- **サイト名:** 小田急不動産 投資用
- **ベースURL:** `https://www.odakyu-chukai.com`
- **トップページ:** `https://www.odakyu-chukai.com/invest/`
- **一覧ページ:** `https://www.odakyu-chukai.com/invest/list/`
### 1. 一覧ページ・カード
- **一覧URL:** `https://www.odakyu-chukai.com/invest/list/`
- **カードフォーカスURL:** `https://www.odakyu-chukai.com/invest/list/?focus=[ID]` (例: `B03131-000206`, `VI0023`)
### 2. 詳細ページ (フォールバック)
- **URLパターン:** `https://www.odakyu-chukai.com/(mansion|house|kodate|land|tochi|invest)/detail/[PROPERTY_ID]/`
## セレクタ・抽出仕様 (一覧カード `li.estate-block`)
| **物件名** | `propertyName` | `.estate-block-name a` | |
| **価格** | `price`, `priceStr` | `.estate-price-item` | 万単位から数値変換 |
| **所在地** | `address`, `address1..3` | `.estate-info-list dl.address dt:contains('所在地') + dd` | |
| **交通** | `traffic1` | `.estate-info-list dl.address dt:contains('交通') + dd` | |
| **表面利回り** | `grossYield` | `.estate-info-catch` 正規表現 | `%` 表記をパーセント数値化 |
### 建物・土地・専有部スペック (`.estate-info-list dl dt/dd`)
| **専有面積** | `tatemonoMensekiStr`, `tatemonoMenseki` | 区分所有等の専有面積を `tatemonoMenseki` に格納 |
| **建物面積** | `tatemonoMensekiStr`, `tatemonoMenseki` | 一棟/戸建ての建物面積を格納 |
| **土地面積** | `tochiMensekiStr`, `tochiMenseki` | 土地面積を格納 |
| **間取り** | `madori` (Model/Item属性) | |
| **階数** | `kaisuStr` | |

## 更新履歴 (Auto-Heal Batch #2044)
- `OdakyuParser._parsePropertyDetailPage`: 交通欄に徒歩・バス所要時間が未記載の場合、ページ内周辺情報の駅距離表記（`駅 約XXXXm`）から徒歩分数（`ceil(m / 80)`）をフォールバック抽出する仕様を追加。

## 更新履歴 (Issue #2305)
- `UrlRouter` (`src/crawler/package/utils/url_router.py`): `https://ls1.odakyu-chukai.com/properties/[PROPERTY_ID]` パターンを `OdakyuInvestmentParser` / `OdakyuInvestment` へルーティング対象として登録し、TTL 再クロール時の `unresolved_url` を解消する。


## 2026-12-20 Auto-Heal 仕様更新 (#2325)
- `OdakyuParser._parsePropertyName` は LS1 ページの空ロゴ `<h1>` をスキップし、非空テキストを持つ最初の `<h1>` を物件名として抽出する。
- `OdakyuMansionParser._parsePropertyDetailPage` は、LS1 投資物件ページ（`ls1.odakyu-chukai.com` / `投資物件詳細`）またはタイトルに非マンション商業種別（`売店舗` / `売り店舗` / `売事務所` / `売り事務所` / `一棟` / `売ビル`）を含む物件を `IncompatiblePropertyTypeException`（`SkipPropertyException(permanent=True)` サブクラス）で恒久スキップし、サーキットブレイカー誤作動を防止しつつ再クロール時に既存誤登録レコードを自動論理削除（delist）する（Issue #2325, #2039）。

## 2026-12-24 Auto-Heal 仕様更新 (#2039)
- `OdakyuMansionParser._parsePropertyDetailPage` および `OdakyuInvestmentParser`（利回り・年間賃料未記載の非収益物件）の恒久スキップ例外を `IncompatiblePropertyTypeException` へ統一し、連続スキップ時の `CIRCUIT_BREAKER_OPEN` 誤発火を防止する。
