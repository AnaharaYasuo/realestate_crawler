# 健美家 (Kenbiya) レートリミット対策・スロットリング制御仕様書 (Issue #1574)

## 1. 概要と背景
健美家（Kenbiya）クローラーは、物件リスト探索（約1.5万件超）後に詳細ページURLを並行ワーカープールへディスパッチして取得するアーキテクチャとなっている。
しかし、短時間に高頻度のリクエストが集中した際、健美家サーバー側から HTTP 429 (Too Many Requests) が返却され、パーサーのセーフガード（`ServerBusyException`）によりスキップされる事象が確認された。

本改修では、次回以降のクローリング実行においてサーバー負荷を低減し、HTTP 429 の発生を抑止して安定した物件取得を行うための恒久的なリクエストレート制御・並行度制御を導入する。

---

## 2. 変更仕様

### 2.1 API層におけるサイト別ダウンロードディレイの追加
- **対象**: `package.api.api.ParseDetailPageAsyncBase.SITE_DOWNLOAD_DELAYS`
- **仕様**: `kenbiya: 2.0`（秒）を登録。
- **効果**: 詳細ページフェッチ実行前に `_apply_download_delay_if_needed` が呼び出され、全並行ワーカー間で最低2秒の間隔（グローバルロック `_SITE_RATE_LOCK` により制御）が保証される。

### 2.2 パーサー層におけるスロットリング動作の常時有効化
- **対象**: `package.parser.kenbiyaParser.KenbiyaParserBase._throttle_before_request`
- **仕様**:
  - これまで `K_SERVICE` / `CLOUD_RUN_JOB` / `KENBIYA_THROTTLE=true` の環境のみで有効化されていたリクエスト間隔制御を、ローカル本番実行・全環境において**既定で有効化**する。
  - 最小インターバルは既定で `2.0` 秒とし、環境変数 `KENBIYA_MIN_INTERVAL` により柔軟にカスタマイズ（例: `3.0` 秒等）を可能にする。
  - 無効化したい場合は環境変数 `KENBIYA_THROTTLE_DISABLED=true` のみで明示的にスキップ可能とする。

### 2.3 動的並行度制御（Adaptive Concurrency）におけるキャップ設定
- **対象**: `package.api.adaptive_concurrency.AdaptiveConcurrencyController.SITE_CONCURRENCY_CAPS`
- **仕様**: `"kenbiya": 1` を追加。
- **効果**: 詳細並行度の上限をサイト単位で1並行に絞り込み、過剰なバーストアクセスを根底から防止する。

---

## 3. テストと検証方針 (TDD)
1. **単体テスト (`test_kenbiya_rate_limit_throttle.py`)**:
   - `ParseDetailPageAsyncBase.SITE_DOWNLOAD_DELAYS["kenbiya"]` が `2.0` 秒以上で定義されていることを検証。
   - `AdaptiveConcurrencyController.SITE_CONCURRENCY_CAPS["kenbiya"]` が `1` に設定されていることを検証。
   - `KenbiyaParserBase._throttle_before_request` がローカル環境下でも呼び出され、指定インターバル（`KENBIYA_MIN_INTERVAL`）を満たすスリープ制御が行われることをモック/実測テストで検証。
2. **既存テストおよびハーネス (`test_architecture_harness.py`)**:
   - リファクタリングおよび追加がプロジェクトアーキテクチャ規約に合致していることを検証。

## curl_cffi による TLS フィンガープリント模倣と直列実行 (Issue #1628)
- `kenbiyaParser.py` では `curl_cffi` (`AsyncSession(impersonate="chrome")`) を使用し、Chrome の TLS/HTTP2 フィンガープリントを模倣する。
- `KENBIYA_MIN_INTERVAL` のデフォルトを `1.0` 秒（+ `0.5〜1.5` 秒のランダムジッター）に設定する（Issue #1639, #1652）。
- `run_all_crawlers.py` で `kenbiya` 実行時は `parallel=1`（直列実行）を強制する。

## マルチイベントループ対応 (Issue #1646)
- `KenbiyaParserBase._request_lock` を `asyncio.Lock()` から `threading.Lock()` へ変更し、異なるイベントループから呼ばれた際の `RuntimeError: ... is bound to a different event loop` を防止する。

## 予防的60分クールダウンの既定無効化と差分クエリ時のProxySQL自動復旧 (Issue #1890)
- `src/crawler/package/api/kenbiya.py`: `KENBIYA_COOLDOWN_WORK_SECONDS` のデフォルトを `3600` から `0` に変更し、`COOLDOWN_WORK_SECONDS <= 0` の場合は `_KenbiyaDetailBase._get_cooldown_config()` が `None` を返すようにする。これにより、503 が発生していない安定稼働中に 60 分ごとに不要な 10 分停止を行わずスループットを維持する（実際の 503 検知時は `[Kenbiya503Recovery]` による自動 IP ローテーションが引き続き機能する）。
- `src/crawler/package/api/differential.py`: `_query_existing_records_sync` で `OperationalError` / `DatabaseError`（`2013`, `2006`, `2003`, `10061`, `lost connection`, `server has gone away`, `can't connect`）を検知した際、`_ensure_proxysql_tunnel_ready()` を呼び出して `proxysql-instance-prod` VM および IAP トンネルを自動復旧してからリトライする。

## Issue #1894: 一覧・詳細レート制限分離 ＆ 2フェーズ遅延ディスパッチ既定無効化
- 2026-11-28 本番稼働ログ分析により、健美家 WAF の 503 制限は一覧ページ（約 10 分ごとに発火）に集中しており、詳細ページ（`/re_`）は 4.5 時間以上連続アクセスしても 503 ゼロであることが確認された。
- `src/crawler/package/parser/kenbiyaParser.py`: `_resolve_min_interval(url)` を導入し、一覧ページには `KENBIYA_LIST_MIN_INTERVAL`（既定 `6.0` 秒）、詳細ページ（`/re_` を含む URL）には `KENBIYA_DETAIL_MIN_INTERVAL`（既定 `0.8` 秒・控えめな緩和）を適用する。いずれも未設定かつ `KENBIYA_MIN_INTERVAL` が明示設定されている場合は `KENBIYA_MIN_INTERVAL` へフォールバックする。
- `src/crawler/package/api/kenbiya.py`: `_KenbiyaStartBase._defer_detail_dispatch_until_list_complete()` は環境変数 `KENBIYA_DEFER_DETAIL_DISPATCH`（既定 `false`）で制御し、デフォルトで一覧巡回と詳細取得を並行パイプライン実行する。

## Issue #1902: 健美家最終プロセス終了時の `wan_pppoe` 自動切断・解放
- `src/crawler/main.py`: `_release_kenbiya_pppoe_if_last_process(company)` を実装し、`company == "kenbiya"` のクロール終了時（正常終了・例外終了・停止時刻カットオフのすべて）に他の `kenbiya` クローラープロセスが稼働していない場合のみ `ensure_router_pppoe_disconnected()` を呼び出して `wan_pppoe` を切断・解放する。これにより次回開始時の無駄な待機なしにフレッシュな IP で開始できる。

## Issue #1909: IP ローテーション後の全プロセス WAF Cookie 強制破棄
- `src/crawler/package/parser/kenbiyaParser.py`: `Kenbiya503Recovery` 完了時に共有状態ファイルへ `ip_rotated_at` を記録し、全プロセスが `_throttle_before_request` 内で `ip_rotated_at` の更新を検知したら即座にインメモリ WAF Cookie（`_waf_cookies`）を破棄して新 IP で再取得する。

## Issue #1912: 2本目 PPPoE（`KENBIYA_DETAIL_PROXY`）による詳細ページ経路・Cookie 完全分離
- `src/crawler/package/parser/kenbiyaParser.py`: 環境変数 `KENBIYA_DETAIL_PROXY`（例: `http://192.168.8.1:8882` / GL-MT3000 上の `wan_pp2` バインド `tinyproxy`）が設定されている場合、詳細ページ（`/re_`）の通信は一覧用セッション・一覧用 WAF Cookie（`_waf_cookies`）とは完全に分離された専用 `curl_cffi` セッション（`_detail_cffi_session`）および `KENBIYA_DETAIL_PROXY` 経由で実行する。これにより一覧（`wan_pp1`）と詳細（`wan_pp2`）の IP・TCP セッション・Cookie を完全に分離する。

## Issue #1918: `wan_pp1` / `wan_pp2` 定数化 ＆ `KENBIYA_LIST_PROXY` 対応 ＆ 一覧・詳細 503 リトライ完全独立
- `src/crawler/package/utils/router_controller.py`: `PPPOE_LIST_INTERFACE`（既定 `"wan_pp1"`）および `PPPOE_DETAIL_INTERFACE`（既定 `"wan_pp2"`）を定数化し、`router_controller.py` / `kenbiya.py` のハードコード `"wan_pppoe"` を置換する。
- `src/crawler/package/parser/kenbiyaParser.py`: `_resolve_list_proxy_url(url)` を追加し、`KENBIYA_LIST_PROXY`（例: `http://192.168.8.1:8881`）で一覧ページも明示的にプロキシ経由（`wan_pp1`）へルーティングする。さらに `_get_state_path_for_url(url)` により詳細ページ（`KENBIYA_DETAIL_PROXY` 有効時）は独立した共有状態ファイル（`*_detail.json`）および `wan_pp2` を使用し、一覧（`wan_pp1`）と詳細（`wan_pp2`）の 503 リトライ・IP ローテーションを完全に独立させる。

## Issue #1921: 起動前 PPPoE プロキシ疎通自動復旧 ＆ WAF ウォームアップタイムアウト緩和 ＆ スロットル復帰時再同期
- `src/crawler/package/utils/router_controller.py` / `src/crawler/main.py`: `ensure_proxy_pppoe_up(proxy_url, interface)` および `_ensure_kenbiya_proxies_ready(company)` を追加し、`kenbiya` 起動時に `KENBIYA_LIST_PROXY` / `KENBIYA_DETAIL_PROXY` が設定されている場合は事前疎通チェックを行い、前回終了時の切断等で不通になっていれば自動で該当 PPPoE インターフェースを再接続（`reconnect_router_pppoe`）する。
- `src/crawler/package/parser/kenbiyaParser.py`: `_warmup_waf_cookies()` の `page.goto` を `wait_until="domcontentloaded", timeout=30000` に変更し、並列起動時の広告待ちタイムアウトによる Cookie 未取得を防止する。また `_throttle_before_request()` が他プロセスのローテーション完了待ちから復帰した際にも `_sync_ip_rotation_cookie_invalidation()` の再同期と `_sleep_recovery_resume_jitter()` を適用する。

## Issue #1924: 一覧・詳細 PPPoE ローテーション待機時間分離 ＆ プロキシ一時切断リトライ猶予
- `src/crawler/package/parser/kenbiyaParser.py`:
  - `_resolve_pppoe_rotate_wait_sec(url)` を追加し、一覧（`KENBIYA_LIST_PPPOE_ROTATE_WAIT_SEC`、例: BB.excite `15` 秒）と詳細（`KENBIYA_DETAIL_PPPOE_ROTATE_WAIT_SEC`、例: 楽天ひかり `600` 秒）で異なる PPPoE 切断待機時間を設定できるようにする（未設定時は従来の `KENBIYA_PPPOE_ROTATE_WAIT_SEC` へフォールバック）。
  - `_handle_transport_error(e, url, max_timeouts)` を追加し、PPPoE 再接続・`tinyproxy` 再バインド中に発生する一時的なプロキシ接続エラー（`curl: (7)` / `proxy`）では即座に `ServerDownException` とせず、10秒以上（ローテーション実行中なら残時間＋5秒）待機しつつ最大 `max_timeouts + 3` 回までリトライする。

## Issue #1927: PPPoE ローテーション待機中の fire-and-forget 300秒ドレインタイムアウト抑止
- `src/crawler/package/api/api.py`: `_is_kenbiya_pppoe_rotation_active()` を追加し、`_is_wait_timeout_exceeded()` にて一覧または詳細の PPPoE ローテーション（600秒待機等）が進行中である間は `drain_timeout`（300秒無進捗）による誤検知キャンセルを抑止する。
- **Issue #1944**: `DEFAULT_FIRE_AND_FORGET_DRAIN_TIMEOUT_SEC` を `0.0`（デフォルト無効化）とし、一覧終了後の詳細取得ドレイン待機を無進捗タイムアウトで強制打ち切りしない設計とする。あわせて `_is_pppoe_rotation_active()` も `_is_kenbiya_pppoe_rotation_active()` へ委譲し、環境変数でドレインタイムアウトを明示有効化した場合でも詳細 (`"/re_"`) ローテーション中に `last_progress_time` と `start` を確実にリセット・延長する。

## Issue #1930: PPPoE ローテーション中の `curl: (28)` タイムアウトへのプロキシ再試行猶予拡張
- `src/crawler/package/parser/kenbiyaParser.py`: `_handle_transport_error()` のプロキシ一時エラー判定に `curl: (28)`（`tinyproxy` 経由での PPPoE 再接続中ハング・15秒タイムアウト）を追加し、3回連続タイムアウトで即 `ServerDownException` 終了するのを防止する。

## Issue #1915: IP ローテーション後の `curl_cffi` セッション再生成・最終試行の冗長ローテーション抑止・復帰ジッター分散
- `src/crawler/package/parser/kenbiyaParser.py`:
  - `_sync_ip_rotation_cookie_invalidation()` で `_waf_cookies = {}` の直接代入ではなく `cls._invalidate_waf_cookies()` を呼び出し、`_waf_cookie_version` を確実にインクリメントして `_get_or_create_cffi_session()` に旧 `curl_cffi` セッションを破棄・再生成させる。
  - `_getContent()` の最大試行回数を `max_timeouts + 1` とし、最終試行（`is_last_attempt=True`）では `_handle_stale_tokyo_fallback()` による冗長な 600 秒 PPPoE ローテーションをスキップすることで、すべての IP ローテーション後に必ず新 IP でのリクエスト試行を保証する。
  - `_handle_503_with_pppoe_recovery()` で他プロセスのローテーション完了を待機したプロセスに対し、`_sleep_recovery_resume_jitter()` によるランダム遅延（`KENBIYA_RECOVERY_RESUME_JITTER_MAX`、既定 `45.0` 秒・下限 `5.0` 秒）を挟むことで、復帰直後の同時アクセス衝突を回避する。
- **設定・タイムアウト・解決関数の集約（`src/crawler/package/utils/kenbiya_config.py`）**:
  - `kenbiyaParser.py`・`router_controller.py`・`kenbiya.py`・`main.py`・`api.py` に散逸していた環境変数読み込みヘルパー（`env_str` / `env_bool` / `env_int` / `env_float`）、タイムアウト定数（HTTP 15s / Playwright 20s / WAF Warmup 30s / LuCI 15s / Proxy Probe 5s / PPPoE Connect 30s / File Lock 5s / Fire-and-Forget Wait・Drain）、およびプロキシ・インターフェース・PPPoE 待機秒数の解決関数を `kenbiya_config.py` へ単一ソースとして集約する。
  - デフォルトの PPPoE インターフェース割り当ては、一覧側 `wan_pp2`（BB.excite・即時IP変更）、詳細側 `wan_pp1`（楽天ひかり）とする。
- **連続タイムアウト / プロキシエラー時の自動 PPPoE 復旧**:
  - `_handle_transport_error()` で `proxy` / `curl: (7)` / `curl: (28)` が 2 回以上連続した場合、WAF tarpit / 回線不調とみなして `_handle_503_with_pppoe_recovery(url)` を起動し、IP ローテーションで復旧する。
  - `_getContent()` の `curl_cffi` 使用時リトライ上限は `max_timeouts + 3` とし、PPPoE 復旧後の再試行回数を確保する。
- **一覧・詳細 URL 別 PPPoE インターフェース明示指定（Issue #1622-#1626）**:
  - `KenbiyaParserBase._resolve_pppoe_interface_for_url(url)` を導入し、`KENBIYA_DETAIL_PROXY` 対象の詳細 URL（`/re_`）には `get_detail_pppoe_interface()`（既定 `wan_pp1`）、一覧 URL には `get_list_pppoe_interface()`（既定 `wan_pp2`）を返す。
  - `_rotate_pppoe_ip()` および `_disconnect_pppoe_on_503()` では、`disconnect_wan_pppoe(interface=iface)` / `reconnect_wan_pppoe(interface=iface)` / `_get_wan_pppoe_ip(interface=iface)` を明示的に呼び出し、詳細側の 503 ローテーションが誤って一覧用インターフェースを切断・競合させる事象（およびそれに伴う長時間停滞・クローリング打ち切り）を根本防止する。
- **全一覧完了後の詳細ページ `wan_pp2` 自動フェイルオーバー ＆ 接続ルート変数保持（Issue #1961）**:
  - `kenbiya_config.py` に一覧稼働中マーカー（`register_list_crawl_active()` / `unregister_list_crawl_active()` / `is_any_list_crawl_active()`、PID 生存確認付き）と `KenbiyaRoute(proxy_url, interface, rotate_wait_sec)` / `resolve_kenbiya_route_for_url(url)` を導入する。Windows 環境では `os.kill(pid, 0)` がコンソールプロセス群へ `CTRL_C_EVENT` (SIGINT) を送信してしまうため、`_is_pid_alive()` は Win32 `OpenProcess` / `GetExitCodeProcess`（`ctypes`）で安全に生存判定を行う（Issue #1976）。
  - 各プロセスは一覧クロール開始時にマーカーを登録し、一覧終了時（`_wait_for_active_fire_and_forget_threads()` 開始時および `main.py` の `finally`）にマーカーを解除する。全プロセスの一覧クロールが完了（マーカー 0 件）すると、詳細ページも自動的に高速な一覧側ルート（`wan_pp2` / `KENBIYA_LIST_PROXY` / 15 秒ローテーション）へ切り替わる。
  - `KenbiyaParserBase` はリクエストごとに解決した `KenbiyaRoute` を `self._active_route` として変数保持し、503 検知時の切断・待機・再接続は必ず `self._active_route.interface` / `self._active_route.rotate_wait_sec` を参照して制御することで、切替境界での PPPoE インターフェース取り違えを構造的に防止する。
- **一時的な HTTP 500/502/504 のリトライ・単件スキップ ＆ 中断イベント時の誤 `TimeoutError` 防止（Issue #1993）**:
  - `KenbiyaParserBase._handle_curl_cffi_response()` にて HTTP 500 / 502 / 504 を受信した場合、即座に `ServerBusyException`（全詳細ワーカー打ち切り）を送出せず、短時間バックオフ後に `None` を返してリトライし、リトライ上限超過時は当該 1 件のみスキップして他物件の処理を継続する（503 は従来どおり PPPoE IP 切替で復旧）。
  - `api.py` の `_check_wait_results()` にて、`_server_busy_abort_event.is_set()` が立っている場合も `STOP_FLAG_FILE` と同様に実行中スレッドに対する誤 `TimeoutError` 送出を抑止する。

- **[#1998] 詳細ページ用 `curl_cffi` セッションの IP ローテーション連動リセット**: `KenbiyaParserBase._get_or_create_detail_cffi_session()` でも `_waf_cookie_version` を追跡し、いずれかの並行プロセスで 503 による IP ローテーション（`_invalidate_waf_cookies()`）が発生した際に、詳細用セッションと旧 IP 紐づき Cookie を全並行プロセスで破棄・再作成する。

- **[#2000] 詳細セッションのホーム画面軽量ウォームアップ＆モダンブラウザ指紋への限定**: `KenbiyaParserBase._get_or_create_detail_cffi_session()` の新規作成・IPローテーション後再作成時に、詳細ルート用プロキシ経由で `KENBIYA_HOME_URL` への軽量ウォームアップ GET を実行して初期 Cookie を取得する（`KENBIYA_WAF_WARMUP_DISABLED=true` で無効化可）。あわせて `_IMPERSONATE_PROFILES` から古いブラウザプロファイル（`edge99`, `chrome110`, `safari15_3` 等）を除外しモダンプロファイルに限定する。
- **[#2000] IPローテーション復帰時のスタガー待機をデフォルト無効化**: 全プロセス共通ファイルロック（`_throttle_before_request`）でリクエスト間隔が直列化されているため、`DEFAULT_RECOVERY_RESUME_JITTER_MIN_SEC` / `DEFAULT_RECOVERY_RESUME_JITTER_MAX_SEC` を `0.0` に変更し、復帰時の不要な空白待機（最大45秒）を廃止する。
- **[#2006] 詳細ルート専用の実 Chrome (`headless=False`) WAF Cookie ウォームアップ**: `KenbiyaParserBase._warmup_detail_waf_cookies(proxy_url=...)` を追加し、詳細ルート用プロキシ（`wan_pp1` / 切替後は `wan_pp2`）経由で実 Chrome を起動して JS チャレンジ通過済み WAF Cookie と User-Agent を一覧用とは独立して取得・反映する。IPローテーション（`_invalidate_waf_cookies()`）やプロキシ切替時に自動破棄・再取得する。
- **[#2384] 一覧実行中マーカー (`kenbiya_list_active_<pid>.marker`) の PID 再利用・幽霊マーカー対策**: `register_list_crawl_active()` でマーカーに `pid` に加えてプロセス名 (`name`) と起動時刻 (`create_time`) を JSON 保存し、`is_any_list_crawl_active()` で生存確認に加えて **Python プロセスであること** と **起動時刻の一致（許容誤差 2 秒以内）** を検証する。異常終了等で残ったマーカーの PID が Windows で別プロセスに再利用された場合でも、自動的に stale 判定して削除し、一覧完了後の `wan_pp2`（15秒ローテーション）フェイルオーバーが阻害されないようにする。
- **[#2397] PPPoE ローテーション中の一時プロキシ 500 エラーでの誤 `ServerDownException` 防止**: `KenbiyaParserBase._handle_transport_error()` において、他プロセスが PPPoE ローテーション中（`rot_rem > 0`）に発生する `CONNECT tunnel failed, response 500` 等のプロキシエラーは `consecutive_timeouts`（上限 `max_timeouts + 3`）へカウントせずローテーション完了まで待機する（無限ループ防止のため最大 30 回まで）。また、自プロセスからの `_handle_503_with_pppoe_recovery()` が成功（`True`）した際も `consecutive_timeouts` を `0` にリセットする。
- **[#2922] BAN 済み IP 再利用の回避（PPPoE ローテーション）＆ `last_status` 記録**:
  - 健美家の HTTP 503 (`Server is busy.`) を受けた IP は時間経過で自然回復しないため、`KenbiyaParserBase._record_and_get_banned_ips()` により共有状態ファイル（`state_path`）の `banned_ips`（`dict[str, float]`：`ip -> banned_at_epoch`）へ TTL 付き（`KENBIYA_BANNED_IP_TTL_SEC`、デフォルト `14400.0` 秒 = 4時間、`<= 0` で無効化）で記録する。`_read_shared_state()` も `banned_ips` を保持する。
  - `_rotate_pppoe_ip()` は再接続後の `new_ip` を `_evaluate_pppoe_rotation_ip()` で検証し、`new_ip != old_ip` かつ `new_ip not in banned_ips` の場合のみ再開する。直近 BAN 済み IP が再割り当てされた場合は警告ログを出力して切断→待機→再接続を継続する。
  - `_getContent()` の `LoadPropertyPageException`（最大リトライ超過）メッセージに `(last_status={last_status})` を付与し、GCS `failures/*.json` からも最終 HTTP ステータスを判別可能にする。
