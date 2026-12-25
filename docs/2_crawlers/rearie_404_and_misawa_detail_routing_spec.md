# Rearie API 404 掲載終了判定および Misawa 詳細URLルーティング仕様 (#2133)

## 1. 背景
日次 TTL 経過物件再クロールにおいて、以下の2件のコード・ルーティング起因エラーが発生した。

1. **Rearie (`parser_failed`)**: 掲載終了物件の API (`https://phfudousan.repros.jp/api/v1/{kodateDetail,tochiDetail}/?id=...`) が HTTP 404 の HTML エラーページ（`<!DOCTYPE html>...<title>Error</title>...`）を返却するが、`RearieParser.parsePropertyDetailPage` が直接 `json.loads()` を呼び出して `JSONDecodeError` となっていた。
2. **Misawa (`unresolved_url`)**: `UrlRouter.ROUTES` の `misawa` エントリが `bukken_type=9/10` クエリ付きURLのみを対象としており、詳細ページURL（`https://realestate.misawa.co.jp/search/sale/detail/<id>/`）にマッチしていなかった。

## 2. 仕様
- `RearieParser.parsePropertyDetailPage`:
  - API レスポンスの JSON デコードに失敗し、先頭が HTML（`<!doctype html` または `<html`）である場合は `ListingEndedException` を送出する。
  - `res_json.get("data", res_json)` が空または dict 以外の場合も `ListingEndedException` を送出する。
- `UrlRouter.ROUTES`:
  - `realestate\.misawa\.co\.jp/search/sale/detail/` に対して `mansion` / `kodate` / `tochi` / `investment` / `invest_kodate` / `invest_apartment` / `apartment` の各パーサー・モデルルートを登録し、`property_type` 指定時に一意に解決する (#2133, #2477)。
- `UrlRouter._find_best_route`:
  - `_PTYPE_CANDIDATES` により、`apartment` ⇔ `invest_apartment` ⇔ `investmentapartment`、および `invest_kodate` ⇔ `investmentkodate` ⇔ `kodate` の表記揺れを相互吸収して解決する (#2477)。

