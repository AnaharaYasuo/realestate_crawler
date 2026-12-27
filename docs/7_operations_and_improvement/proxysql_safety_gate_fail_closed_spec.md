# ProxySQL 安全停止ゲート・フェイルクローズ & 他セッション絶対保護仕様書 (Issue #2531)

## 1. 背景と課題

共有インフラである ProxySQL インスタンス（`proxysql-instance-prod`、zone: `asia-northeast1-a`）は、複数の開発者、複数のリモートエージェントセッション、Cloud Run ジョブ、日次クローラー、および TTL 再クロールによって共用されている。

しかし、以下の設計・実装の欠陥により、**他のセッションやジョブが稼働している最中に ProxySQL が誤って停止されるインシデント**が発生した：

1. **フェイルオープン欠陥 (`proxysql_safety.py`)**:
   `check_active_db_connections()` が例外（接続拒否、タイムアウト、トンネル切断等）に遭遇した際、エラーログを出力しつつ `return 0, ...`（接続数 0 件）を返していたため、DB 状態が確認不能であるにもかかわらず「アクティブ接続なし」と判定して安全ゲートを通過させていた。
2. **トンネル切断順序の逆転 (`LocalProdInfraContext.__exit__`)**:
   自前で起動した IAP トンネルを先に終了（`self._terminate_tunnel()`）させてから `safe_check_and_stop_proxysql()` を呼び出していたため、`127.0.0.1:6033` への接続が必ず拒否（`ConnectionRefusedError: [Errno 111]`）となり、上記 1 のフェイルオープンと合わさって無条件で ProxySQL が停止されていた。
3. **アイドル外部セッションの誤判定**:
   `_is_external_connection()` で `cmd == "Sleep" and elapsed_time > max_idle_sec (300s)` の条件により、開発者や他エージェントが接続プールを保持したまま待機しているセッションを「非アクティブ」として切り捨てていた。
4. **`--skip-traffic-check` の危険な使用**:
   直近のネットワーク通信量チェックをバイパスするオプションが定期スクリプトやスケジュールトリガーのプロンプトで安易に使用され、他セッションがまさに通信中であっても検知できずに停止させていた。

---

## 2. 根本改修仕様

### 2.1 フェイルクローズ原則の完全強制 (`proxysql_safety.py`)
- `check_active_db_connections()` は、DB への接続やクエリ実行に失敗した場合、**接続数 `-1` とエラーメッセージ**を返す。
- `safe_check_and_stop_proxysql()` は、`active_db_conns < 0`（エラー・確認不能）の場合、**停止を絶対拒否 (`skipped_reason="db_check_failed"`, `stopped=False`)** する。
- トンネルが起動していない場合でも、フェイルセーフとして一時的な Pure-Python IAP トンネルを自動確立して確認を試みるか、確認できなければ絶対に停止しない。

### 2.2 外部セッションの完全保護
- システム内部ユーザー（`SYSTEM_DB_USERS = {"event_scheduler", "root", "cloudsqladmin", "monitor"}`）以外の外部接続が存在する場合、たとえ `cmd == "Sleep"` であっても「他セッション（開発者・別エージェント・待機中ジョブ）が存在する」と判定し、停止をブロックする。

### 2.3 トンネル切断順序の是正 (`run_ttl_expired_recrawl.py`)
- `LocalProdInfraContext.__exit__` では、**自前の IAP トンネルを切断する前に `_run_safe_proxysql_stop_check()` を実行する**。
- これにより、自前トンネル経由で確実に `SHOW PROCESSLIST` が実行され、他セッションの有無を正確に判定できる。
- 他セッションが存在する場合は、ProxySQL を停止せず、自身の IAP トンネルのみを安全に切断して終了する。

### 2.4 `--skip-traffic-check` の全面撤廃・他セッション通信保護
- 日次再クロール、定期クローラー、スケジュールトリガー、運用マニュアルから `--skip-traffic-check` を完全排除する。
- 直近 10 分間のネットワークトラフィック（Cloud Monitoring）で 1MB 以上の通信が検知された場合、他セッションが通信中であるとみなして ProxySQL の停止を必ずスキップする。

### 2.5 実行にまつわる全スケジュール・スクリプト・コードの書き換え
- `src/crawler/package/utils/proxysql_safety.py`: フェイルクローズ強制、外部接続全件保護
- `src/crawler/scripts/ensure_resources_stopped.py`: フェイルクローズ対応、トラフィックチェック保護
- `src/crawler/scripts/ops/run_ttl_expired_recrawl.py`: トンネル切断前チェック、`--skip-traffic-check` 撤廃
- `src/crawler/scripts/ops/check_proxysql_status.py`: 安全停止確認のフェイルクローズ連携
- `.agents/policies/environment_control_policy.md`: 「他セッション稼働中の停止絶対禁止」規約の明文化
- スケジュールトリガー（Trigger ID: `33bc2da8-1676-545e-82c9-137a37cf8ea5`）: プロンプト内の `--skip-traffic-check` を撤廃し、「他セッション稼働中は絶対に止めない」指示へ更新
