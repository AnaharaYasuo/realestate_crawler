---
name: pickup-teacher-loop
description: Google スプレッドシート（EstateScope_Pickup_Teacher_Loop / review_queue および residual_clusters）を参照し、意味的ズレベクトル（TreeSHAP 12軸 × Gemini 差分埋め込み）と残差エネルギー推移を起点に査定・予測・ピックアップの不正確さを根本修正・検証・productionマージ・シート再同期まで自律完遂するためのスキルです。
---
# ピックアップ教師フィードバック自律改善 (Pickup Teacher Loop v2) スキル

本スキルは、ブラウザ版 Gemini 側（`real-estate-teacher-appraiser` v2）が Google スプレッドシートへ記入した教師評価と、最新モデル再評価から生成された **意味的ズレベクトル（$\vec{\Delta}_i = (\vec{\Delta}_{\text{axis}}, \vec{\Delta}_{\text{sem}})$）** を起点に、査定・ピックアップロジックをインクリメンタルに根本修正するための実行プロトコルです。

---

## 対象スプレッドシート（SSOT）

- **スプレッドシート名**: `EstateScope_Pickup_Teacher_Loop`
- **Spreadsheet ID**: `1vxQ97IuvXC6u0dDyqrjnA9-UQuxphNvm8q99iwQFxhM`
- **URL**: `https://docs.google.com/spreadsheets/d/1vxQ97IuvXC6u0dDyqrjnA9-UQuxphNvm8q99iwQFxhM/edit`
- **対象タブ**:
  - `review_queue`: 自動出力（A〜Q列）＋教師入力（R〜Y列・編集保護）＋システム診断（Z〜AA列）＋最新再評価＆意味的ズレベクトル同期（AB〜AG列）
  - `residual_clusters`: 12 ドメイン意味軸の前回比推移（`IMPROVED` / `REGRESSED` / `STABLE`）＋自動発見された残差クラスタ（残差エネルギー $\sum |r_i|$ 降順）
  - `summary_kpi`: 合格率・3 レーン別構成比・最新モデル残差サマリー
  - `rule_changelog`: 改善パッチ履歴と合格率・残差エネルギー推移

---

## 実行原則（トークン節約・意味解釈優先・安全運用）

1. **未処理 0 件かつ残差悪化なし時の即終了（Zero-Work Fast Exit）**:
   - `review_queue` から `teacher_verdict` 非空かつ `sync_status == PENDING` の行を取得し、**未処理 0 件かつ `residual_clusters` に未解決の `REGRESSED` 悪化軸がない場合は追加調査や編集を行わず即完了報告して終了する**。
2. **意味的ズレベクトル起点・盲目的数値補正の禁止**:
   - 単なる数値残差や 4 層 `failure_layer` 件数だけで優先順位を決めず、**`residual_clusters` タブ（残差エネルギー $\sum |r_i|$ と支配的意味軸 $\vec{\Delta}_{\text{axis}}$、代表物件の複合 `reason_tags` / `teacher_summary`）** を起点に原因を解釈する。
   - 特定物件 URL のハードコード除外や、`input_integrity`（パース不良）・未解析 `visual_condition`（画像不足）を ML の数値係数・重みで押し潰す対症療法を禁止する。
3. **メインエージェント直接実行（サブエージェント使用禁止）**:
   - グローバルルールに従い、`invoke_subagent` / `define_subagent` はいかなる場合も使用しない。
4. **常時 Worktree ＋ SDD × TDD ＋ Production Done**:
   - GitHub Issue 起票（AC チェックボックス付き）→ `.worktrees/fix-teacher-loop-<YYYYMMDD>` → 仕様書同期 → テスト追加 → 最小実装 → `pytest` / `test_architecture_harness.py` / `ruff check` / `check_local_sonar.py --file` → `master` → `production` マージまで完遂する。

---

## 実行ステップ

### Step 1: 教師フィードバック取得 ＋ 最新ズレベクトル＆クラスタ同期
1. `gsheets readonly export 1vxQ97IuvXC6u0dDyqrjnA9-UQuxphNvm8q99iwQFxhM <tmp_csv> --format csv --sheet review_queue` で最新シートを取得する。
2. 本番 DB 接続時は以下を順次実行する（`R〜AA` 列は絶対に上書きしない）：
   - `python src/crawler/scripts/ops/import_teacher_feedback.py --sheet-id 1vxQ97IuvXC6u0dDyqrjnA9-UQuxphNvm8q99iwQFxhM --save-db --include-imported`
   - `python src/crawler/scripts/ops/sync_teacher_residual_vectors.py --sheet-id 1vxQ97IuvXC6u0dDyqrjnA9-UQuxphNvm8q99iwQFxhM --sync-sheet --upload-gcs`
3. `residual_clusters` タブ（または `ml_models/teacher_residual_vectors.joblib`）と未処理レポート JSON を確認し、**残差エネルギー上位クラスタ Top-3** と **`REGRESSED` している意味軸** を特定する。
4. 未処理 `PENDING` 行が 0 件かつ新規の顕著な `REGRESSED` 軸がなければ完了報告して即終了する。

### Step 2: 支配的意味軸・クラスタ別の根本原因調査
上位クラスタの支配的意味軸（$\vec{\Delta}_{\text{axis}}$）と複合 `reason_tags`・`teacher_summary`・`suggested_rule` に基づき、本来の責務レイヤーを `codegraph_explore` で特定する：

| 支配的意味軸（例） | 主な修正先 | 根本アプローチ |
| :--- | :--- | :--- |
| `input_integrity` / `legal_rights` / `station_access`（誤抽出） | `src/crawler/package/parser/`, `features/parsers.py` | 借地・再建築不可・バス便・面積/戸数誤り等を元 HTML 仕様に沿って修正（ML 補正からは連続クリーン重みで自動減衰済み） |
| `structure_units` / `fixed_cost_hoa` / `macro_demand` / `scale_area` | `src/crawler/package/ml/features/`, `training/` | 特徴量追加・セグメント分離（テラスハウス分離・固定費比率・人口動態交差項等） |
| `visual_condition` / `land_shape_hazard` | `fetch_stage2_property_images.py`, `image_features.py`, `report_generator.py` | Stage 2 画像解析対象への優先投入、画像特徴量配線、失敗事例 Few-Shot 注入 |
| `age_earthquake` / `yield_cashflow`（フィルタ基準） | `pickup_quality_guard.py`, `recommendation_filter_config.py`, `dcf_valuation.py` | 旧耐震・実質利回り・流動性・融資期間ガードの精緻化 |
| `location_anchor`（純粋な水準ドリフト） | `training/daily_feedback.py`, `training/pipeline.py` | 生 OOF 予測 × 教師妥当価格（時間減衰・連続クリーン重み付き）で非振動キャリブレーション |

### Step 3: 独立 Worktree での SDD × TDD 修正 ＆ 回帰検証
1. GitHub Issue を起票し（Acceptance Criteria チェックボックス必須）、`.worktrees/fix-teacher-loop-<YYYYMMDD>` を `origin/master` から作成する。
2. 仕様書（`docs/4_valuation_and_ml/` 等）を更新し、対象クラスタの NG 事例（`REJECT`/`PASS`）が改善・遮断されつつ `BUY`/`WATCH`（3/3 保持）が誤遮断されない回帰テストを追加する。
3. 最小実装を行い、`pytest`・`test_architecture_harness.py`・`ruff check`・`check_local_sonar.py --file` を全件パスさせる。

### Step 4: `master` ➔ `production` マージ完遂
1. PR 作成前に Issue の全 AC を `- [x]` に更新し、`Closes #<Issue>` 付き PR を作成・CI 全通過確認後に `master` へ squash マージする。
2. `Auto Release PR`（`master` ➔ `production`）のチェック通過後マージし、`Deploy Production` の `success` まで監視する。
3. ワークツリーを削除する。

### Step 5: 修正後のズレベクトル再評価（縮小＆副作用検証）＆ シート書き戻し
1. `sync_teacher_residual_vectors.py --sheet-id 1vxQ97IuvXC6u0dDyqrjnA9-UQuxphNvm8q99iwQFxhM --sync-sheet --upload-gcs` を再実行し、**狙ったクラスタ・意味軸の残差エネルギーが縮小し、他軸に `REGRESSED`（副作用）が出ていないこと**を確認する。
2. 処理済み行の `sync_status`（Y 列）を `PATCHED`（集計のみは `IMPORTED`）へ更新し、`rule_changelog` タブに実施日・Issue/PR・対象軸/クラスタ・改善前後指標を 1 行追記する。
3. 必要に応じて `export_pickups_to_sheet.py`（3 レーン分離）で未評価候補を補充する。

### Step 6: 完了報告プロトコル
1. 処理件数・3 レーン別 KPI・上位クラスタの残差エネルギー Before/After（縮小幅と他軸副作用有無）
2. 実施した根本修正と PR / `production` マージ・`Deploy Production` 証跡
3. スプレッドシート（`review_queue` `AB〜AG` / `residual_clusters` / `rule_changelog`）および GCS 更新結果
