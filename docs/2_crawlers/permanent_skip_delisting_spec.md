# 永続スキップ物件（Permanent Skip）の自動 Delist 永続化仕様

## 1. 背景・課題 (#1447, #1458, #1463, #1955, #1957)
- パーサーが元サイト側のデータ欠損・誤植（所要時間未記載、1900年以前築年数誤植）や非対象種別（`athome /buy_other/` の非戸建等）を検知して `SkipPropertyException` または `IncompatiblePropertyTypeException` を送出した際、従来は `ParseDetailPageAsyncBase._classify_fetch_exception` が `(None, False, None)` を返していた。
- その結果、過去に異常データで DB に保存された既存レコードの `PropertyEvaluation.is_published` が `True` のまま残留し、日次テレメトリ（`auto_heal_parsers.py`）で繰り返し再検知される問題が発生していた。

## 2. 仕様
1. **`SkipPropertyException` の永続フラグ (`permanent: bool = False`)**:
   - 一時障害（タイムアウト・メンテナンス・アクセスブロック等）はデフォルト `permanent=False` とし、既存レコードの公開状態は変更せずサーキットブレーカー／クールダウン判定の対象とする。
   - 元サイトデータ不備・非対象種別など永続的に除外すべき物件は `permanent=True` で `SkipPropertyException` を送出する（対象: `daikyoParser.py`, `mizuhoParser.py`, `misawaParser.py`, `nomuraParser.py`, `athomeParser.py`）。
2. **`ParseDetailPageAsyncBase._classify_fetch_exception` の分類動作**:
   - `SkipPropertyException(permanent=True)` は `(None, True, None)`（`is_listing_ended=True`）を返し、サーキットブレーカー／クールダウンを加算しない。
   - `IncompatiblePropertyTypeException` は別種別テーブル対象物件のスキップであり、従来通り `(None, False, None)` を返す。
   - 呼び出し元の `_treatPage` ➔ `_handle_skipped_property()` ➔ `_sync_persist_delisted()` により、既存 `PropertyEvaluation` を `is_published=False, delisted_at=now_utc, needs_recrawl=False` として確定除外する。
