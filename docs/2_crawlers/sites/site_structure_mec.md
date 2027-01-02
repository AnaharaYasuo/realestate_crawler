# 三菱地所ハウスネット（三菱地所の住まいリレー / `mec`）サイト構造定義

## 1. サイト基本情報
- **会社名**: 三菱地所ハウスネット株式会社（三菱地所の住まいリレー）
- **企業キー**: `mec`
- **ベースURL**: `https://www.mec-h.com`
- **レンダリング方式**: 静的 HTML（完全 SSR、`aiohttp` + `BeautifulSoup`）
- **WAF / Cloud 接続性**: CloudFront 経由で Cloud VM（GCP IP 帯）から `200 OK` で直接取得可能
- **文字コード**: `utf-8`
- **推奨リクエスト間隔**: 0.5〜1.0 秒 / 並列数上限 3

## 2. 物件種別ごとのベースURL・詳細URL体系

| 物件種別 (`property_type`) | モデルクラス | 一覧開始URL | 詳細URLパターン | ページネーション |
| :--- | :--- | :--- | :--- | :--- |
| `mansion` | `MecMansion` | `https://www.mec-h.com/mansion/list` | `https://www.mec-h.com/mansion/detail/{CODE}` | `?page=2` (`a[rel="next"]` / `次へ`) |
| `kodate` | `MecKodate` | `https://www.mec-h.com/house/list` | `https://www.mec-h.com/house/detail/{CODE}` | `?page=2` |
| `tochi` | `MecTochi` | `https://www.mec-h.com/land/list` | `https://www.mec-h.com/land/detail/{CODE}` | `?page=2` |
| `investment` | `MecInvestment` | `https://www.mec-h.com/biz/toshi` | `https://www.mec-h.com/biz/{CODE}` | `?page=2` |

## 3. 詳細ページ HTML スペック構造
- **居住用（マンション・戸建・土地）**: `<table>` 内の `<th>` / `<td>` ペア
  - 主なキー: `物件名`, `所在地`, `交通`, `価格`, `管理費`, `修繕積立金`, `専有面積`, `建物面積`, `土地面積`, `間取り`, `建築時期`, `総戸数`, `階層`, `所在階`, `構造`, `建ぺい率／容積率`, `接道方向`, `用途地域`, `地目`, `現況`, `引渡し`, `土地権利`
- **投資用（`/biz/{CODE}`）**: `<dl>` 内の `<dt>` / `<dd>` ペア
  - 主なキー: `物件名`, `所在地`, `交通`, `価格`, `表面利回り`, `年間総収入（現状）`, `専有面積`, `建物面積`, `土地面積`, `築年月`, `構造`, `階層`, `現況`, `引渡し`, `土地権利`

## 4. 掲載終了時の挙動
- `404 Not Found` または本文・タイトルに「お探しの物件は見つかりませんでした」「掲載を終了」「ご指定の物件は見つかりませんでした」が含まれる場合、`ListingEndedException` を送出し `closed` 処理を行う。

## 5. 種別混入防衛 (#2745)
- `MecMansionParser._reject_non_property_url` は `/house/`・`/land/` に加え、投資事業用不動産（`/biz/` の店舗・事務所区分等）URL が混入した場合も `SkipPropertyException(..., permanent=True)` を送出して恒久スキップする。
- `MecInvestmentParser` 経由の動的パーサー切替（`ParserBase._maybe_switch_parser`）時にも切替先 `target_parser._reject_non_property_url(url)` を必ず実行し、さらに `MecMansionParser._parsePropertyDetailPage` 先頭でも多重防衛することで `/biz/` 物件がマンションとして誤パース・必須項目欠損となるのを防止する。
