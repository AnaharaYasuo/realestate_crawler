# センチュリー21（`century21`）サイト構造定義

## 1. サイト基本情報
- **会社名**: 株式会社センチュリー21・ジャパン
- **企業キー**: `century21`
- **ベースURL**: `https://www.century21.jp`
- **レンダリング方式**: 静的 HTML（完全 SSR、`aiohttp` + `BeautifulSoup`）
- **WAF / Cloud 接続性**: Cloud VM（GCP IP 帯）から `200 OK` で直接取得可能（2027-01-02 実測ベンチマーク: 実詳細URL 12〜24件ずつ・並列度 3〜16 で全件 `200 OK`・エラー0件。`conc=8`: 11.16 rps / 平均 0.60s / p95 1.09s、`conc=10`: 12.56 rps / 平均 0.61s / p95 0.94s、`conc=16`: 17.69 rps / 平均 0.54s / p95 1.22s）。相手先負荷とのバランスを考慮し `DETAIL_PARALLEL_LIMIT = 8`, `MIDDLE_PARALLEL_LIMIT = 1` を採用（Issue #2889）。なおグローバルデフォルトのワーカープール上限は `3`（Issue #1211）のため、単一プロセスで並列度 `8` をフル活用する場合は実行時に `CLOUD_CRAWLER_LOCAL_WORKER_CONCURRENCY=8`（または `CRAWLER_LOCAL_WORKER_CONCURRENCY=8`）を併用すること。
- **文字コード**: `utf-8`
- **対象エリア**: 全国47都道府県（`hokkaido`〜`okinawa`、大分は `ohita`）

## 2. 全国 47 都道府県 × 市区町村 2 段階クロール構造

- **Stage 1 (`START`)**: `/{category}/{pref}`（`hokkaido` 開始、`parseNextPrefPage` で 47 都道府県を順次遷移）から `parseRootPage` で全市区町村一覧 URL `/{category}/{pref}/a_{code}?limit=100` を抽出。
- **Stage 2 (`LIST`)**: 各市区町村ページ（1ページあたり最大 100 件表示）から `parsePropertyListPage` で詳細 URL を抽出し、`parseNextPage`（`a.pagination--arr.is-next`）で最終ページまで追従。

| 物件種別 (`property_type`) | モデルクラス | 全国開始URL | 市区町村一覧URL | 詳細URLパターン |
| :--- | :--- | :--- | :--- | :--- |
| `mansion` | `Century21Mansion` | `https://www.century21.jp/mansion/hokkaido` | `/{category}/{pref}/a_{code}?limit=100` | `https://www.century21.jp/mansion/{pref}/{city}/detail/{id}` |
| `kodate` | `Century21Kodate` | `https://www.century21.jp/usedkodate/hokkaido` | `/{category}/{pref}/a_{code}?limit=100` | `https://www.century21.jp/kodate/{pref}/{city}/detail/{id}` |
| `tochi` | `Century21Tochi` | `https://www.century21.jp/tochi/hokkaido` | `/{category}/{pref}/a_{code}?limit=100` | `https://www.century21.jp/tochi/{pref}/{city}/detail/{id}` |

## 3. 詳細ページ HTML スペック構造
- `<table>` 内の複数列 `<th>` / `<td>` ペア（`zip(tr.find_all("th"), tr.find_all("td"))` で全列抽出）
- 主なキー: `価格`, `所在地`, `沿線情報`, `専有面積`, `その他面積`, `土地面積`, `延床面積`, `間取り・向き`, `築年月`, `階建/階`, `物件構造`, `管理費`, `修繕積立金`, `用途地域`, `建ぺい率`, `容積率`, `接道状況`, `地目`, `現況`, `引渡時期`, `土地権利`
- 地方の低価格土地（例: `0.1万円` = 1,000円など明示的に `万円` / `円` 表記を伴う実在物件）は `DataValidator` にて正常値として許容する（Issue #2770）。
- 実在の極小区分マンション（`6.0㎡` 以上 `10.0㎡` 以下、低価格帯 `< 1,500万円` または `㎡`/`m²`/`m2` 明示表記あり。例: `6.42m²` の 1R 260万円物件）および築30年以上の低価格マンション（`30万円` 以上 `100万円` 未満）は `PropertyDataValidator` にて正常値として許容する（`datetime.date` / `datetime.datetime` 両対応。Issue #2734）。
