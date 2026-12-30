# ポラス・ポラスネット中古（`polus`）サイト構造定義

## 1. サイト基本情報
- **会社名**: ポラスグループ（株式会社中央住宅 / ポラスネット中古）
- **企業キー**: `polus`
- **ベースURL**: `https://www.chuko.polusnet.com`
- **レンダリング方式**: 静的 HTML（完全 SSR、`aiohttp` + `BeautifulSoup`）
- **WAF / Cloud 接続性**: WAF ブロックなし。Cloud VM（GCP IP 帯）から `200 OK` で直接取得可能
- **文字コード**: `utf-8`
- **対象エリア**: 東京・埼玉・千葉（ポラスの主商圏3都県を `tokyo -> saitama -> chiba` の順で自動巡回）

## 2. 物件種別ごとのベースURL・詳細URL体系

| 物件種別 (`property_type`) | モデルクラス | 一覧開始URL | 詳細URLパターン |
| :--- | :--- | :--- | :--- |
| `mansion` | `PolusMansion` | `https://www.chuko.polusnet.com/mansion/area/tokyo/` | `https://www.chuko.polusnet.com/detail.php?k={CODE}` |
| `kodate` | `PolusKodate` | `https://www.chuko.polusnet.com/house/area/tokyo/` | `https://www.chuko.polusnet.com/detail.php?k={CODE}` |
| `tochi` | `PolusTochi` | `https://www.chuko.polusnet.com/land/area/tokyo/` | `https://www.chuko.polusnet.com/detail.php?k={CODE}` |

## 3. 詳細ページ HTML スペック構造
- `.modBlockDetail01__table-item` 内の `.modBlockDetail01__table-title`（キー）と `.modBlockDetail01__table-cell`（値）
- 主なキー: `販売価格`, `所在地` / `住所`, `交通`, `専有面積`, `バルコニー面積`, `土地面積`, `建物面積`, `間取り`, `完成時期（築年月）` / `築年月`, `構造`, `所在階`, `総戸数`, `管理費`, `修繕積立金`, `建ぺい率`, `容積率`, `用途地域`, `私道負担・接道`, `現況`, `引渡し`, `土地権利`, `地目`

## 4. 掲載終了時の挙動
- `404 Not Found` または本文に「お探しの物件は見つかりませんでした」「掲載が終了」「公開終了」が含まれる場合、`ListingEndedException` を送出する。
