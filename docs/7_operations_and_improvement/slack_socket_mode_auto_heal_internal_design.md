# Slack Socket Mode 中継による Antigravity 自律修復トリガー機構 内部設計書

## 1. モジュールおよびクラス設計

### 1.1 `package.utils.slack_agent.py`
関数の追加および `handle_event_internal` のリファクタリングを行う。

```python
AUTO_HEAL_TAG = "[AUTO_HEAL_REQ]"
SELF_AGENT_MARKERS = [
    "Antigravity Agent 本体を起動中",
    "Antigravity Agent 実行完了",
    "Antigravity Agent タスク完了",
    "Antigravity Agent 実行中",
]

def is_self_agent_message(text: str) -> bool:
    """メッセージが Antigravity エージェント自身の自動応答・進捗表示かどうかを判定"""
    return any(marker in text for marker in SELF_AGENT_MARKERS)

def should_process_slack_event(event: dict, allowed_users: set[str]) -> tuple[bool, str]:
    """
    イベントを処理すべきか検証し、(is_valid, extracted_instruction) を返却する。
    
    1. text が空の場合は (False, "")
    2. is_self_agent_message(text) が真の場合は (False, "")  # 自己ループ防止
    3. AUTO_HEAL_TAG in text の場合:
       - Bot発信であっても自動修復トリガーとして受諾 -> (True, "/auto-heal")
    4. event.get("bot_id") が存在する場合:
       - タグなしBotメッセージは破棄 -> (False, "")
    5. 人間ユーザーの場合:
       - user_id in allowed_users の場合のみ -> (True, text)
       - それ以外は認可エラー通知 -> (False, "")
    """
```

### 1.2 `src/crawler/scripts/node/slack_agent_host.js`
Node.js 側も同様の判定関数を実装：

```javascript
const AUTO_HEAL_TAG = '[AUTO_HEAL_REQ]';
const SELF_AGENT_MARKERS = [
  'Antigravity Agent 本体を起動中',
  'Antigravity Agent 実行完了',
  'Antigravity Agent タスク完了',
  'Antigravity Agent 実行中'
];

function isSelfAgentMessage(text) {
  return SELF_AGENT_MARKERS.some(marker => text.includes(marker));
}

function shouldProcessEvent(event, allowedUsers) {
  const text = (event.text || '').trim();
  if (!text) return { valid: false, instruction: '' };
  if (isSelfAgentMessage(text)) return { valid: false, instruction: '' };

  if (text.includes(AUTO_HEAL_TAG)) {
    return { valid: true, instruction: '/auto-heal', isAutoHeal: true };
  }

  if (event.bot_id) {
    return { valid: false, instruction: '' };
  }

  const userId = event.user;
  if (!userId || (allowedUsers.size > 0 && !allowedUsers.has(userId))) {
    return { valid: false, instruction: '', unauthorized: true };
  }

  return { valid: true, instruction: text, isAutoHeal: false };
}
```

### 1.3 `src/crawler/scripts/debug_tools/auto_heal_parsers.py`
`scan_anomalies_and_generate_instructions()` において、検知したエラーをグループ化・発生回数で集計し、Top-50 を優先抽出するロジックを実装：

```python
def aggregate_and_sort_targets(raw_targets: list[dict], max_targets: int = 50) -> list[dict]:
    """
    検知された異常物件リストを (company, property_type, reason_prefix) 単位で集計し、
    発生件数（頻度）が多い順にソートして上位最大 max_targets 件（デフォルト50件）を返却する。
    """
    ...
```

`notify_auto_heal_request()` も Top-50 に基づくサマリーを発報：

```python
def notify_auto_heal_request(heal_targets: list[dict]):
    """異常物件検知時に Slack dev チャンネルへ [AUTO_HEAL_REQ] メッセージを送信"""
    if not heal_targets:
        return
        
    from package.utils.slack import send_dev_report
    import asyncio
    
    target_summary = "\n".join([
        f"- {t['company']} ({t['property_type']}) [{t.get('frequency', 1)}件]: {t['reason']} (URL: {t['url']})"
        for t in heal_targets[:5]
    ])
    if len(heal_targets) > 5:
        target_summary += f"\n... 他 {len(heal_targets) - 5} 件 (最大10件を優先修復対象に選定)"
        
    msg = (
        f"🚨 **[AUTO_HEAL_REQ] クローラー自己修復リクエスト**\n"
        f"クローリング・データ検証においてパース異常・データ不整合が検知されました。\n\n"
        f"**検知件数**: {len(heal_targets)} 件 (頻度順 Top 10)\n"
        f"**対象概要**:\n{target_summary}\n\n"
        f"/auto-heal"
    )
    try:
        asyncio.run(send_dev_report(msg))
        logging.info("Successfully sent [AUTO_HEAL_REQ] to Slack dev channel.")
    except Exception as e:
        logging.warning(f"Failed to send auto-heal Slack notification: {e}")
```

## 2. 単体テスト設計 (`test_slack_agent.py`)

以下のテストケースを追加：
1. `test_should_process_slack_event_auto_heal_tag_from_bot`:
   - `bot_id="B123"`, `text="🚨 [AUTO_HEAL_REQ] ... /auto-heal"` ➔ `(True, "/auto-heal")` を検証。
2. `test_should_process_slack_event_normal_bot_rejected`:
   - `bot_id="B123"`, `text="一般的なBot発言"` ➔ `(False, "")` を検証。
3. `test_should_process_slack_event_self_agent_markers_rejected`:
   - `bot_id="B123"`, `text="[AUTO_HEAL_REQ] Antigravity Agent 本体を起動中..."` ➔ `(False, "")` を検証。
4. `test_should_process_slack_event_allowed_user`:
   - `user="U12345"`, `text="修正して"` ➔ `(True, "修正して")` を検証。
5. `test_should_process_slack_event_unauthorized_user`:
   - `user="UNAUTHORIZED"`, `text="修正して"` ➔ `(False, "")` を検証。

## 3. 自己修復完了報告プロトコル仕様
自己修復および後続テスト検証が完了した際、エージェントは報告事項として以下の3項目を明示する：
1. **問題事象**: 発生エラー、対象サイト、物件種別、対象URL、件数、原因
2. **修正内容**: 変更対象ファイル、差分概要
3. **修正後の動作確認結果**: 実行したテストコマンド、全件成功（Pass）の事実

---

## 4. 閉ループ自律治癒（Closed-Loop Self-Healing）拡張内部設計 (Issue #1410)

### 4.1 `SiteRegistry` 統合モデル解決 (`package.site_registry`)
- `SiteRegistry.get_all_property_model_entries(skip_portals=False, skip_uncrawled=False)`: 全登録サイトの `(model_cls, company, canonical_property_type)` を動的解決し、`validate_data.py` の7社ハードコードを廃止する。
- `SiteRegistry.resolve_model_class(company, property_type)`: `invest_kodate` / `investment_kodate` / `investmentkodate` や `apartment` / `invest_apartment` / `investment` 等の全種別エイリアスを吸収し、全30社以上のモデルクラスを返す。
- `SiteRegistry.detect_company_from_model(model_or_item)`: 中堅仲介・収益ポータルを含む全登録会社のプレフィックス判定を提供する。

### 4.2 GCS 修復指示書ブリッジ (`auto_heal_parsers.py` & `monitor_error_pages.py`)
- `auto_heal_parsers.py`:
  - `property_id == 0`（初回 `ParserFailureException` により物件テーブル未作成のレコード）も `PropertyEvaluation` の `property_url` と `data_quality_issue` から修復ターゲットへ抽出する。
  - 抽出された異常レコードの `heal_status` を `"heal_requested"` に更新する。
  - `should_sync_storage_cache()` が真の環境では `auto_heal/latest_instruction.json` および `auto_heal/history/<YYYY-MM-DD>/auto_heal_instruction.json` へ JSON を自動アップロードし、ローカル実行時は `--pull-from-gcs` で取得可能とする。
- `monitor_error_pages.py`:
  - Linux `find` コマンド依存を廃止し、標準 `pathlib` による `docs/error_pages` ＋ `logs/runs/*/error_pages` 走査と GCS `runs/<date>/error_pages/` メタ走査を統合する。

### 4.3 自動再クローリング・状態遷移統合 (`data_validator.py`, `recrawl_anomalies.py`, `run_ml_pipeline.py`)
- `apply_integrity_transition`: 異常時は `is_slack_notified` を変更せず予測価格のみ無効化して `heal_status="detected"`・`failed_git_sha=get_current_git_sha()` を記録。再クロール正常化時は `heal_status="recrawled_pending_ml"` へ遷移。
- `recrawl_anomalies.py`:
  - `F("id") % task_count` による均等タスク分散、デフォルトでの `needs_parser_fix | needs_recrawl` 抽出、`--skip-same-sha` による同一SHA再試行抑止、3世代以上の異なるSHAでの連続バリデーション失敗時の `source_data_invalid` 隔離、および種別変更時の旧テーブル残骸削除を実行する。
- `run_ml_pipeline.py`:
  - Step 1.2 で `recrawl_anomalies.py --include-needs-recrawl --skip-same-sha` を自動実行し、Step 1.5 `validate_data.py` の失敗時も `failed_steps` を引き継いで `auto_heal_parsers.py` を確実に実行する。

---

## 5. GitHub Issue ドリブン × Antigravity Scheduled Automation 内部設計 (Issue #1412)

### 5.1 全体タイムラインと責務分離
1. **05:10 JST（Cloud Run `realestate-ml-pipeline-prod`）**:
   - `auto_heal_parsers.py` が異常スキャンを実行し、GCS `auto_heal/latest_instruction.json` を更新する。
   - **ゼロ件時の Stale 防止**: 異常物件・失敗ステップが 0 件の場合も、ローカル `Temp/auto_heal_instruction.json` 削除に加えて、`total_anomalies_detected: 0`, `targets: []`, `failed_pipeline_steps: []` のクリーン JSON を GCS `auto_heal/latest_instruction.json` へアップロードする。
   - **`source_data_invalid` 除外**: `heal_status == "source_data_invalid"` または `[source_data_invalid]` 理由を持つレコードはパーサーバグではないため修復対象から除外する。
2. **06:15 JST（GitHub Actions `.github/workflows/sync-auto-heal-issues.yml`）**:
   - GCP Workload Identity Federation（`GCP_WORKLOAD_IDENTITY_PROVIDER`）と標準 `GITHUB_TOKEN` を用いて [`sync_auto_heal_issues.py`](../../src/crawler/scripts/ops/sync_auto_heal_issues.py) `--pull-from-gcs` を実行する（LLM API 呼び出しゼロ）。
   - `(company, property_type)` ごとに決定論的マーカー `<!-- auto-heal-key:<company>:<property_type> -->` で OPEN Issue を照合：
     - **未起票**: ラベル `auto-heal`・試行カウンタ `<!-- auto-heal-attempts:0 -->`・`ci_governance_gate.py` 準拠の受入基準チェックボックス付きで新規 Issue を作成。
     - **既存 `auto-heal` OPEN**: 同一 `generated_at` での重複コメントを抑止（`<!-- auto-heal-sync-ts:<generated_at> -->`）しつつ最新サンプルURLを追記。
     - **既存 `auto-heal:needs-human` OPEN**: サーキットブレーカー作動中として `auto-heal` ラベル再付与を行わない。
     - **解決済み自動クローズ**: 最新指示書で当該キーの異常が消滅しており、紐づく OPEN PR が存在しない `auto-heal` Issue を自動クローズする。
3. **07:00 JST（Antigravity Scheduled Automation: `issue-driven-auto-heal`）**:
   - 個人の Antigravity 定額トークン枠上で毎日 07:00 JST に起動し、最初に `python src/crawler/scripts/ops/sync_auto_heal_issues.py --list-actionable` を実行する。
   - `count == 0` の場合は 1 コマンドで即時終了する。
   - **全件バッチ一括処理原則**: 対象 Issue が複数存在する場合、1件ずつ個別に PR/デプロイ待機せず、未解決の全アクション可能 Issue を 1 つのバッチブランチ（Worktree）にまとめて一括調査・修正・検証し、1 つの PR で一括して解消する。
   - 各対象 Issue `#N` に対し `--record-attempt N` で試行回数を記録（上限2回超過時は自動で `auto-heal:needs-human` へ昇格してバッチから除外）し、`.worktrees/fix-auto-heal-batch-<timestamp>` で SDD 更新 ➔ TDD テスト追加 ➔ パーサー/セレクタ最小修正 ➔ `pytest` & `test_architecture_harness.py` & `check_local_sonar.py --diff` 合格後に対象全 Issue に対し `--mark-criteria-done N` を実行する。
   - **完了定義の明言（Production デプロイ完遂義務）**: 指示書（`action_required`）、GitHub Issue 本文、および Scheduled Automation プロンプトのすべてにおいて、**「各自動修復のゴールは `production` ブランチへのマージと本番デプロイ完了である（PR作成や `master` マージのみで終了してはならない）」** ことを明言し、エージェント自身が Stage 1（`master` マージ）➔ Stage 2（`production` リリースPRマージ）➔ `Deploy Production` 成功確認まで一貫して見届けてから完了とする。
4. **CI 合格 ➔ `master` ➔ `production` 自動昇格 ➔ 即時再クロール**:
   - `auto-release-pr.yml` と `deploy-production.yml` により本番デプロイおよび `realestate-recrawl-anomalies-pipeline-prod` が即時起動し、データ修復まで無人で完結する。

### 5.2 未抽出・必須項目欠損レコードの取りこぼし防止仕様 (Issue #1951)
- **問題背景**: `validate_data.py` および `tag_property_integrity()` は必須項目欠損（交通アクセス所要時間未抽出・建物面積未抽出等）や価格異常を検知した際に `apply_integrity_transition()` で `needs_parser_fix=True` と `last_detail_fetched_at=now` を記録するが、`analyzed_at`（ML画像解析日時）は更新しない（新規レコードでは `None` のまま）。従来、`auto_heal_parsers.py` が `analyzed_at__gte=three_days_ago` のみで絞り込んでいたため、値が未抽出の `needs_parser_fix=True` レコードがオートヒール対象から漏れていた。
- **抽出条件の拡張**: `auto_heal_parsers.py` の `scan_anomalies_and_generate_instructions()` は、以下の複合条件で直近3日以内の異常レコードを抽出する（3日以上前のゾンビレコード除外は維持）：
  - `needs_parser_fix=True, is_published=True` かつ `Q(analyzed_at__gte=three_days_ago) | Q(last_detail_fetched_at__gte=three_days_ago)`
  - `_build_target_from_eval_anomaly()` の `detected_at` は `ev.analyzed_at or ev.last_detail_fetched_at` からフォーマットする。
- **Step 1.5 直後の Issue 同期**: `run_ml_pipeline.py` は Step 1.5 (`auto_heal_parsers.py`) 完了直後にも `sync_auto_heal_issues.py --pull-from-gcs` をベストエフォートで実行し、後続の ML 学習・推論ステップでタイムアウト等が発生した場合でも検知済み異常が確実に GitHub Issue 化されるようにする。




