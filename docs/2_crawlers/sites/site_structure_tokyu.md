# サイト構造: 東急リバブル (Livable) - 居住用

## 概要
- **サイト名:** 東急リバブル (livable.co.jp)
- **ベースURL:** `https://www.livable.co.jp`
- **タイプ:** 居住用（中古マンション, 戸建, 土地）

## URLパターン

### 1. スタート・検索結果 (一覧ページ)
- **中古マンション:** `https://www.livable.co.jp/mansion/` (または `https://www.livable.co.jp/kounyu/chuko-mansion/`)
- **戸建て:** `https://www.livable.co.jp/kounyu/kodate/` (※旧 `/kodate/` から301リダイレクトされるため正規URLへ更新)
- **土地:** `https://www.livable.co.jp/kounyu/tochi/` (※旧 `/tochi/` は404廃止されたため `/kounyu/tochi/` へ更新)
- **エリア検索:** `https://www.livable.co.jp/kounyu/mansion/tokyo/` など
- **注意点:** 一覧のレンダリングはクライアントサイド(JavaScript)で行われている可能性が高い。`data-url` 属性を持つ要素から非同期で部分HTMLを取得している挙動が見られる。
    - APIエンドポイント例: `/p0078/?template-name=...`

### 2. 詳細ページ
- **URLパターン (推定):** `https://www.livable.co.jp/kounyu/mansion/[PROPERTY_ID]/` または `/detail/[PROPERTY_ID]/`
    - ID形式: `C` で始まる英数字など (例: `CX820001` - 投資用での例だが居住用も類似と思われる)
    - ※正確なパターンはブラウザでのアクセス確認または動的レンダリング後のリンク取得が必要。

## 掲載終了・成約済みの判定仕様
- **Next.js 構造判定 (`__NEXT_DATA__`):**
  - 東急リバブルの詳細URLにアクセスした際、物件が成約・掲載終了している場合は404にならずHTTP 200でエリア一覧・検索結果テンプレート（`/templates/bui-005/*` 等）にフォールバック（リダイレクト）される。
  - `props.pageProps.isExpired === true`、またはテンプレートが一覧系（`pageProps.propertyList` が存在し `pageProps.summary` が欠損している場合）は、成約・掲載終了物件として `ListingEndedException` を送出し、`PropertyEvaluation.is_published = False`（`delisted_at = now`）として処理する。
- **テキスト判定:**
  - タイトル、h1、本文に「掲載終了しました」「掲載を終了いたしました」「お探しの物件は見つかりませんでした」等が含まれる場合も `ListingEndedException` を送出する。
- **カタログ・棟一覧ページ判定 (Issue #2288):**
  - 棟の売り出し中物件一覧ページ（URLに `/property-list/` を含む、またはタイトルに `の売り出し中物件` を含むページ）が詳細パーサーへ流入した場合、個別物件詳細ではないため `_check_tokyu_catalog_page_ended` にて `ListingEndedException` を送出し、`PARSER_EXTRACTION_ERROR` を防止する。

## セレクタ (詳細ページ)

### 共通ヘッダー情報
| 項目 | セレクタ | 備考 |
| :--- | :--- | :--- |
| **物件名** | `h1.title` | |
| **価格** | `.price .num` | |
| **住所** | `.detail-data-list dl` (dt="所在地") | |
| **交通** | `.detail-data-list dl` (dt="交通") | |

### 物件概要セクション
`div.m-status-table__wrapper` 内の `dl` リストを走査し、`dt` (項目名) と `dd` (値) をマッピングする。
### 抽出ルール
- **厳格な抽出**: 必須項目（物件名、価格、所在地、間取り、面積）が取得できない場合は、空欄をセットする代わりに例外を発生させ、エラーページとして保存する。
- **フォールバックの排除**: 以前使用されていた "-" などの安易なデフォルト値セットを廃止し、データの正確性を優先する。
- **セレクタ:** `div.m-status-table__wrapper dl`
- **項目名:** `dt`
- **値:** `dd` (内部のリンクから住所を分割抽出可能)

#### マンション (`TokyuMansion`)
| 項目名 (dt) | モデルフィールド | 備考 |
| :--- | :--- | :--- |
| **間取り** | `madori` | |
| **専有面積** | `senyuMenseki` | |
| **所在階** / **所在階数** | `kaisu` / `kaisuStr` / `tatemonoKaisu` | 例: `4階 / 地上9階` → `kaisu`=`4階`（「/」前）、`kaisuStr`=全体（マンションは `階数`→`所在階`→`所在階数` の順で採用し、`建物構造` へはフォールバックしない）、`tatemonoKaisu`=`地上9階`（Issue #535） |
| **建物構造** | `kouzou` | RC, SRCなど |
| **築年月** | `chikunengetsu` | |
| **バルコニー** | `balconyArea` | |
| **向き** | `saikou` | |
| **総戸数** | `soukosu` | |
| **管理会社** | `kanriKaisya` | |
| **管理方式** | `kanriKeitai` | |
| **管理費** | `kanrihi` | |
| **修繕積立金** | `syuzenTsumitate` | |
| **駐車場** | `tyusyajo` | |
| **分譲会社** | `bunjoKaisya` | |
| **施工会社** | `sekouKaisya` | |

#### 戸建 (`TokyuKodate`)
| 項目名 (dt) | モデルフィールド | 備考 |
| :--- | :--- | :--- |
| **間取り** | `madori` | |
| **建物面積** | `tatemonoMenseki` | |
| **土地面積** | `tochiMenseki` | |
| **建物構造** | `kouzou` | |
| **築年月** | `chikunengetsu` | |
| **地目** | `chimoku` | |
| **用途地域** | `youtoChiiki` | |
| **接道状況** | `setsudou` | |
| **建ぺい率** | `kenpei` | |
| **容積率** | `youseki` | |
| **都市計画** | `kuiki` | |

#### 土地 (`TokyuTochi`)
| 項目名 (dt) | モデルフィールド | 備考 |
| :--- | :--- | :--- |
| **土地面積** | `tochiMenseki` | |
| **地目** | `chimoku` | |
| **地勢** | `chisei` | |
| **接道状況** | `setsudou` | |
| **建ぺい率** | `kenpei` | |
| **容積率** | `youseki` | |
| **用途地域** | `youtoChiiki` | |
| **都市計画** | `kuiki` | |
| **建築条件** | `kenchikuJoken` | |
| **国土法届出** | `kokudoHou` | |

## 注意点
- **Bot対策:** `429 Too Many Requests` が発生しやすいため、スクレイピング間隔に注意。
- **データ構造:** `dl > dt, dd` のリスト形式が主だが、一部の物件では異なるレイアウトの可能性があるため、`m-status-table__wrapper` を基準に探索することを推奨。
- **価格レンジ表記 (Issue #1963):** 分譲土地（`/kounyu/bunjou/` 等）では `6,380万円~1億1,500万円` のように半角チルダ `~` を用いた価格レンジ表記が出現する。共通コンバータ `converter.parse_price()` にて `~` / `～` / `〜` で先頭（下限価格）を切り出してから数値化する。
- **外部ドメイン特設サイトの除外 (Issue #2206):** 一覧ページから外部デベロッパー特設サイト（`geo.8984.jp` や `list.co.jp` 等、`livable.co.jp` 以外のホスト）へのリンクが混入する場合がある。`TokyuParser.getPropertyListDestUrl()` にて `livable.co.jp`（およびサブドメイン）以外の URL は `None` を返却してクロール対象から除外する。


## 例外ハンドリング・サーキットブレーカー保護規約 (#2394)
- `TokyuKodateParser._reject_non_property_url` で `/kounyu/bunjou/` 等の非戸建てURLが混入した場合は、`SkipPropertyException` ではなく `IncompatiblePropertyTypeException` を送出する。これにより `DetailFetchCircuitBreaker` が誤作動して後続の正常な戸建て物件取得を中断することを防止する。
