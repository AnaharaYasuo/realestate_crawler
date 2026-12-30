# 福屋不動産販売（`fukuya`）サイト構造定義

## 1. サイト基本情報
- **会社名**: 株式会社福屋不動産販売
- **企業キー**: `fukuya`
- **ベースURL**: `https://www.fukuya-k.co.jp`
- **レンダリング方式**: 静的 HTML（完全 SSR、`aiohttp` + `BeautifulSoup`）
- **WAF / Cloud 接続性**: WAF ブロックなし。Cloud VM（GCP IP 帯）から `200 OK` で直接取得可能
- **文字コード**: `utf-8`
- **対象エリア**: 全国展開エリア 14 都府県（`shutoken` / `kansai` / `fukuoka`: 東京・埼玉・千葉・神奈川・大阪・兵庫・京都・奈良・滋賀・三重・和歌山・岡山・福岡・佐賀）

## 2. 物件種別ごとの全国 3 段階クロール構造

`/{category}`（`parseRootPage` → 全国 14 都府県 `/area`）➔ `/{region}/{category}/{pref}/area`（`parseAreaPage` → 市区町村 `/search`）➔ `/{region}/{category}/{pref}/{city}/search`（`parsePropertyListPage` + `parseNextPage` → 詳細URL）の 3 段階構成。

| 物件種別 (`property_type`) | モデルクラス | 全国開始URL | 詳細URLパターン |
| :--- | :--- | :--- | :--- |
| `mansion` | `FukuyaMansion` | `https://www.fukuya-k.co.jp/mansion` | `https://www.fukuya-k.co.jp/{region}/mansion/{pref}/{city}/{id}` |
| `kodate` | `FukuyaKodate` | `https://www.fukuya-k.co.jp/ikkodate` | `https://www.fukuya-k.co.jp/{region}/ikkodate/{pref}/{city}/{id}` |
| `tochi` | `FukuyaTochi` | `https://www.fukuya-k.co.jp/land` | `https://www.fukuya-k.co.jp/{region}/land/{pref}/{city}/{id}` |

## 3. 詳細ページ HTML スペック構造
- `<table>` 内の `<th>` / `<td>` ペア（`<th>` 内にツールチップ説明文が含まれるため、見出し先頭ラベルを抽出）
- 主なキー: `価格`, `所在地`, `交通`, `築年月`, `間取り`, `階数/階建`, `専有面積`, `建物面積`, `土地面積`, `バルコニー面積`, `管理費等`, `修繕積立金`, `構造`, `建ぺい率`, `容積率`, `用途地域`, `接道状況`, `現況`, `引渡可能日`, `土地権利`
