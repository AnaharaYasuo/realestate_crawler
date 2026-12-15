# サイト構造: 大成有楽不動産販売 (ietan)

## 概要
- **サイト名:** 大成有楽不動産販売 (ietan.jp)
- **ベースURL:** `https://www.ietan.jp`
- **タイプ:** 居住用（中古マンション, 戸建, 土地）
- **レンダリング方式:** 静的HTML (SSR)

## URLパターン

### 1. スタート・検索結果 (一覧ページ)
- **中古マンション:** `https://www.ietan.jp/mansion/tokyo/list/c_{code}?page={n}`
- **戸建て:** `https://www.ietan.jp/kodate/tokyo/list/c_{code}?page={n}`
- **土地:** `https://www.ietan.jp/tochi/tokyo/list/c_{code}?page={n}`
- **ページネーション戦略:** `UrlPatternPagination`（`?page={n}`）

### 2. 詳細ページ
- **中古マンション:** `https://www.ietan.jp/mansion/detail/{id}` (例: `MHF95987`)
- **戸建て:** `https://www.ietan.jp/kodate/detail/{id}`
- **土地:** `https://www.ietan.jp/tochi/detail/{id}`

## セレクタ (詳細ページ)

### 共通情報
- **物件名:** `h1` または `section.estateProfile dl.dataBlock` の `物件名`
- **価格:** `.price` (正規表現で円単位整数化)
- **スペックマップ:** `section.estateProfile` 配下の `<dt>` と `<dd>` を1対1で抽出・キャッシュ

| 項目名 (dt) | モデルフィールド | 抽出・変換ルール |
| :--- | :--- | :--- |
| **所在地** | `address` | 文字列抽出 |
| **交通** | `traffic` | 駅徒歩分数 |
| **専有面積** | `senyuMenseki` | `converter.parse_menseki` |
| **間取り** | `madori` | 文字列抽出 (例: 2LDK) |
| **築年月** | `chikunengetsu` | `converter.parse_chikunengetsu` (例: 1999年01月) |
| **構造・階建** | `kouzou`, `kaisu` | 構造(SRC等)と所在階/総階数へ分割 |
| **管理費** | `kanrihi` | `converter.parse_price` |
| **修繕積立金** | `syuzenTsumitate` | `converter.parse_price` |
| **土地権利** | `tochikenri` | 文字列 (所有権等) |

### 掲載終了検知
- HTTP 404
- 本文中の「お探しの物件は見つかりませんでした」「掲載を終了いたしました」検知で `ListingEndedException` 送出。

## 更新履歴 (Auto-Heal Batch #1465)
- `IetanMansionParser._parsePropertyDetailPage`: URLに `/kodate/` または `/land/` が含まれる非マンション物件を `SkipPropertyException` で除外する4層物件種別防衛ガードを追加。

## Auto-Heal 仕様追記 (#1465)
- **URLルーター種別厳格化**: `url_router.py` の Ietan ルートパターンを共通の `ietan\.jp/` から種別ごとの明示パターン（`ietan\.jp/mansion/`, `ietan\.jp/kodate/`, `ietan\.jp/land/`）へ分離し、戸建て・土地URLがマンションパーサーへ誤ルーティングされることを防止する。

## Auto-Heal 仕様追記 (2026-12-10 #1465)
- **物件種別スイッチ回帰防衛**: `IetanMansionParser` へ `/kodate/detail/`（店舗・事務所・住宅付店舗等）が渡された場合、`_maybe_switch_parser` により `IetanKodateParser` へ確実に切り替わることを単体テストで継続保証する。

## Auto-Heal 仕様追記 (2026-12-13 #1465)
- **誤登録レコードの恒久非公開化 (`permanent=True`)**: `IetanMansionParser._reject_non_property_url` および `_parsePropertyDetailPage` で `/kodate/` や `/land/` 等の非マンションURLを検知した際は、HTTP取得・種別スイッチングより前に `SkipPropertyException(..., permanent=True)` を送出し、過去に誤登録された既存DBレコードを再クロール時に確実に自動非公開化（Delisting）するとともにサーキットブレーカーの誤発火を防止する。
- **非居住用マンション種別（店舗・事務所／住宅付店舗等）の除外ガード (#2228)**: タイトル・物件名・物件種別スペックに「店舗・事務所」「住宅付店舗」「店舗付住宅」等の非マンション種別が含まれる場合も `SkipPropertyException(..., permanent=True)` を送出し、必須項目欠損（専有面積未抽出）やML推論へのノイズ混入を防止する。
