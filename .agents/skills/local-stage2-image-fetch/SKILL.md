---
name: local-stage2-image-fetch
description: ローカル実行必須 10 社（kenbiya, athome, homes, smtrc, keikyu, reguide, ietan, haseko, adcast, toho）の Stage 1 通過物件画像を 512px JPEG 圧縮して GCS へ保存・PropertyImage 登録し、失敗時のプローブ・低並列再実行・根本修正・PR→productionマージおよび ProxySQL フェイルクローズ安全停止検証まで自律完遂するスキル。
---

# ローカル必須サイト Stage 2 画像取得・エラー対処スキル (`local-stage2-image-fetch`)

`realestate_crawler` において、ローカル実行が必須の 10 社を対象に、Stage 1 通過物件（＋ML 選択バイアス防止用の通常物件サンプル）の画像を 512px JPEG 圧縮して専用 GCS バケット（`realestate-property-images-sumifu-prod`）へ保存・`PropertyImage` 登録する日次バッチを実行する。

- **実行時刻目安**: 毎日 `07:00 JST`（`07:40 JST` の Google Cloud `stage2_image_batch_job` へ連携）
- **対象会社（`--site-scope local` / 計 10 社）**: `kenbiya`, `athome`, `homes`, `smtrc`, `keikyu`, `reguide`, `ietan`, `haseko`, `adcast`, `toho`
- **補足**: クラウド可能サイトの画像取得および Gemini 無料枠優先＋Batch API 50% OFF 解析は Cloud Scheduler 側で自動実行されるため、本スキルはローカル必須サイトの画像取得のみを担当する。

---

## 絶対遵守ルール
1. **サブエージェント禁止**: `invoke_subagent` / `define_subagent` はいかなる場合も絶対に使用せず、メインエージェント自身が直接実行すること。
2. **ホスト Python・完全ヘッドレス・Pure-Python 疎通確認**: `.env` の `EXECUTION_ENV=host` / `PYTHON_PATH` を使用し、`gcloud` CLI に依存せず Pure-Python で ProxySQL / IAP トンネル（`127.0.0.1:6033`、`SELECT 1`）の疎通を確認すること。
3. **Windows PowerShell 5.1 ログリダイレクト厳守**: `cmd /c "... > logfile.log 2>&1"` を使用し、`Tee-Object` や `*>` リダイレクトは使用しない。
4. **他セッション保護・フェイルクローズ絶対厳守**: 他のローカル／Cloud Run ジョブ・アクティブトラフィック・外部 DB 接続が稼働しているときは、いかなる理由があっても ProxySQL（`proxysql-instance-prod`）を停止しないこと。`--skip-traffic-check` や強制停止オプションは全面禁止。

---

## Step 1: 最新 master 反映と衝突確認
1. `git fetch origin master && git merge --ff-only origin/master` を実行して最新 `master` を同期する。
2. 他のローカルクローラー（`daily-kenbiya-crawl` / `run_all_crawlers.py` 等）との二重起動・ProxySQL 衝突がないこと、および Pure-Python で `127.0.0.1:6033`（`SELECT 1`）が通ることを確認する。

---

## Step 2: ローカル必須サイト画像取得バッチ実行
`cmd /c "... > logs/runs/<YYYYMMDD>/local_stage2_image_fetch.log 2>&1"` で実行する：
```cmd
set PYTHONPATH=src/crawler&& set PYTHONIOENCODING=utf-8&& set STORAGE_BACKEND=gcs&& set STORAGE_BUCKET=realestate-artifacts-sumifu-prod&& set IMAGE_STORAGE_BUCKET=realestate-property-images-sumifu-prod&& python -u src/crawler/scripts/ops/fetch_stage2_property_images.py --site-scope local --use-queue --limit 300 --normal-sample-limit 30 --max-images-per-property 10 --max-side 512 > logs/runs/<YYYYMMDD>/local_stage2_image_fetch.log 2>&1
```
- `athome` / `homes` / `smtrc` は `CACHE_ONLY_IMAGE_FETCH_COMPANIES` に従い、`PropertyImageSource` キャッシュ優先（未登録時は `awaiting_cache` として `pending` 維持）。
- `kenbiya` は `KenbiyaParserBase._getContent()` を共用し、終了時に `close_shared_cffi_sessions()` が呼ばれる。

---

## Step 3: 完了後のエラー分析・実対処（報告だけで終了しないこと）
ログ上で対象物件の取得失敗・HTTP `403`/`429`/`503`/タイムアウト・ボット認証画面検知（`bot_challenge_detected`）・`404`/`410` 多発・パーサー例外が発生していた場合は、**報告だけで終了せず原因を切り分けて対処まで完遂する。**

- **A. 一時的 429/503・タイムアウト・ボット認証**:
  - 該当 URL / ドメインへ軽量プローブを行い、復旧済みか WAF/Cookie 問題かを判定する。
  - 復旧済みであれば、該当会社のみ低並列（少量 `--limit` 等）で再実行して画像取得・GCS 保存を確認する。
- **B. コード・画像 URL 抽出・`PropertyImageSource` ルーティング・GCS 保存・DB 接続不具合**:
  - 独立 Worktree（`.worktrees/<branch-name>`）上で仕様書・回帰単体テスト・最小修正を実施し、`pytest`・`src/crawler/tests/unit/test_architecture_harness.py`・`ruff check` 合格を確認する。
  - コミット・プッシュ・PR 作成・`master` ➔ `production` マージまで完了させた上で、該当物件を再実行して解消を確認する。
- **C. 外部要因のみで即時解消不可能なもの**:
  - 一次証跡（HTTP ステータス・`image_fetch_status`・確認時刻）と次回バッチ再処理対象件数を明記する。

---

## Step 4: ProxySQL フェイルクローズ安全停止検証・完了報告
1. 残存プロセスが 0 件であることを確認する。
2. バイパスオプションなしで安全停止チェックを実行する：
   ```cmd
   set PYTHONPATH=src/crawler&& python src/crawler/scripts/ensure_resources_stopped.py --instance-name=proxysql-instance-prod --zone=asia-northeast1-a
   set PYTHONPATH=src/crawler&& python src/crawler/scripts/ops/check_proxysql_status.py --check-safety
   ```
   - 他セッション・Cloud Run ジョブ稼働時は停止せず `RUNNING` 維持（`skipped_reason`）を報告する。
3. **対象物件数・GCS 保存画像枚数・`no_images`/`delisted`/`awaiting_cache`/`fetch_failed` 件数・実施した修正/PR・ProxySQL 判定結果**を簡潔に報告して終了する。
