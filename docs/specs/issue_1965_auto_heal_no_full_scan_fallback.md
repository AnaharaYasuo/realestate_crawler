# Issue #1965: `auto_heal_parsers.py` 全公開物件フォールバック廃止および ML パイプライン Step 1.5 タイムアウト保護

## 背景・原因
- 2026-12-01 の `realestate-ml-pipeline-prod` 実行 (`lb8xs`) において、`Step 1.5/5: Auto-Heal Instruction Generation for AI Agent` (`auto_heal_parsers.py`) が約 2 時間ハングし、後続の Step 3/5（バルクML評価）および Step 4/5（割安物件Slack通知）に到達できず 3 時間タイムアウトで失敗した。
- 根本原因は `scan_anomalies_and_generate_instructions()` 内の以下フォールバック処理にある：
  - `needs_parser_fix=True` かつ直近3日間のレコードが 0 件のとき、`PropertyEvaluation.objects.filter(recent_q, is_published=True)` にフォールバックし、直近3日間の全公開物件（約 20,000 件超）に対して 1 件ずつ同期 N+1 DB クエリ＋バリデーションを実行していた。
- また、`run_ml_pipeline.py` の `run_command()` にタイムアウト指定がなく、Step 1.5/5 の遅延・ハングが最重要ステップである Step 4/5（割安物件Slack通知）を直接ブロックする構造になっていた。

## 仕様
1. **`auto_heal_parsers.py`**:
   - `needs_parser_fix=True` が 0 件のときの全公開物件へのフォールバッククエリを廃止する。
   - `heal_status="source_data_invalid"` はクエリ段階で `.exclude(heal_status="source_data_invalid")` により除外する。
2. **`run_ml_pipeline.py`**:
   - `run_command(cmd, desc, timeout_sec=None)` にオプションの `timeout_sec` を追加し、超過時はサブプロセスを強制終了して `RuntimeError` を送出する。
   - `_run_self_healing_recrawl_and_validation()` の Step 1.5/5 (`auto_heal_parsers.py`) に `timeout_sec=600` を設定し、失敗・タイムアウト時は警告ログを出力して後続ステップ（ML推論・割安物件通知）を継続する。
