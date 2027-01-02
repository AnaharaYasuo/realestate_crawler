# サイト構造: 東急リバブル (投資用)

## 概要
- **サイト名:** 東急リバブル 投資用
- **ベースURL:** `https://www.livable.co.jp`
- **トップページ:** `https://www.livable.co.jp/toushi/`

## URLパターン

### 1. 検索結果 (一覧ページ)
種別ごとにベースURLが異なるパス構造。

- **マンション (区分):** `/fudosan-toushi/tatemono-bukken-all/conditions-use=mansion-kubun/`
- **マンション (一棟):** `/fudosan-toushi/tatemono-bukken-all/conditions-use=mansion-itto/`
- **アパート:** `/fudosan-toushi/tatemono-bukken-all/conditions-use=apart/`
- **ビル (一棟):** `/fudosan-toushi/tatemono-bukken-all/conditions-use=building-itto/`
- **店舗・事務所:** `/fudosan-toushi/tatemono-bukken-all/conditions-use=store-office/`
- **工場・倉庫:** `/fudosan-toushi/tatemono-bukken-all/conditions-use=factory-warehouse/`
- **土地:** `/fudosan-toushi/tochi-bukken-all/`

### 2. 詳細ページ
- **URLパターン:** `https://www.livable.co.jp/fudosan-toushi/C[PROPERTY_ID]/`（または `https://www.livable.co.jp/biz/pro/listing/[PROPERTY_ID]/`）
- **一覧ページ物件リンク抽出規約:**
  - `__NEXT_DATA__` からの物件リスト抽出を優先し、0件または取得不能時は CSS セレクタ（`h3[class*='PropertyPanel_propertyName'] a, a[href*='/fudosan-toushi/C']`）へフォールバックして重複排除した詳細URLを抽出する（Next.js CSS Modules クラス名ハッシュ変更耐性）。

## セレクタ (詳細ページ)
`TokyuInvestment` モデルに対応する全フィールドの抽出定義。

### 共通ヘッダー・基本情報
| 項目名 | モデルフィールド | セレクタ (推定) |
| :--- | :--- | :--- |
| **物件名** | `propertyName` | `h1.property-name` |
| **価格** | `price`, `priceStr` | `.price-value` |
| **交通** | `traffic` | `.traffic-text` |
| **所在地** | `address` | `.address-text` |

### 投資指標 (Investment Metrics)
| 項目名 (th) | モデルフィールド | 備考 |
| :--- | :--- | :--- |
| **表面利回り** | `grossYield` | %（スペック表・`item-data` に未記載の場合は備考フリーテキストの `表面利回り：X.XX％` 等から抽出し、さらに未記載かつ `annualRent`・`price` が取得できた場合は `annualRent / price * 100` で算出する） |
| **満室時想定年収** | `annualRent` | 円/年（スペック表・`item-data` に未記載の場合は備考フリーテキストの `年間収入：X,XXX,XXX円` / `満室想定賃料：X,XXX,XXX円` 等からフォールバック抽出する） |
| **現況** | `currentStatus` | 賃貸中, 空室, 自己使用中など |

### 抽出ルール
- **厳格な抽出**: 必須項目（物件名、価格、所在地、間取り、面積）が取得できない場合は、空欄をセットする代わりに例外を発生させ、エラーページとして保存する。
- **フォールバックの排除**: 以前使用されていた "-" などの安易なデフォルト値セットを廃止し、データの正確性を優先する。
- **自己使用中・空室等 `/jigyo/` 物件の利回り/賃料免除 (#2850)**: `現況` / `genkyo` が `自己使用` / `居住中` / `空家` / `空室` / `更地` の投資用物件は元データ上 `grossYield`・`annualRent` が未記載であるため、`ParserBase.validate_extracted_fields()` において `[PARSER_EXTRACTION_ERROR]` の必須検証対象から除外する。

### 物件概要テーブル
`table.detail-spec` 等のテーブル構造から抽出。

#### 建物・専有部
| 項目名 (th) | モデルフィールド | 備考 |
| :--- | :--- | :--- |
| **専有面積** | `buildingArea` | 区分の場合 |
| **建物面積** | `buildingArea` | 一棟の場合 |
| **バルコニー面積** | `balconyArea` | 区分の場合 |
| **間取り** | `floorPlan` | |
| **築年月** | `yearBuilt` | |
| **構造** | `structure` | |
| **所在階** | `floor` | 区分の場合 |
| **階建** | `totalFloors` | 一棟の場合 |
| **総戸数** | `totalUnits` | |
| **管理費** | `managementFee` | |
| **修繕積立金** | `repairReserve` | |

#### 土地・法令
| 項目名 (th) | モデルフィールド | 備考 |
| :--- | :--- | :--- |
| **土地権利** | `landRights` | 所有権, 借地権など |
| **土地面積** | `landArea` | |
| **用途地域** | `zoning` | |
| **建ぺい率** | `kenpei` | % |
| **容積率** | `youseki` | % |
| **接道状況** | `startRoad` | |

> [!NOTE]
> 東急リバブルの投資サイトは、一般サイトと異なるドメイン (`livable.co.jp/biz/`) に遷移する場合があるため、クローラの実装時にはリダイレクトやドメイン変更に注意が必要。
