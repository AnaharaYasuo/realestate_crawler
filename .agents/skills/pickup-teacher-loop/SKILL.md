---
name: pickup-teacher-loop
description: Google スプレッドシート（EstateScope_Pickup_Teacher_Loop / review_queue）にブラウザ版 Gemini（real-estate-teacher-appraiser）が記入した教師フィードバックを定期的または手動で参照し、査定・ピックアップの不正確さの根本原因を特定してプログラム修正・回帰検証・productionマージ・シート状態更新（PATCHED / rule_changelog）まで自律完遂するためのスキルです。
---

# ピックアップ教師フィードバック自律改善 (Pickup Teacher Loop) スキル

本スキルは、ブラウザ版 Gemini 側スキル（`real-estate-teacher-appraiser`）が Google スプレッドシートへ記入した査定フィードバックを教師信号（Teacher Signal）として参照し、査定・ピックアップロジックの不正確さをインクリメンタルに根本修正するための実行プロトコルです。

---

## 対象スプレッドシート（SSOT）

- **スプレッドシート名**: `EstateScope_Pickup_Teacher_Loop`
- **Spreadsheet ID**: `1vxQ97IuvXC6u0dDyqrjnA9-UQuxphNvm8q99iwQFxhM`
- **URL**: `https://docs.google.com/spreadsheets/d/1vxQ97IuvXC6u0dDyqrjnA9-UQuxphNvm8q99iwQFxhM/edit`
- **対象タブ**:
  - `review_queue`: 自動出力（A〜Q列）＋教師入力（R〜Y列）
  - `summary_kpi`: 合格率・原因レイヤー構成比の自動集計
  - `rule_changelog`: 改善パッチ履歴と合格率推移

---

## 実行原則（トークン節約・根本原因優先・安全運用）

1. **未処理 0 件時の即終了（Zero-Work Fast Exit）**:
   - `review_queue` から `teacher_verdict` 非空 かつ `sync_status == PENDING` の行を取得し、**0 件であれば追加調査やファイル編集を行わず即座に完了報告して終了する**（定期実行時のトークン消費最小化）。
2. **根本原因優先・対症療法禁止原則 (Root-Cause First)**:
   - 特定の物件 URL をハードコードで除外するような対症療法を禁止する。
   - 必ず `failure_layer`（`PARSER` / `FILTER` / `ML_OVERESTIMATE` / `QUALITATIVE_RISK`）と `reason_tags`・`teacher_summary`・`suggested_rule` に基づき、上流の共通ロジック（パーサー・フィルタ設定・特徴量/重み・AIプロンプト）を修正する。
3. **メインエージェント直接実行（サブエージェント使用禁止）**:
   - グローバルルールに従い、`invoke_subagent` / `define_subagent` はいかなる場合も使用しない。
4. **常時 Worktree ＋ SDD × TDD ＋ Production Done**:
   - 必ず GitHub Issue 起票（Acceptance Criteria チェックボックス付き）→ `.worktrees/fix-teacher-loop-<YYYYMMDD>` 作成 → 仕様書同期 → テスト追加 → 最小実装 → `pytest` / `test_architecture_harness.py` / `ruff check` 全通過 → `master` マージ → `production` マージまで完遂する。

---

## 実行ステップ

### Step 1: スプレッドシートから未処理フィードバックを取得・集計
1. `gsheets readonly export 1vxQ97IuvXC6u0dDyqrjnA9-UQuxphNvm8q99iwQFxhM <tmp_csv> --format csv --sheet review_queue` で最新シートを取得する。
2. `python src/crawler/scripts/ops/import_teacher_feedback.py --input <tmp_csv> --report-json <tmp_json>`（本番 DB 接続時は `--save-db` を併用し、`PickupTeacherFeedback` テーブルへ永続化して次回 ML 再学習・価格補正ループへ自動反映する）を実行し、未処理行（`teacher_verdict` 非空かつ `sync_status == PENDING`）の件数・合格率・`failure_layer` 構成比・頻出 `reason_tags`・`suggested_rule` を確認する。
3. **未処理行が 0 件の場合**: 「新規の未処理教師フィードバックは 0 件でした」と報告して即終了する。

### Step 2: 原因レイヤー別の根本原因調査と修正バッチ設計
未処理行の `failure_layer` のうち件数・影響度が最も大きいレイヤー（複数可、1 サイクル 1〜3 テーマに絞って安全にインクリメンタル修正）を対象に、以下の対応箇所を `codegraph_explore` で特定する：

| `failure_layer` | 主な修正先ファイル | 修正アプローチ |
| :--- | :--- | :--- |
| `PARSER` | `src/crawler/package/parser/`, `src/crawler/package/ml/report_generator.py`（テキスト抽出正規表現） | 借地権・再建築不可・狭小接道・擁壁・戸数/面積誤り等の抽出漏れを元HTML仕様に沿って修正 |
| `FILTER` | `src/crawler/package/ml/recommendation_filter_config.py`, `src/crawler/package/ml/site_pickup_selector.py`, `src/crawler/scripts/ops/send_recommendations.py` | 徒歩分数・乗降客数・築年・管理費・戸数・エリア需要等の共通/カテゴリ別ガードを強化 |
| `ML_OVERESTIMATE` | `src/crawler/package/ml/training/daily_feedback.py`, `src/crawler/package/ml/features/`, `src/crawler/package/ml/inference/` | `teacher_fair_price_man` との乖離分析に基づき、過大評価パターンの特徴量・異常値ガード・残差/ペナルティ補正を改善 |
| `QUALITATIVE_RISK` | `src/crawler/package/ml/report_generator.py` | プロンプトの棄却条件強化、または教師が `REJECT` した代表事例を Few-Shot / チェック項目として反映 |

### Step 3: 独立 Worktree での SDD × TDD 修正 ＆ Golden Set 回帰検証
1. GitHub Issue を起票する（Acceptance Criteria チェックボックス必須）。
2. `.worktrees/fix-teacher-loop-<YYYYMMDD>` を `origin/master` から作成する。
3. 関連仕様書（`docs/4_valuation_and_ml/` 等）を更新し、今回対象とした教師 NG 事例（`REJECT` / `PASS`）が正しく除外・減点され、かつ既存の教師合格事例（`BUY` / `WATCH`）が誤って弾かれないことを検証する回帰テストを追加する。
4. 最小実装を行い、`pytest`（新規テスト＋関連テスト＋`test_architecture_harness.py`）および `ruff check` がすべてパスすることを確認する。

### Step 4: `master` ➔ `production` マージ完遂
1. Worktree でコミット・プッシュし、`master` 向け PR を作成する（本文に `Closes #<Issue番号>`）。
2. 全 CI（SonarCloud / CodeQL / Semgrep / Trivy / Unit & ML Tests / Mutation Tests）の合格を確認して `master` へ squash マージする。
3. `master` ➔ `production` リリース PR の `Production PR Gate` 通過を確認し、`production` へマージ完了する。
4. Worktree を削除する。

### Step 5: スプレッドシートへの結果書き戻し ＆ 次回補充
1. 今回処理・修正反映した行の `sync_status`（Y列）を `gsheets mutate batch` で `PATCHED`（集計のみ・修正見送り行は `IMPORTED`）へ更新する。
2. `rule_changelog` タブに、実施日・Issue/PR番号・対象レイヤー・修正内容・対象タグ・変更前後の合格率を 1 行追記する。
3. （任意・本番 DB 接続時）修正後のロジックで新たにピックアップされた未評価物件があれば `export_pickups_to_sheet.py` ＋ `gsheets mutate batch` で `review_queue` へ補充する。

### Step 6: 完了報告プロトコル
完了時は必ず以下を簡潔に報告する：
1. **処理した教師フィードバック件数と KPI**（合格率・上位 NG タグ・`failure_layer` 内訳）
2. **実施した根本修正と PR / `production` マージ証跡**
3. **Golden Set 回帰検証結果およびスプシ更新結果**
