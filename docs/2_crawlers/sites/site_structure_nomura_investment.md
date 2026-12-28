# サイト構造: 野村不動産 (ノムコム・プロ)

## 概要
- **ベースURL**: `https://www.nomu.com/pro/`
### 抽出ルール
- **厳格な抽出**: 必須項目（物件名、価格、所在地、間取り、面積）が取得できない場合は、空欄をセットする代わりに例外を発生させ、エラーページとして保存する。
- **フォールバックの排除**: 以前使用されていた "-" などの安易なデフォルト値セットを廃止し、データの正確性を優先する。
- **種別**: 投資用 (居住用の `nomu.com` とは別ドメイン)
- **一覧ページ**: `https://www.nomu.com/pro/search/...`
- **詳細ページ**: `https://www.nomu.com/pro/bukken_local_id/...` または `bukken_id`

## 構造分析

### 一覧ページ (List Page)
- **物件項目セレクタ**: `.c_bldg_box.c_bldg_box__horizontal_l`
- **種別の判別**: 
  - `.tag.tag__category` のテキスト内容で判別 (例: "一棟マンション", "一棟アパート", "区分マンション")。
  - 検索条件 (`bldg_kind_ids[]`) で最初から絞り込むことも可能。
- **ページネーション (Next Page)**:
  - セレクター `a.next` またはフォールバックとして `a` 内のテキスト `次へ`、または href に `pager_page=` を含むリンクを検知して次ページURLを抽出。
  - 相対パス (`/pro/search/?...`) の場合は `https://www.nomu.com` をプレフィックス補完して完全URLとして返却。

### 詳細ページ (Detail Page)
詳細ページの構造は、物件種別（一棟マンション、一棟アパート）にかかわらず一貫しています。
物件詳細情報を表示するために標準的なテーブルレイアウトが使用されています。

#### セレクタ (Selectors)
| 項目 | 取得戦略 (Selector Strategy) | 備考 |
|---|---|---|
| **価格 (Price)** | `.c_bldg_price` または `th:contains("価格") + td` | |
| **利回り (Yield)** | `.c_bldg_yield` または `th:contains("利回り") + td` | "想定利回り", "表面利回り", "利回り", "現行利回り" を順に走査し、`―` 等の非数値プレースホルダをスキップして有効な数値を採用 (#2341) |
| **年間収入 (Annual Rent)** | `th:contains("年間収入") + td` | "想定年間収入", "想定年商", "満室時想定年収", "満室時年収", "想定年収", "現行年間収入", "現行年収" を順に走査し、`―` 等の非数値プレースホルダをスキップして有効な金額を採用 (#2341)。ページに年間収入の直接記載がなく `price > 0` かつ `grossYield > 0` の場合は `int(price * grossYield / 100)` から `annualRent` および `monthlyRent = annualRent // 12` を導出する (#2345) |
| **所在地 (Address)** | `th:contains("所在地") + td` | |
| **交通 (Traffic)** | `th:contains("交通") + td` | 生テキスト。複数行の場合あり。 |
| **土地面積 (Land Area)** | `th:contains("土地面積") + td` | |
| **建物面積 (Building Area)** | `th:contains("建物面積") + td` | |
| **構造 (Structure)** | `th:contains("構造") + td` | |
| **築年月 (Build Date)** | `th:contains("築年月") + td` | |

## 居住用モデルとの互換性
- **ドメイン**: 完全に異なります (`nomu.com/pro` vs `nomu.com`)。
- **スキーマ**: 価格や所在地などのフィールドは共通ですが、HTML構造は居住用サイトと異なります。データモデル (Pythonクラス) は基底クラス (`NomuraBase`) を継承して整合性を保つことができますが、パーサー (`Parser`) の実装はDOM構造の違いに対応する必要があります。


## 利回り・賃料未記載物件の永続スキップ仕様 (#2538)
- `NomuraInvestmentParser._require_invest_yield_and_rent` は、サイト側で想定利回り・現行利回り（`―`）および年間/月額賃料がいずれも未掲載（`0` または `None`）の投資物件について `SkipPropertyException(..., permanent=True)` を送出し、`PARSER_EXTRACTION_ERROR` を防止する。

## レガシー非詳細ページ（特集・一覧URL）の永続スキップ仕様 (#2559)
- `NomuraInvestmentParser._guard_non_detail_pro_page` は、一覧URLフィルタ導入以前にDBへ誤混入した `/pro/special/` 等の特集・物件一覧ページ（`/pro/` 配下で詳細トークン `/pro/bukken_local_id/`, `/pro/detail/`, `/id/` のいずれも含まないURL、またはタイトルに `物件一覧` を含み所在地が空のページ）を検知した際、`SkipPropertyException(..., permanent=True)` を送出する。
- これにより、TTL再クロール時に `StrictExtractionFailed`（`transient_skipped`）としてDBに残り続ける事象を防止し、確実に掲載終了（delist）処理を行う。
