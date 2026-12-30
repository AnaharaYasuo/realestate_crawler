# センチュリー21（`century21`）サイト構造定義

## 1. サイト基本情報
- **会社名**: 株式会社センチュリー21・ジャパン（FCポータル）
- **企業キー**: `century21`
- **ベースURL**: `https://www.century21.jp`
- **レンダリング方式**: 静的 HTML（完全 SSR、`aiohttp` + `BeautifulSoup`）
- **WAF / Cloud 接続性**: CloudFront 経由で Cloud VM（GCP IP 帯）から `200 OK` で直接取得可能
- **文字コード**: `utf-8`
- **対象エリア**: 首都圏4都県（`tokyo -> kanagawa -> saitama -> chiba`）

## 2. 物件種別ごとのベースURL・詳細URL体系

| 物件種別 (`property_type`) | モデルクラス | 一覧開始URL | 詳細URLパターン |
| :--- | :--- | :--- | :--- |
| `mansion` | `Century21Mansion` | `https://www.century21.jp/mansion/tokyo` | `https://www.century21.jp/mansion/{pref}/{city}/detail/{id}` |
| `kodate` | `Century21Kodate` | `https://www.century21.jp/usedkodate/tokyo` | `https://www.century21.jp/kodate/{pref}/{city}/detail/{id}` |
| `tochi` | `Century21Tochi` | `https://www.century21.jp/tochi/tokyo` | `https://www.century21.jp/tochi/{pref}/{city}/detail/{id}` |

## 3. 詳細ページ HTML スペック構造
- `<table>` 内の `<th>` / `<td>` ペア（先頭のローン試算表キー `頭金`, `返済年数`, `金利`, `ボーナス` は除外）
- 主なキー: `所在地`, `沿線情報`, `価格`, `管理費`, `修繕積立金`, `専有面積`, `延床面積`, `土地面積`, `間取り・向き`, `築年月`, `階数`, `物件構造`, `建ぺい率`, `容積率`, `用途地域`, `接道状況`, `土地権利`, `現況`, `引渡し`
