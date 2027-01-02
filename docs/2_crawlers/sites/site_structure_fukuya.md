# 福屋不動産販売（`fukuya`）サイト構造定義

## 1. サイト基本情報
- **会社名**: 株式会社福屋不動産販売
- **企業キー**: `fukuya`
- **ベースURL**: `https://www.fukuya-k.co.jp`
- **レンダリング方式**: 静的 HTML（完全 SSR、`aiohttp` + `BeautifulSoup`）
- **WAF / Cloud 接続性**: WAF ブロックなし。Cloud VM（GCP IP 帯）から `200 OK` で直接取得可能
- **文字コード**: `utf-8`
- **対象エリア**: 全国展開エリア 14 都府県（`shutoken` / `kansai` / `fukuoka`: 東京・埼玉・千葉・神奈川・大阪・兵庫・京都・奈良・滋賀・三重・和歌山・岡山・福岡・佐賀）

## 2. 物件種別ごとの全国 2 段階クロール構造

`/{category}`（`parseRootPage` → 全国 14 都府県 `/{region}/{category}/{pref}/area/all`）➔ `/{region}/{category}/{pref}/area/all`（`parsePropertyListPage` + `parseNextPage`（`ul.pageNaviItem a.act` の次兄弟 `li > a`）→ 全ページ詳細URL）の 2 段階構成。

| 物件種別 (`property_type`) | モデルクラス | 全国開始URL | 詳細URLパターン |
| :--- | :--- | :--- | :--- |
| `mansion` | `FukuyaMansion` | `https://www.fukuya-k.co.jp/mansion` | `https://www.fukuya-k.co.jp/{region}/mansion/{pref}/{city}/{id}` |
| `kodate` | `FukuyaKodate` | `https://www.fukuya-k.co.jp/ikkodate` | `https://www.fukuya-k.co.jp/{region}/ikkodate/{pref}/{city}/{id}` |
| `tochi` | `FukuyaTochi` | `https://www.fukuya-k.co.jp/land` | `https://www.fukuya-k.co.jp/{region}/land/{pref}/{city}/{id}` |

## 3. 詳細ページ HTML スペック構造
- `<table>` 内の `<th>` / `<td>` ペア（`<th>` 内にツールチップ説明文が含まれるため、見出し先頭ラベルを抽出）
- 主なキー: `価格`, `所在地`, `交通`, `築年月`, `間取り`, `階数/階建`, `専有面積`, `建物面積`, `土地面積`, `バルコニー面積`, `管理費等`, `修繕積立金`, `構造`, `建ぺい率`, `容積率`, `用途地域`, `接道状況`, `現況`, `引渡可能日`, `土地権利`
- **物件名見出し (`_parsePropertyName`)**: ヘッダーロゴ `<h1>FUKUYA</h1>` がページ先頭 `<h1>` として出現するため、スペック表 `物件名` 未記載時は `h1.mainTtl` を優先抽出し、さらに `<h1>` 走査時は `FUKUYA`・`住まい探し`・`の物件詳細ページ` を除外する（Issue #2736）。
- **築年月正規化 (`PropertyDataValidator._is_aged_building`)**: `1972（昭和47年）年8月(築54年)` のような括弧内元号付き表記は括弧除去後に西暦4桁を抽出し、`datetime.date` / `datetime.datetime` 両方で築30年以上の実在低価格マンション（例: 99万円団地）を正しく判定する（Issue #2736）。
