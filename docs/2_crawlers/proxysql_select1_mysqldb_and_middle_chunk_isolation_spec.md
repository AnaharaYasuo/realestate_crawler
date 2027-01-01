# ProxySQL SELECT 1 疎通確認の MySQLdb 対応および中間ページチャンクフラッシュ例外分離仕様 (#2794)

## 1. 背景と課題
1. **`_check_proxysql_select1` における `pymysql` 未導入エラー**:
   - `package.api.kenbiya._check_proxysql_select1` が `import pymysql` を直接実行していたが、本リポジトリの依存関係（`requirements.txt`）には `mysqlclient` (`MySQLdb`) のみが含まれており、`pymysql` はインストールされていない。
   - このため常に `ModuleNotFoundError` が内部で発生して `False` が返却され、親管理トンネルが正常に稼働・復旧していても「ProxySQL未疎通」と誤認され、リトライや自動復旧が機能しなくなっていた。
2. **中間ページストリームにおけるパース例外と下流チャンクフラッシュ例外の混同**:
   - `package.api.api.ParseMiddlePageAsyncBase._process_middle_page_stream` において、一覧HTMLのパース処理（`parser_func`）と下流のチャンクフラッシュ（`_flush_middle_page_chunk`：差分判定DBクエリおよび詳細ディスパッチ）が同一の `try...except Exception` ブロック内に混在していた。
   - このため、高負荷時に一時的なDB切断（MySQL Error 2013）や下流ディスパッチ例外が発生すると、「Middle Page Parse Failure」として誤判定され、正常に取得・パースできたHTMLが `src/crawler/tests/error_pages/` に保存され、ジョブ全体がパース失敗扱い（0件取得）となっていた。

## 2. 仕様

### 2.1 ProxySQL 疎通確認の `MySQLdb` 優先対応 (`package.api.kenbiya`)
- `_check_proxysql_select1(host: str = "127.0.0.1", port: int = 6033, timeout: int = 5) -> bool`:
  - `MySQLdb` を最優先でインポートし、`pymysql` はフォールバックとして安全に扱う。
  - `MySQLdb.connect` の引数（`passwd`, `db`）および `pymysql.connect` の引数（`password`, `database`）を適切にマッピングする。
  - `SELECT 1` を実行し、`row[0] == 1` を確認する。
  - どちらのドライバもインポートできない場合は Django の `django.db.connection` を用いた `SELECT 1` をフォールバックとして試行する。

### 2.2 中間ページストリーム処理の例外分離・堅牢化 (`package.api.api`)
- `ParseMiddlePageAsyncBase._process_middle_page_stream(self, response, current_url: str, all_results: list[Any]) -> str`:
  - **HTMLパースフェーズ**: `self._iter_allowed_detail_urls(parser_func, response)` の実行を保護。パース中に例外が発生した場合は従来どおり `LOG_FAILED_TO_PARSE_MIDDLE_PAGE` を出力し、`_save_error_html_by_url` にてエラーHTMLを保存して再送出する。
  - **チャンクフラッシュフェーズ**: `_flush_middle_page_chunk` はパース処理とは別個に保護。
    - チャンクフラッシュ中に例外が発生しても、パースエラー（`Middle Page Parse Failure`）として扱わず、エラーHTMLの保存も行わない。
    - 一時的なDB切断エラー（`OperationalError`, `DatabaseError`）が発生した場合は、短時間のバックオフ（リトライ）を行い、復旧を試行する。
    - 最終的に失敗した場合は、下流ディスパッチエラーとして適切なログを出力して例外を送出する。
