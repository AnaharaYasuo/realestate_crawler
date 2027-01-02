---
name: local-daily-crawlers
description: ローカル専用の日次クローラー群（Phase 2: 健美家 14日TTL超過再クロール、Phase 3: homes/smtrc/keikyu/reguide、Phase 3a: athome、Phase 1: 健美家 日次5種別並列）を PPPoE ローテーション制御付きで実行し、失敗時のプローブ・低並列再実行・根本修正・PR→productionマージおよび PPPoE 切断・ProxySQL フェイルクローズ安全停止検証まで自律完遂するスキル。
---

# ローカル専用 日次クローラー実行・エラー対処スキル (`local-daily-crawlers`)

`realestate_crawler` において、クラウド IP WAF ブロックまたは PPPoE IP ローテーション要件のためローカル端末（Windows ホスト）での実行が必須な日次クローラー群を、以下の順序で実行・監視・エラー対処・安全停止する。

- **実行時刻目安**: 毎日 `18:00 JST`（カットオフ上限: 翌日 `17:45 JST`）
- **対象会社**: `kenbiya`, `athome`, `homes`, `smtrc`, `keikyu`, `reguide`
- **実行順序**:
  1. **Phase 2（`kenbiya` 14日TTL超過再クロール、`wan_pp2` 15秒ローテーション）** と **Phase 3（`homes`, `smtrc`, `keikyu`, `reguide`、PPPoE 不使用）** を**同時並列**で起動
  2. Phase 2 完了後、**Phase 3a（`athome`、`wan_pp2` 排他利用）** を実行
  3. Phase 2（および `wan_pp2` 利用の Phase 3a）との衝突を避けつつ、翌日 `17:45 JST` より前であれば **Phase 1（`kenbiya` 日次5種別同時並列: list=`wan_pp2` 15s / detail=`wan_pp1` 600s）** を実行

> クラウド対応サイトの通常クロールは `daily-cloud-crawlers`、クラウド側 14日TTL超過再クロールは `daily-ttl-recrawl` を使用する。

---

## 絶対遵守ルール
1. **サブエージェント禁止**: `invoke_subagent` / `define_subagent` はいかなる場合も絶対に使用せず、メインエージェント自身が直接実行すること。
2. **ホスト Python・完全ヘッドレス実行**: `.env` の `EXECUTION_ENV=host` / `PYTHON_PATH` を使用し、Docker 必須化は行わない。
3. **Windows PowerShell 5.1 ログリダイレクト厳守**: 長時間実行時の `.NET OutOfMemoryException` を防ぐため、必ず `cmd /c "... > logfile.log 2>&1"` を使用する。`Tee-Object` や `*>` リダイレクトは全面禁止。
4. **日次クォータ制限なし（Phase 2）**: `--company-ratio-quota` は付与せず `--ttl-days 14` のみで全件対象とする（カットオフは `--stop-at-jst 17:45`）。
5. **リトライ上限・一時エラーでの途中打ち切り禁止**: クローラー（`kenbiya` 等）が `Exceeded max retries` や一時的ネットワーク／タイムアウトエラーで `exit 1` しても打ち切らない。差分クロールキャッシュ等で途中再開できるため、カットオフ（`17:45 JST`）に達するか完走（`exit 0`）するまで、二重起動・PPPoE 衝突がないことを確認した上で再開し完遂すること。
6. **kenbiya 再起動時の全5種別一括再起動ルール**: Phase 1 の `kenbiya` を修正・復旧等で再起動する際は、一部種別のみを再起動せず、必ず**全5種別（`mansion`, `kodate`, `tochi`, `invest_apartment`, `invest_building`）を停止した上で全5種別一括で再起動**すること。
7. **HTTP 503 / WAF フォールバックの即時 kill 禁止**: 組み込みの `Kenbiya503Recovery`（list: `wan_pp2` 15s / detail: `wan_pp1` 600s）に復旧を委ね、実行を継続する。
8. **他セッション保護・PPPoE 切断・フェイルクローズ安全停止**: 全フェーズ完了・停止後（再実行・修正検証含む）は必ず `ensure_router_pppoe_disconnected()` で `wan_pp1` / `wan_pp2` を切断し、ProxySQL（`proxysql-instance-prod`）は他ジョブ非稼働を確認した上でバイパスオプションなしの安全ゲートのみで判定すること（`--skip-traffic-check` や強制停止は全面禁止）。

---

## Step 1: 最新 master 反映と前提確認
1. `git fetch origin master && git merge --ff-only origin/master` を実行し、`src/crawler/scripts/ops/run_kenbiya_ttl_recrawl.py` および `src/crawler/scripts/ops/run_all_crawlers.py` の存在を確認する。
2. 既存の `kenbiya` / `athome` / `run_all_crawlers.py` プロセスが残存していないこと（二重起動・PPPoE 衝突なし）を確認する。
3. ProxySQL（`proxysql-instance-prod`, `asia-northeast1-a`）および IAP トンネル（`127.0.0.1:6033`、`SELECT 1`）の疎通前提を確認する。

---

## Step 2: Phase 2 と Phase 3 の同時並列起動

### Phase 2: `kenbiya` 14日TTL超過再クロール（`wan_pp2` 15s ローテーション）
- Phase 1 と Phase 3 が ProxySQL を継続利用するため、**`--stop-proxysql-on-exit` は付与しない**。
- `cmd /c "... > logs/runs/<YYYYMMDD>/kenbiya_ttl_recrawl.log 2>&1"` でバックグラウンド起動する：
```cmd
set PYTHONPATH=src/crawler&& set PYTHONIOENCODING=utf-8&& set STORAGE_BACKEND=gcs&& set GCS_BUCKET_NAME=realestate-images-sumifu-prod&& set GL_ROUTER_LIST_INTERFACE=wan_pp2&& set GL_ROUTER_DETAIL_INTERFACE=wan_pp2&& set KENBIYA_LIST_PROXY=http://192.168.8.1:8882&& set KENBIYA_DETAIL_PROXY=http://192.168.8.1:8882&& set KENBIYA_LIST_PPPOE_ROTATE_WAIT_SEC=1&& set KENBIYA_DETAIL_PPPOE_ROTATE_WAIT_SEC=1&& set KENBIYA_DETAIL_MIN_INTERVAL=0.8&& python -u src/crawler/scripts/ops/run_kenbiya_ttl_recrawl.py --ensure-local-prod-infra --ttl-days 14 --stop-at-jst 17:45 --playwright-concurrency 4 --db-concurrency 4 --db-batch-size 50 > logs/runs/<YYYYMMDD>/kenbiya_ttl_recrawl.log 2>&1
```

### Phase 3: ローカル非 PPPoE WAF/Playwright サイト群（Phase 2 と同時並列）
- 対象: `homes` 全種別, `smtrc`, `keikyu`, `reguide`（いずれもルーター PPPoE 不使用、`run_all_crawlers.py` の動的メモリ並列制御により `kenbiya` と安全に並列稼働可能）。
```cmd
cmd /c "python -u src/crawler/scripts/ops/run_all_crawlers.py --phase3-local-waf --stop-time=17:45 > logs/runs/<YYYYMMDD>/phase3_local_waf.log 2>&1"
```

### 起動確認と定期進捗監視
- 起動約 60 秒後に起動ログ（ルーター PPPoE 接続、`SELECT 1 == 1`、`kenbiya` 対象件数、初期進捗）を確認し、簡潔に開始報告する。
- Phase 2・Phase 1 では `schedule` ツールで **30 分間隔の進捗チェック**を設定し、処理済み・残り件数が前進していることを確認する。30 分以上進捗が 0 の場合は放置せず、直ちにログ・ハングスナップショットを調査して復旧する。
- 共有 ProxySQL 停止によるサーキットブレーカー終了が発生した場合で、かつ Cloud Run 日次クローラー稼働帯（`01:00〜06:55 JST`）外であれば、同一コマンドを再実行して自動復旧させる。

---

## Step 3: Phase 3a（`athome`）の直列実行（`wan_pp2` 排他利用）
Phase 2 完了後、Phase 1 開始前（または Phase 1 完了後）に `wan_pp2` を排他利用できるよう直列で起動する：
```cmd
cmd /c "set ATHOME_PROXY=http://192.168.8.1:8882&& set GL_ROUTER_ATHOME_INTERFACE=wan_pp2&& python -u src/crawler/scripts/ops/run_all_crawlers.py --company=athome --no-skip-portals --stop-time=17:45 > logs/runs/<YYYYMMDD>/phase3a_athome.log 2>&1"
```

---

## Step 4: Phase 1（`kenbiya` 日次5種別並列）の実行
Phase 2 完了後、翌日 `17:45 JST` より前であれば、以下 5 種別を**5つの独立プロセスとして同時並列起動**する：
- 種別一覧: `mansion`, `kodate`, `tochi`, `invest_apartment`, `invest_building`
- 必須環境変数:
  - `GL_ROUTER_LIST_INTERFACE=wan_pp2`
  - `GL_ROUTER_DETAIL_INTERFACE=wan_pp1`
  - `KENBIYA_LIST_PROXY=http://192.168.8.1:8882`
  - `KENBIYA_DETAIL_PROXY=http://192.168.8.1:8881`
  - `KENBIYA_LIST_PPPOE_ROTATE_WAIT_SEC=15`
  - `KENBIYA_DETAIL_PPPOE_ROTATE_WAIT_SEC=600`
  - `KENBIYA_DETAIL_PARALLEL_LIMIT=2`
  - `LOCAL_DETAIL_CONCURRENCY=2`
  - `LOCAL_CRAWLER_LOCAL_WORKER_CONCURRENCY=2`
  - `KENBIYA_LIST_MIN_INTERVAL=6.0`
  - `KENBIYA_DETAIL_MIN_INTERVAL=0.8`
  - `KENBIYA_DEFER_DETAIL_DISPATCH=false`
- 各プロセス起動例（`<ptype>` を 5 種別それぞれに展開）:
```cmd
cmd /c "set PYTHONPATH=src/crawler&& set PYTHONIOENCODING=utf-8&& set STORAGE_BACKEND=gcs&& set GCS_BUCKET_NAME=realestate-images-sumifu-prod&& set GL_ROUTER_LIST_INTERFACE=wan_pp2&& set GL_ROUTER_DETAIL_INTERFACE=wan_pp1&& set KENBIYA_LIST_PROXY=http://192.168.8.1:8882&& set KENBIYA_DETAIL_PROXY=http://192.168.8.1:8881&& set KENBIYA_LIST_PPPOE_ROTATE_WAIT_SEC=15&& set KENBIYA_DETAIL_PPPOE_ROTATE_WAIT_SEC=600&& set KENBIYA_DETAIL_PARALLEL_LIMIT=2&& set LOCAL_DETAIL_CONCURRENCY=2&& set LOCAL_CRAWLER_LOCAL_WORKER_CONCURRENCY=2&& set KENBIYA_LIST_MIN_INTERVAL=6.0&& set KENBIYA_DETAIL_MIN_INTERVAL=0.8&& set KENBIYA_DEFER_DETAIL_DISPATCH=false&& python -u src/crawler/main.py --company=kenbiya --type=<ptype> > logs/runs/<YYYYMMDD>/kenbiya_<ptype>.log 2>&1"
```
- 翌日 `17:45 JST` 前に稼働中の全フェーズプロセスを整然と停止し、次回スケジュールとの衝突を防止する。

---

## Step 5: 完了後のエラー分析・実対処（報告だけで終了しないこと）
全フェーズ（Phase 2 / Phase 3 / Phase 3a / Phase 1）のいずれかで、非ゼロ終了・0 件取得異常（`is_empty_result=False`）・`unresolved_url`・`invalid_saved`・`item_error`・非一時的（非 503/タイムアウト）エラー・`transient_skipped` が 1 件以上発生した場合は、**必ずログと保存生エラー HTML（`src/crawler/tests/error_pages/...` 等）から根本原因を切り分け、以下まで完遂する。**

- **A. 相手先サイトの 503・メンテ・タイムアウト・レート制限**:
  - 対象ドメインへ軽量プローブ（HTTP ステータス・レスポンス本文確認）を行い、復旧状況・並列度・WAF/Cookie 状態を判定する。
  - 復旧済み／一時混雑解消時は、該当会社を低並列（例: `--company <comp> --concurrency 4 --domain-concurrency 1 --weak-domain-concurrency 1`、`kenbiya` の場合は全5種別一括または TTL ランナー）で再実行し、解消を確認する。
- **B. コード・パーサー・WAF/Playwright 待機・セレクタ・ルーティング起因の不具合**:
  - 独立 Worktree（`.worktrees/<branch-name>`）上で仕様書・回帰単体テスト・最小修正を実施し、`pytest`・`src/crawler/tests/unit/test_architecture_harness.py`・`ruff check` 合格を確認する。
  - コミット・プッシュ・PR 作成・`master` ➔ `production` マージまで完了させた上で、失敗した会社・種別・URL を再実行して `>0` 件または `0` エラーへの解消を確認する（`kenbiya` を再起動する場合は必ず全5種別一括）。
- **C. 外部要因のみで即時解消不可能なもの**:
  - 一次証跡（HTTP ステータス・本文抜粋・確認時刻・リトライ結果）と次回自動リトライ対象を明記する。

---

## Step 6: PPPoE 切断・ProxySQL フェイルクローズ安全停止検証・最終報告
1. 全フェーズ（および修正後の再実行）完了後、残存プロセスが 0 件であることを確認する。
2. **`wan_pp1` / `wan_pp2` を必ず切断**: `ensure_router_pppoe_disconnected()` を呼び出して PPPoE セッションを解放する。
3. **ProxySQL フェイルクローズ安全停止チェック（バイパスオプション禁止）**:
   Pure-Python（`GceRestClient` / `ensure_resources_stopped.py` / `check_proxysql_status.py`）で他セッション・アクティブトラフィック・外部 DB 接続・Cloud Run ジョブが稼働していない場合のみ停止・`TERMINATED` を確認する：
   ```cmd
   set PYTHONPATH=src/crawler&& python src/crawler/scripts/ensure_resources_stopped.py --instance-name=proxysql-instance-prod --zone=asia-northeast1-a
   set PYTHONPATH=src/crawler&& python src/crawler/scripts/ops/check_proxysql_status.py --check-safety
   ```
   - 他ジョブ稼働時は絶対に停止せず `RUNNING` 維持（`skipped_reason`）を報告する。
4. `logs/runs/<YYYYMMDD>/` 配下の結果ログ（`kenbiya` TTL、`kenbiya` 5種別、`athome`、`homes`、`smtrc`、`keikyu`、`reguide`）を集計し、成功・修正/再実行内容・残存失敗・PPPoE/ProxySQL 状態を簡潔に報告して終了する。
