# プロジェクト憲法・行動原則 (AGENTS.md)

本ドキュメントは、プロジェクト全体の開発・運用・意思決定における最上位プリンシプル（憲法）です。すべてのエージェントおよび開発者は、いかなる作業においても本プリンシプルを最優先で遵守しなければなりません。

---

## 1. ドキュメント体系ピラミッド ＆ 3層エンジニアリング・ハーネス

本プロジェクトのルール・設計・手順は、以下の4層ピラミッド構造と **Antigravity 3層エンジニアリング・ハーネス** により常時機械的に強制されます。

```
                     ▲
                    / \          【Layer 1: 最上位プリンシプル & 階層別AGENTS.md】
                   / L1\         .agents/AGENTS.md + 各層ディレクトリ AGENTS.md
                  /-----\
                 /  L2   \       【Layer 2: 領域別ポリシー ＆ 機械的ゲート】
                /  Policy \      .agents/policies/*.md + .agents/hooks.json + test_architecture_harness.py
               /-----------\
              /     L3      \    【Layer 3: 実行プロトコル・スキル (Progressive Disclosure)】
             /    Skills     \   .agents/skills/*/SKILL.md (+ scripts/ & examples/)
            /-----------------\
           /        L4         \ 【Layer 4: 基底・具象手順 (ランブック/7大ドメイン設計書)】
          / Concrete Runbooks   \ docs/1_architecture/〜docs/7_operations_and_improvement/, docs/runbooks/*.md
         -------------------------
```

### 領域別ポリシー（Layer 2 ナビゲーション）
- [環境制御およびヘッドレス運用ポリシー](policies/environment_control_policy.md): 自律準備、完全ヘッドレス、共有インフラ保護、ホスト/コンテナ実行一貫性
- [品質保証・テスト・検証ポリシー](policies/quality_and_testing_policy.md): TDD、動的生HTML検証、ミューテーションテスト、Architectural Fitness Functions、Pre-Pushゲート
- [ブランチ運用およびリリース完了ポリシー](policies/branch_and_release_policy.md): 常時Worktree、二段階マージ、Production Done定義
- [クローラーおよびパーサー設計ポリシー](policies/crawler_and_parser_policy.md): 1物件1AI、種別Base継承、4層種別判定防衛、Unified SiteRegistry、Smallest-Site-First

### ディレクトリ階層別ルール（Hierarchical Scoped `AGENTS.md`）
Antigravity の自動ディスカバリ機能により、各サブディレクトリ配下のファイルを操作する際は以下の階層別 `AGENTS.md` が自動適用されます：
- [`src/crawler/package/models/AGENTS.md`](../src/crawler/package/models/AGENTS.md): 4基底モデル継承・標準フィールド型統一規約
- [`src/crawler/package/parser/AGENTS.md`](../src/crawler/package/parser/AGENTS.md): 1項目1メソッド・抽象強制・4層物件種別防衛・禁止構文規約
- [`src/crawler/package/ml/AGENTS.md`](../src/crawler/package/ml/AGENTS.md): `GroupKFold` リーク防止・サンプル重み一貫適用・下限予測値 $P_{10}$ お宝判定規約
- [`docs/AGENTS.md`](../docs/AGENTS.md): ドキュメント SSOT・重複ファイル名禁止・リンク整合性規約

---

## 2. コア・プリンシプル (Fundamental Principles)

### 原則 1: 環境自律準備 ＆ 完全ヘッドレス原則 (Autonomous Headless Environment)
- **自律準備の義務**: 必要なランタイム（Docker等）が停止していても、ユーザーに作業を丸投げせず自律的に起動・準備すること。
- **完全ヘッドレスの厳守**: エージェントは CLI・デーモンとしてのみ環境を制御する。ユーザーのデスクトップに GUI ウィンドウ（`Docker Desktop.exe` 等）をポップアップさせる行為は全面禁止（`.agents/hooks.json` により機械的に Deny される）。
- 具象ランブック: [docker_daemon_management.md](../docs/runbooks/docker_daemon_management.md)

### 原則 1.1: ローカル本番実行・インフラ接続厳守原則 (Local Production Execution & Infrastructure)
- **ローカル本番実行の定義**:
  - 本番データベース（Google Cloud SQL）へ接続した状態でクローラーやML推定等のパイプラインを実行することを指す。
  - **Docker不要（ホスト実行許可）**: `.env` の設定（`EXECUTION_ENV=host`）に従い、ホスト上のPython（`PYTHON_PATH`）での直接実行が明示的に許可されている。Dockerコンテナ起動に無駄に固執してはならない。
  - **本番IAPトンネル・ProxySQL状態確認の事前義務（`gcloud` CLI 依存の全面禁止）**: 実行前に必ず GCE インスタンス `proxysql-instance-prod`（zone: `asia-northeast1-a`）の状態確認（`python3 src/crawler/scripts/ops/check_proxysql_status.py`）およびトンネル接続（Pure-Python IAP トンネル / `package.utils.gcp_iap_tunnel`）を行い、DB疎通（`SELECT 1`）を確認すること。**`gcloud` CLI コマンドへの依存・呼び出しは全面禁止**とする（`.agents/scripts/hook_guard.py` により機械的 Deny される）。
  - **DB未接続・エラー放置の絶対厳禁**: DB接続エラー（`OperationalError: 2002` や接続拒否等）が発生している状態を「正常待機中」と誤認して放置・空転させてはならない。即座にプロセスを停止し、トンネルと接続を復旧した上で再実行すること。

### 原則 1.2: クラウド実行環境における Turbo mode 有効前提・Pure-Python GCP API 完遂原則 (Turbo Mode Enabled & Pure-Python GCP Only)
- **Turbo mode は有効化済みである前提で動作すること**: リモート VM 環境では Turbo mode は既に有効化されている。VM 起動直後や一時的なネットワーク揺らぎにより `apt-get` / `pip` / `curl` / DNS 解決（`Temporary failure resolving` や `5(REFUSED)` 等）が失敗しても、**「Turbo mode が未有効」と誤認してタスクを停止したり、ユーザーへ Turbo mode 有効化を要求したりすることを全面禁止とする**。
- **待機リトライによる自律継続**: 外部ホストへの名前解決やパッケージ取得が一時的に失敗した場合は、15〜30 秒待機してリトライし、疎通回復後に必ず最後まで作業を自律継続すること。
- **`gcloud` CLI コマンドの完全排除と Pure-Python 実行**: `gcloud` コマンドに一切依存せず、`/tmp/gcp_sa.json` を書き出した上で `GOOGLE_APPLICATION_CREDENTIALS=/tmp/gcp_sa.json` による Pure-Python GCE/IAP/Monitoring/Run バックエンド（`package.utils.gcp_iap_tunnel.GceRestClient`、`package.utils.proxysql_safety`、`scripts/ops/check_proxysql_status.py` 等）を直接使用すること。
- **長時間実行ジョブの強制終了誤認防止 ＆ 完了網羅性検証**: 10分を超えるクローラー等のバッチ処理は、ツールのタイムアウトによる強制終了（SIGKILL）を防ぐため永続セッション（`tmux` 等）下で実行すること。exit code が非ゼロ（-1 等）で停止した場合は決して「正常完了」と誤認せず、投入全ジョブの消化または `--stop-time` 到達の一次証跡を確認するまでインフラを停止・完了報告してはならない。
- **全ジョブ 30分間隔定期進捗報告の恒久義務付け (Issue #2530)**: クローラーに限らず本プロジェクトの**すべてのジョブ**（TTL再クロール、MLパイプライン、バルク評価、ポテンシャル同期、フルパイプラインおよび今後の新規ジョブ全般）に対し、共通ユーティリティ `PeriodicProgressReporter`（デフォルト 1800 秒 = 30分間隔）を用いた **30分ごとの定期進捗報告**を恒久的に義務付ける（`environment_control_policy.md` セクション 2.9 準拠）。


### 原則 2: CodeGraph ファースト調査・影響範囲分析原則 (CodeGraph First)
- 広範囲 grep や推測によるファイル全体の連続 Read を禁止する。
- 必ず CodeGraph MCP ツール `codegraph_explore` をファーストコールし、ソースコード、Callers/Callees、Blast Radius（影響範囲）を 1 回で把握すること。

### 原則 3: 常時 git worktree 運用原則 (Always Worktree)
- メイン作業ツリーでの直接変更を厳禁とする（`.agents/hooks.json` によりメインツリーでの編集・コミットは機械的にブロックされる）。
- 必ず `.worktrees/<branch-name>` 配下の独立ワークツリーで作業・検証・コミット・プッシュを行うこと。

### 原則 4: SDD（仕様駆動開発）× TDD（テスト駆動開発）× 6軸評価ハーネス統合原則
- 開発ライフサイクルは不可逆とする：
  **GitHub Issue 起票 ➔ 仕様ドキュメント先行更新 (SDD) ➔ テストコード作成 (TDD) ➔ 最小コード実装 ➔ アーキテクチャ・ハーネス検証 (`test_architecture_harness.py`)**
- すべての変更は以下の **6軸評価尺度** を満たさなければならない：
  1. **ソフトウェア品質特性 (ISO/IEC 25010)**: 機能適合性、性能効率性（`ClientSession` 再利用等）、信頼性、保守性。
  2. **設計原則・プロジェクト規約**: SOLID、DRY、1項目1メソッド、1物件1AIリクエスト。
  3. **リファレンス実装準拠**: 4基底モデル継承、種別 `*ParserBase` 抽象強制、標準コンバータ利用。
  4. **ドキュメント SSOT**: `docs/` 内のファイル名重複ゼロ、リンク切れゼロ、コードとの完全同期。
  5. **データエンジニアリング & MLOps**: スキーマ型統一、物件種別4層防衛（誤判定0%）、`GroupKFold` によるリーク防止、下限予測値 $P_{10}$ によるリスク調整後お宝判定。
  6. **クラウドネイティブ運用 & 完全自律性**: `SiteRegistry` による10箇所一元配線、マルチエラー保持・フィールド充填率（Fill-Rate）可観測性。

### 原則 5: 能動的自律完遂 ＆ 放置禁止原則 (No Passive Waiting)
- 非同期タスクやバックグラウンド処理を発行した際、「待機中」としてユーザーにボールを返却・放置することを厳禁とする。
- `schedule` タイマーによる能動的ポーリングで進捗を追跡し、完了時はユーザーの催促を待たずに即座に次ステップへ自律前進すること。
- 不要となったバックグラウンドタスクは直ちに `manage_task(kill)` で完全クリーンアップすること。

### 原則 6: 本番マージ完了の定義原則 (Production Merge Definition of Done)
- **「プロダクション（`production` ブランチ）へのマージ完了」をもって初めてタスク完了とする。**
- `master` へのマージ完了時点で作業を終了とみなしてはならず、必ず `production` へのリリース PR 作成、CI（Production Gate）通過、および `production` へのマージ完了（本番デプロイ起動）まで一貫して遂行・監視すること。


### 原則 7: 問題調査の鉄則 — 全仮説の反証義務 ＆ 証跡先行原則 (Mandatory Falsification & Observability First)
- **すべての仮説は反証を試みること**: 障害・ハング・不具合の原因仮説を立てた際は、必ず反証（他ジョブとの比較・タイムスタンプ整合性・実コード挙動での否定テスト）を試みること。反証を試みずに仮説を結論として報告・修正してはならない。
- **決定的な結論に至るための情報が取得できていない時は、結論を急がずログ取得など情報取得の手段を整えること**: 「どのURL・どの処理で止まったか」「その時点のCPU・メモリ・ネットワーク・DBコネクションがどうなっていたか」の証跡が不足している場合は、推測で結論を出さず、まずログ出力・スレッド別診断コンテキスト・New Relicテレメトリ等の情報取得手段を実装・整備することを最優先とする。
- **関心事の分離とスレッド非共有**: 死活監視（`touch_crawler_progress`）と状態診断記録の目的を混ぜてはならず、マルチスレッド間で同一ファイルへの書き込みを共有させてはならない。

### 原則 8: 誤りの即時承認原則 (Own Mistakes First)
- 誤りを指摘されたら、**弁解・一般論より先に「間違いでした」と具体的に認める**。何が誤りだったかを具体的に述べ、必要なら是正する。
- 聞かれていない運用論・正当化を付け足さない。同じ誤りを繰り返さないためのルールは .agents/policies/ に明文化する。

### 原則 9: 根本原因優先・対症療法禁止原則 (Root-Cause First / No Symptom Patching)
- **目先の事象対処より先に根本原因を探ること**: エラー・データ検証失敗・異常値等の問題事象に直面した際、目先のエラーをスキップ・握りつぶし・緩和する対症療法に着手する前に、必ず「なぜその問題・不正データが発生したのか」を発生源（上流）まで遡って突き止めること。
- **発生箇所の修正を原則とする**: たとえばデータ検証時にエラーが出た場合、目先の検証処理をスキップしたり例外を握りつぶしたりするのではなく、その不正データを生み出した発生箇所（パーサー・コンバータ・DB更新処理等）を特定して修正対処すること。
- **例外条件**: 外部サイト側の元データ欠損など上流修正では制御不能であることが一次証跡（生HTML等）で裏付けられた場合に限り、その根拠を明記した上でバリデーション仕様や防御的処理を調整できる。詳細規範: [品質保証・テスト・検証ポリシー](policies/quality_and_testing_policy.md)

### 原則 10: API 開発・連携時の Swagger (OpenAPI 3.0) 恒久同期・提示原則 (Swagger First)
- **OpenAPI 3.0 を API 契約の唯一の正本（SSOT）とする**: 外部公開 API（`/api/evaluation/*`, `/api/viewer/*` 等）を新規追加またはリクエスト／レスポンス仕様を変更する際は、**必ず同一 PR 内で `src/crawler/scripts/generate_swagger_spec.py` を更新し、`docs/api/openapi.yaml` を再生成・同期すること**（`test_architecture_harness.py` の Gate 7 により未記載ルート・同期漏れは機械的にブロックされる）。
- **外部連携・フロントエンド共有時の Swagger 形式提示義務**: フロントエンド（EstateScope / AI Studio 等）や外部クライアントへ API 接続仕様・リクエスト形式を提示する際は、断片的な自然言語や JSON 例だけに留めず、**必ず Swagger / OpenAPI 3.0 (YAML) 形式（または `/api/openapi.yaml`・`/docs` の最新定義）で提示すること**。

