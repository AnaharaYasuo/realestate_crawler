# TTL再クロール URL正規化重複回避 ＆ TohoMansionParser 所在階抽出仕様 (#1989, #1995)

## 1. 背景
日次14日TTL経過物件再クロールにおいて以下の2件のコード・パーサー起因の不具合が発生した：
1. **`TohoMansionParser` (`invalid_saved: 31`)**: `toho-house.co.jp` の物件詳細ページでは所在階のラベルが `所在階／階数`（例: `3階／地上8階`）となっているが、`_parseFloor` が `所在階数` / `所在階` / `構造・階建て` のみを参照していたため所在階が未抽出となった。
2. **`run_ttl_expired_recrawl.py` (`item_error: 1`)**: DB上に同一物件の「正規化済みURL行」と「クエリ付きURL行」の両方が存在する場合、`_index_existing_by_norm_url` がクエリ付きURL行を選択して `bulk_update` で `pageUrl` を正規化済みURLへ更新しようとし、MySQL の UNIQUE 制約違反（`IntegrityError 1062 Duplicate entry`）が発生した。

## 2. 仕様変更
- **`TohoMansionParser._parseFloor`**:
  - 参照キーに `所在階／階数` および `所在階/階数` を追加し、先頭の `<数字>階` を抽出する。
- **`run_ttl_expired_recrawl._index_existing_by_norm_url`**:
  - 同一正規化キーに対して複数行が存在する場合、既に正規化済みURL（`raw == UrlMatcher.normalize(raw)`）を保持する行を優先してマップに登録する。
- **`run_ttl_expired_recrawl._updatable_model_field_names` (#2003)**:
  - `bulk_update` の更新対象フィールドからユニークキー `pageUrl` を除外し、既存レコード更新時の `1062 Duplicate entry` 衝突を構造的に防止する。
- **`ParseDetailPageAsyncBase._classify_fetch_exception` (#2003)**:
  - `IncompatiblePropertyTypeException` を `SkipPropertyException` より先に分岐し、正常な種別不一致フィルタリングによるサーキットブレーカー（`CIRCUIT_BREAKER_OPEN`）およびクールダウンの誤発動を防止する。

---

## Playwright 永久ハング防止・定時停止ワーカー強制キャンセル仕様 (Issue #2035)

- **背景**: 日次TTL再クロール実行中、Playwright による `athome` ページ取得時に Chromium IPC ハングが発生すると、`asyncio.gather(*workers)` が定時停止時刻（`--stop-at-jst 12:00`）到達後も終了せず、最終バッチフラッシュおよび ProxySQL 停止へ進めない事象が発生した。
- **仕様**:
  1. `AthomeParser._getContent` は `_athome_fetch_with_playwright` を `asyncio.wait_for(..., timeout=90)` でラップし、タイムアウト時は例外を捕捉して基底 HTTP フェッチャーへフォールバックする。
  2. `run_ttl_expired_recrawl._process_one_deque_target` は 1URL あたりのハードタイムアウト（`max(90, timeout_sec * 3)` 秒）を適用し、タイムアウト時は `transient_skipped` として記録してワーカーを継続稼働させる。
  3. `run_ttl_expired_recrawl._await_workers_with_deadline_grace` は `deadline_utc` 到達後、猶予時間（`max(60, timeout_sec * 2)` 秒）内に完了しないハングワーカーを `task.cancel()` で強制回収し、確実に `batch_buffer.flush_remaining()` を実行して終了する。


---

## 追記 (2026-12-10 / Issue #2092): ProxySQL 停止時トラフィック保護 ＆ 再クロール4件のパーサー・ルーティング修正

### 1. ProxySQL 停止時の他プロセス・トラフィック保護 (`run_ttl_expired_recrawl.py`)
- `--stop-proxysql-on-exit` 指定時であっても、`LocalProdInfraContext.__exit__` は以下を必ず検証する：
  1. `_has_other_active_crawler_processes()` が `True` の場合（他のローカルクローラー/DBプロセスが稼働中）、ProxySQL の停止チェックを実行せず維持する。
  2. `_run_safe_proxysql_stop_check(skip_traffic_check=False)` を常に `skip_traffic_check=False` で呼び出し、Cloud Run ジョブ稼働有無およびネットワークトラフィック有無の双方を確認した上で安全に停止判定する。

### 2. パーサー・ルーティング修正
- `baseParser.py` (`_soup_from_content`): 巨大HTMLでの `len(str(soup))` 全シリアライズによる `MemoryError` を防止し、`html.parser` フォールバック時は `bytes` を `str` に安全デコードして `ParserRejectedMarkup` を回避する。
- `tohoParser.py` (`TohoKodateParser`): 建物面積のラベルが `延床面積` となっている物件に対してフォールバック抽出する。
- `mizuhoParser.py` (`MizuhoMansionParser`): 物件名に `店舗` / `事務所` 等の事業用キーワードが含まれる物件を `SkipPropertyException(permanent=True)` で除外する。
- `url_router.py`: ミサワホーム詳細ページ URL（`realestate.misawa.co.jp/search/sale/detail/`）のルーティングを追加する。
