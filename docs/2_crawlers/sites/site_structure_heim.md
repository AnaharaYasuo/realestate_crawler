# 東京セキスイハイム (`heim`) サイト構造・パーサー仕様

## 対象ドメイン・URL構造
- 分譲地ハブページ: `https://www.tokyo816.jp/bunjou/property/<property_id>/` または `.../index.html`
- 物件概要ページ: `https://www.tokyo816.jp/bunjou/property/<property_id>/outline/`
- 区画詳細ページ: `https://www.tokyo816.jp/bunjou/property/<property_id>/plan_detail/<plan_id>/`

## パース仕様（#1803 建ぺい率・容積率・交通補完）
- 分譲地ハブページ（`/bunjou/property/<id>/` および `/bunjou/property/<id>/index.html`）の HTML には物件概要テーブル（建ぺい率・容積率・詳細な交通表記）が含まれず、同階層の `outline/` ページ（`/bunjou/property/<id>/outline/`）に記載されている。
- `HeimParser.parsePropertyDetailPage` は、分譲地ハブページのパース後に `kenpei`・`youseki`・`traffic`・`railwayWalkMinute1` のいずれかが未抽出の場合、`outline/` URL を追加取得してスペック表（`th`/`td`, `dl`/`dt`/`dd`, JSON-LD `PropertyValue`）を抽出し、欠損項目（建ぺい率・容積率・交通・徒歩分数・所在地）を補完する。
- 徒歩分数の抽出では、`徒歩24~25分` や `徒歩19～20分` などの範囲表記にも対応し、下限値（最短徒歩分数）を `railwayWalkMinute1` として抽出する。
- `outline/` 取得が失敗（ネットワークエラー・404等）した場合でも本体パース結果は破棄せず、警告ログのみ出力して継続する。


## 変更履歴（Auto-Heal バッチ修復 #2223）
- `_heim_address_from_page_text`: 対象都道府県を `東京都` 限定から全国都道府県（北海道・東京都・京都府・大阪府・各県）へ拡張。
- `_parsePriceStr` / `_parseTochiMensekiStr`: 分譲地トップページ等の区画テーブル行（`<td>` 内の `販売価格` / `土地面積` テキスト）からのフォールバック抽出を追加。

## 掲載終了検知仕様 (#2277)
- `tokyo816.jp` の掲載終了物件ページ（`/bunjou/property/<id>/index.html` および `/outline/`）は HTTP 200 で空ボディ（259バイト前後）かつ `<meta http-equiv="refresh" content="0;URL=/bunjou/">` による一覧ページへのリダイレクト HTML を返す。
- `HeimParser._raise_if_listing_ended` は、`<meta http-equiv="refresh">` のリダイレクト先が一覧・トップページ（`/bunjou/` や `/` 等）かつ本文テキストが空の場合に `ListingEndedException` を送出し、`PARSER_EXTRACTION_ERROR` / `StrictExtractionFailed` による誤スキップを防止する。



## 予告広告（価格・土地面積未定）ページのスキップ仕様 (2026-12-18)
- `HeimTochiParser._parsePropertyDetailPage` において、本文に「予告広告」「本広告時に公開」等の予告広告マーカーが含まれ、かつ価格または土地面積が未設定のページは `SkipPropertyException(permanent=True)` を送出して正常スキップする（Issue #2310）。
