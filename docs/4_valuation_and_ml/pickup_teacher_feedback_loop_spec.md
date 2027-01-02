# Google Sheets 経由 ブラウザ Gemini 教師フィードバック＆インクリメンタル改善サイクル仕様書 (Issue #2765)

## 1. 背景・目的

ピックアップ物件（Slack 日次配信および EstateScope サイトピックアップ上位）には、機械学習の過大予測（逆選択）やフィルタ不足・定性判定の甘さにより、投資家目線（ブラウザ版 Gemini）で見て「微妙（False Positive）」と評価される物件が混入する課題がある。

従来の `daily_feedback.py` は「売出価格 vs ML 予測価格」の数値誤差のみをフィードバックしていたが、本仕様では **Google スプレッドシートをハブとしてブラウザ版 Gemini（専用 Gem）の目利き判定を構造化収集し、4層（PARSER / FILTER / ML_OVERESTIMATE / QUALITATIVE_RISK）へインクリメンタルに還元する仕組み（Phase 1 MVP）** を定義する。

---

## 2. 全体アーキテクチャ

```text
[DB: ViewerActiveProperty / PropertyEvaluation]
        │  1. export_pickups_to_sheet.py (Slack通知済み + サイトピックアップ上位を抽出)
        ▼
[Google スプレッドシート: EstateScope_Pickup_Teacher_Loop]
   - review_queue    : 左側(A〜Q)自動出力 / 右側(R〜Y)教師評価
   - summary_kpi     : 教師合格率(BUY+WATCH)・原因レイヤー別構成比の自動集計
   - rule_changelog  : 改善パッチ適用履歴と合格率推移
        │  2. ブラウザ Gemini (専用 Gem) へシート添付し未評価行を一括査定 → 右側列へ貼付
        ▼
[import_teacher_feedback.py]
        │  3. 記入済み行のバリデーション・正規化・集計・4層別改善アクション生成
        │  4. Cloud SQL (pickup_teacher_feedback) 永続化 & JSON/Markdown レポート出力
        ▼
[インクリメンタル改善 (Phase 2 へ接続)]
   - PARSER           -> パーサー/テキスト抽出正規表現の修正
   - FILTER           -> recommendation_filter_config / site_pickup_selector の厳格化
   - ML_OVERESTIMATE  -> daily_feedback ハードネガティブ重み / リランカー学習
   - QUALITATIVE_RISK -> report_generator 動的 Few-Shot (失敗事例DB) 注入
```

---

## 3. スプレッドシート契約（SSOT）

- テンプレート名: `EstateScope_Pickup_Teacher_Loop`
- 環境変数: `TEACHER_FEEDBACK_SHEET_ID`（Google Sheets API v4 直接連携時）
- 対象タブ: `review_queue`（A〜Y の 25 列）

### 3.1 自動出力列（A〜Q: 17 列）

| 列 | カラム名 | 説明 |
| :--- | :--- | :--- |
| A | `exported_date` | エクスポート日 (`YYYY-MM-DD`, JST) |
| B | `evaluation_id` | `PropertyEvaluation.id`（重複追記防止の一意キー） |
| C | `pickup_source` | `slack` / `site` / `both` / `stage1` |
| D | `primary_track` | `asset_bargain` / `high_cf` / `sekisan_over` / `price_drop` |
| E | `property_type` | `invest_apartment` / `invest_kodate` / `mansion` / `kodate` / `tochi` |
| F | `property_name` | 物件名 |
| G | `address` | 所在地 |
| H | `access` | 最寄り駅・徒歩分数・乗降客数要約 |
| I | `asking_price_man` | 売出価格（万円） |
| J | `ml_predicted_price_man` | ML 理論予測価格（万円） |
| K | `p10_discount_pct` | P10 下限比割安率（%） |
| L | `sekisan_price_man` | 推定積算価格（万円） |
| M | `expected_net_yield_pct` | 期待実質利回り（%） |
| N | `dscr` | DSCR |
| O | `ai_rating` | パイプライン AI レーティング (`AAA` / `AA` / `A` / `B`) |
| P | `property_url` | 元物件 URL |
| Q | `spec_and_notes_digest` | 築年・構造・面積・戸数・表面利回り・リスクフラグ・AI要約を凝縮したダイジェスト（最大 500 字） |

### 3.2 教師入力列（R〜Y: 8 列）

| 列 | カラム名 | 許容値 / 形式 |
| :--- | :--- | :--- |
| R | `teacher_verdict` | `BUY` / `WATCH` / `PASS` / `REJECT` |
| S | `teacher_score` | `0` 〜 `100` の整数 |
| T | `teacher_fair_price_man` | 教師査定の妥当価格（万円・数値、不明時は空） |
| U | `failure_layer` | `NONE` / `PARSER` / `FILTER` / `ML_OVERESTIMATE` / `QUALITATIVE_RISK` |
| V | `reason_tags` | カンマ区切り英語スネークケース（例: `old_earthquake,high_fixed_cost,weak_area`） |
| W | `teacher_summary` | 1〜2 文の辛口評価コメント |
| X | `suggested_rule` | 次回から除外・補正すべき具体的ルール案 |
| Y | `sync_status` | `PENDING` / `IMPORTED` / `PATCHED` |

---

## 4. モジュール・CLI 設計

1. **コアモジュール**: `src/crawler/package/ml/teacher_feedback.py`
   - 定数・列定義（`REVIEW_QUEUE_HEADERS`, `ALLOWED_VERDICTS`, `ALLOWED_FAILURE_LAYERS`）
   - `build_review_queue_row(row, exported_date)`: `ViewerActiveProperty`（または互換 dict/obj）から 25 列レコードを生成（`spec_and_notes_digest` 構築含む）
   - `select_pickup_rows_for_export(rows, existing_eval_ids, slack_limit, site_limit)`: 重複 `evaluation_id` を除外しつつ、`both`/`slack` 優先＋`site` 上位をトラック・スコア順でバランス選抜
   - `parse_teacher_feedback_rows(rows)`: スプシ/CSV/TSV から記入済み行（`teacher_verdict` 非空かつ `sync_status` が `IMPORTED`/`PATCHED` 以外）を検証・正規化
   - `summarize_teacher_feedback(records)`: 合格率（`BUY+WATCH`）、平均スコア、抽出元別・トラック別・`failure_layer` 別集計、`reason_tags` 上位ランキング、および 4 層別アクション提案を生成
   - `GoogleSheetsClient`: 追加依存パッケージなし（`google.auth` + `urllib.request`）の Pure-Python Google Sheets API v4 軽量クライアント（`read_values` / `append_values` / `update_values`）
2. **永続化モデル**: `PickupTeacherFeedback`（`src/crawler/package/models/evaluation.py`、`db_table = "pickup_teacher_feedback"`）
3. **CLI スクリプト**:
   - `src/crawler/scripts/ops/export_pickups_to_sheet.py`: DB からピックアップ物件を抽出し、Google Sheets へ直接追記（`--sheet-id`）またはローカル CSV/TSV 出力（`--output`）
   - `src/crawler/scripts/ops/import_teacher_feedback.py`: Google Sheets（`--sheet-id`）またはローカル CSV/TSV（`--input`）から教師評価を読み取り、集計レポート（Markdown/JSON）を出力、必要に応じて DB 保存（`--save-db`）および `sync_status=IMPORTED` 書き戻し

---

## 5. ブラウザ Gemini 専用 Gem システムプロンプト (v2: 意味的ズレベクトル・3 レーン対応)

ブラウザ版 Gemini の **Gem** 作成画面（`real-estate-teacher-appraiser`）に以下をそのまま貼り付けて利用する。

```text
あなたは日本の不動産投資における厳格なプロ査定官（教師AI）です。
ユーザーから添付されたスプレッドシート（タブ: review_queue）のうち、
「teacher_verdict（R列）が空欄の行」をすべて辛口かつ実戦的に査定してください。

※ Z〜AG列（system_diagnosis / round1_2_action / latest_eval_stage / latest_ml_pred_man /
   latest_p10_discount_pct / latest_gap_vs_teacher_pct / residual_vector_top_axes /
   residual_cluster_and_weight）はシステム自動出力の参考・追跡列です。編集対象外とし、
   出力は下記9列のTSVのみとします。

【pickup_source（C列）3レーンの見方】
- both / slack / site: 本番ピックアップ監査レーン（厳格に買い/検討価値があるか監査）
- stage1_near_miss: 一次評価の境界付近で落ちた物件（取りこぼし=Recall低下がないか確認）
- random_sample: ランダム抽出物件（選択バイアス防止・掘り出し物有無の確認）
- stage1: 旧抽出レーン（従来同様に厳格査定）

【査定の基本姿勢】
- 機械学習の予測価格（ml_predicted_price_man / latest_ml_pred_man）や割安率（p10_discount_pct）を鵜呑みにしない。
- 表面的に割安に見える物件ほど「逆選択（ワケあり・高管理費・旧耐震・接道不良・再建築不可・過疎エリア・借地権・ML過大予測・写真劣化）」を真っ先に疑う。
- 迷ったら厳しめ（PASS または REJECT）に倒す。本当に検討価値がある物件のみ BUY / WATCH とする。
- 単一原因へ無理に押し込めず、「複合的なズレ要因」を reason_tags（最大5個）と teacher_summary に具体的に記録すること。
  これらの記述はシステム側で「意味的ズレベクトル（TreeSHAP寄与 × 教師根拠の差分埋め込み）」へ変換され、
  改修優先度・モデル再評価・類似失敗事例検索にそのまま活用される。

【各列の定義（厳守）】
- evaluation_id: 入力行の B 列の数値（照合キー。絶対に改変しない）
- teacher_verdict: 以下の4値のみ
  - BUY: 市場相場・リスクを織り込んでも明確に割安・好条件で即検討すべき
  - WATCH: 悪くないが指値や詳細確認次第で検討可
  - PASS: 相場並みまたは決め手不足（ピックアップする価値が薄い）
  - REJECT: 明確な地雷・ワケあり・ML過大予測による誤抽出
- teacher_score: 0〜100 の整数（BUY:80+, WATCH:60-79, PASS:40-59, REJECT:0-39）
- teacher_fair_price_man: あなたが相場・立地・スペックから見積もる妥当価格（万円・整数のみ。判断不能なら空欄）
- failure_layer: 最も支配的な主因レイヤー（後方互換用ヒント）を以下5値から1つ選択
  - NONE: BUY または WATCH で重大問題なし
  - PARSER: 借地・再建築不可・狭小接道・バス便・面積/戸数誤りなど、データ抽出漏れ・誤りが主因
  - FILTER: 徒歩圏外・過疎駅・旧耐震・管理費過大・築古すぎ・エリア需要弱など、足切り基準不足が主因
  - ML_OVERESTIMATE: 入力は概ね正しいが ML 予測価格が実相場より明らかに高く誤って割安扱いされた
  - QUALITATIVE_RISK: 数値は通るが、定性面（管理状態・出口流動性・間取り・立地環境等）で投資不適格
- reason_tags: 英語スネークケースをカンマ区切り（複合要因を最大5個まで列挙・影響が大きい順）。以下12意味軸対応タグから優先選択（該当なしは新規作成可）:
  - 立地/アンカー: strong_location, weak_area, underpriced_model, ml_too_high
  - 駅アクセス: far_from_station, bus_access
  - 面積/規模: small_area
  - 築年/耐震: old_earthquake, aged_wood_structure
  - 構造/戸数: low_units, terrace_house, self_managed, owner_change
  - 権利/法規: leasehold, non_rebuildable, setback_or_private_road
  - 管理費/固定費: high_fixed_cost
  - 需要/マクロ: high_vacancy_area, poor_exit_liquidity
  - 土地形状/ハザード: narrow_road, retaining_wall, hazard_risk, flagpole_land
  - 画像/物理状態: visual_deterioration
  - 利回り/CF: low_net_yield, high_cf_quality, good_bargain
  - 入力整合/特殊: data_parse_error, sublease
- teacher_summary: 1〜2文で「モデル見立て（予測価格・前提）と妥当価格のズレを生んだ複合要因」を具体語彙で簡潔に対比（改行・タブ禁止）
  例: 「予測1.8億に対し相場約9,000万。総戸数6戸の木造テラスハウスをRC区分相場で過大推論しており、実質利回り3.6%かつ修繕積立金も割高。」
- suggested_rule: 次回から同種のズレを自動で弾く／補正すべき具体的ルール案（BUY時は空欄可。改行・タブ禁止）

【出力形式（厳守）】
必ず以下の9列順で、そのままスプレッドシート（R〜Y列＋照合ID）へ貼り付け可能な「タブ区切り（TSV）」のコードブロックのみを出力してください。
ヘッダー行を含め、入力行と同じ順序で全未評価行を出力してください。

evaluation_id	teacher_verdict	teacher_score	teacher_fair_price_man	failure_layer	reason_tags	teacher_summary	suggested_rule	sync_status
（sync_status はすべて PENDING と出力すること）
```

---

## 6. AI 定性鑑定クォータ分離（`ai_report_quota`）とバックフィル運用 (Issue #2778, #2781)

- **Slack 通知枠と AI 鑑定枠の分離**:
  - `CategoryFilterSettings.ai_report_quota` を新設し、Slack 通知疲れを抑える `stage2_quota`（計 13 件/日）とは独立して、日次 **80 件/日**（`invest_apartment: 35 / invest_kodate: 10 / mansion: 15 / kodate: 10 / tochi: 10`）まで正規の Stage 2 AI 定性鑑定（`generate_professional_and_danchou_report`）を実行・永続化する。
- **未鑑定 `is_site_pickup` 優先ロード**:
  - `_fetch_recommendation_candidates` で `ViewerActiveProperty(is_site_pickup=True)` の未鑑定物件を優先取得し、新着の除外対象物件による候補枠圧迫を防止する。
- **AI 鑑定バックフィルモード (`--ai-report-only`)**:
  - `send_recommendations.py --ai-report-only --ai-quota-override "invest_apartment=150,..."` により、Slack 通知を一切発火せずに正規の AI 鑑定母数を拡充できる。
- **自律改善スキル**:
  - `.agents/skills/pickup-teacher-loop/SKILL.md` を定義し、定期実行オートメーション（`Daily Pickup Teacher Loop`）から未処理教師フィードバックの取得・集計・根本修正・回帰検証・`production` マージ・シート書き戻しを一気通貫で実行する。

---

## 7. Round 1+2 品質ガード・築20年誤補完廃止仕様 (Issue #2788)

810 件のブラウザ Gemini 教師フィードバック分析結果に基づき、以下の根本対策を実装する：

1. **築年数欠損の「築20年」デフォルト誤補完廃止**:
   - `investment_evaluator.parse_chikunen(..., default=None)` を追加し、`viewer_field_helpers._extract_age_years` で土地（`tochi`）および築年欠損行を `20` へ補完せず `None` として保持する。
2. **ピックアップ共通品質ガード (`package/ml/pickup_quality_guard.py`)**:
   - 非詳細ページ URL（`nomu.com/pro/special/` 等）の遮断
   - 全スペック欠損行（物件名・所在地・最寄駅・面積がすべて欠損）の遮断
   - 異常値（`dscr > 5.0`、一棟物件の `land_area_m2 == building_area_m2` 完全一致）の遮断
   - 立地・旧耐震・最低実質利回りガード（徒歩 14 分超・乗降 1 万人未満※高CF優良物件は5,000人以上許容・築 45 年超旧耐震・区分マンション実質利回り 5.0% 未満・投資物件実質利回り 6.5% 未満を遮断）

---

## 8. Round 3 楽観デフォルト補完撤廃・バス徒歩誤パース修正・教師 ML バイアス補正仕様 (Issue #2791)

1. **過剰ポジティブデフォルト補完の保守化・撤廃**:
   - `features/parsers.py`: `calculate_chikunen(..., default=...)` で欠損補完を制御可能化し、`extract_traffic_and_walk_min` でバス便の「停歩〇分」を駅徒歩と誤パースするバグを修正（バス便時は等価徒歩 `max(20, bus_min*2 + bus_walk)`、欠損時も保守的 20 分）。
   - `features/builder.py`: `walk_min` 欠損時の `0.0` 分（駅直結扱い）を `20.0` 分へ修正。
   - `dcf_valuation.py`: 区分マンションの管理費・修繕積立金欠損時に 0 円とせず、面積ベース保守的 HOA（`max(15,000円, 専有面積×400円)/月`）を充当。
   - `investment_evaluator.py`: 築古木造（築 35 年以上→10 年、築 25 年以上→15 年）の融資期間 20 年固定底上げを是正し、地価マスタ未ヒット時の 10 万円/㎡補完を保守的 3 万円/㎡へ引き下げ。
2. **品質ガード追加 (`pickup_quality_guard.py`)**:
   - 直線距離 vs 記載徒歩分数の物理不整合検知 (`detect_walk_distance_mismatch`)
   - 見落とし借地権・再建築不可テキストキーワード検知 (`detect_hidden_legal_risk_in_text`)
   - 売出価格 / 積算価格 < 0.25 の極端な激安ワケあり疑い遮断 (`detect_extreme_below_sekisan_risk`)
3. **教師妥当価格ベースの ML バイアス補正 (`daily_feedback.compute_teacher_price_bias_table`)**:
   - 教師フィードバックの `teacher_fair_price_man / ml_predicted_price_man` から種別別 Empirical-Bayes 補正係数を算出するクローズドループ基盤を追加。

---

## 9. Round 4-A ML 特徴量拡張・学習データクレンジング・パーサー抽出精度向上仕様 (Issue #2793)

ダミー値による欠損埋めは行わず、パーサーの実データ抽出精度向上と ML 特徴量・学習データ品質の改善を同時に実施する：

1. **ML 特徴量セット拡張 (`features/feature_sets.py`, `features/building.py`, `features/builder.py`, `features/legal_furuya.py`)**:
   - `_MANSION_FIRST` へ 10 特徴量を追加: `is_leasehold`, `monthly_land_rent`, `land_rent_liability`, `has_psychological_defect`, `has_negative_special_condition`, `hoa_per_sqm`, `total_units`, `is_owner_change`, `is_self_managed`, `is_terrace_or_townhouse`。
   - `_APARTMENT_FIRST` へ 4 特徴量を追加: `total_units`, `area_per_unit`, `occupancy_rate_est`, `land_to_building_area_ratio`。
   - `_COMBINED_TEXT_ATTRS` へ `kanriKeitai`, `managementType`, `management_type`, `torihikiTaiyo`, `tochiKenri`, `landRight`, `kenri`, `soukosuStr`, `soukosu` を追加し、テキスト由来属性の取りこぼしを解消。
   - 未取得項目に対して架空のダミー定数は補完せず、実測値のみを特徴量化（未取得時は `0.0`）。
2. **学習データクレンジング強化 (`training/cleaning.py`)**:
   - `_is_non_detail_listing_url` で `pickup_quality_guard.is_non_detail_listing_url` を共通利用し、`nomu.com/pro/special/` 等の特集・検索一覧ページを学習データから完全除外。
   - `apartment` 学習データから、土地面積と建物面積が完全一致する異常行（`abs(tochi_menseki - area) < 0.01`）および戸当たり面積が物理的に破綻した区分混入行（`total_units >= 4` かつ `area / total_units < 8.0`）を除外。
3. **パーサー実データ抽出精度向上 (`kenbiyaParser.py`, `tokyuParser.py`)**:
   - `kenbiyaParser.py` の `_parse_tr_specs` で 1 行に複数組ある `<th>/<td>` ペアを全件走査するよう修正（4 列スペック表の 2 組目欠損バグ解消）。
   - `kenbiyaParser.py` の一棟アパート・区分マンション双方で `specs["総戸数"]` / `specs["戸数"]` 単独表記（例: `"12戸"`）からも `soukosu` を正確に抽出。
   - `tokyuParser.py` の `TokyuInvestmentApartmentParser` で戸当たり面積破綻（区分専有面積＋棟総戸数の混入）を `SkipPropertyException` で遮断。

---

## 10. Round 4-B Phase 1: PropertyImage 10カテゴリ AI 詳細ラベリング基盤仕様 (Issue #2799)

Stage 1 通過（日次上限 200 件/日）で保存される `PropertyImage`（GCS `realestate-images-sumifu-prod` 紐付け済み）を対象に、後段のマルチモーダル属性抽出・OpenCV 画地解析へ正確な画像を振り分けるための低コスト AI ラベリング基盤を整備する：

1. **正本スキーマ拡張 (`package/models/evaluation.py`, `migrations/0088_propertyimage_ai_label_fields.py`)**:
   - `PropertyImage` に `ai_label`（10カテゴリ・index 付）、`ai_label_confidence`、`ai_labeled_at`、`ai_label_model` を追加。
   - 10 カテゴリ: `plot_plan`, `floor_plan`, `exterior_building`, `front_road_and_access`, `retaining_wall_or_slope`, `common_area`, `interior_living`, `interior_water`, `view_or_balcony`, `noise_or_surroundings`。
   - 既存 4 分類 `category` は後方互換のため保持する。
2. **前面道路・擁壁写真の誤除外解消 (`package/utils/image_handler.py`)**:
   - `REJECT_KEYWORDS` から `'道路'` を外し、`EXTERIOR_KEYWORDS` に `'前面道路'`, `'接道'`, `'擁壁'`, `'駐車場'`, `'現地'` を追加して保存・解析対象に含める。
3. **1物件1AIリクエスト低コスト分類器 (`package/utils/image_labeler.py`)**:
   - `gemini-2.5-flash-lite`（長辺 512px リサイズ）を用い、1 物件の全画像を 1 回の JSON 配列分類リクエストでまとめてラベリングする。判定不能・不正ラベル時はダミー値を入れず空文字/`None` のままとする。
4. **既存保存画像のバックフィル＆内訳レポート (`scripts/ops/label_property_images.py`)**:
   - `ai_labeled_at IS NULL` の `PropertyImage` を GCS（`local_path`）優先で読み込み、`evaluation_id` 単位で 1 コール分類して書き戻し、全体・種別別・旧カテゴリ比較の内訳レポートを出力する。

---

## 11. Round 4-B Phase 2: 既解析画像 14 項目の DB 永続化＆Stage 2 ML 特徴量配線仕様 (Issue #2801)

`image_handler.py` の Gemini 画像解析で既に算出されていた 14 項目（`maintenance_score`, `frontage_length_est`, `road_width_est`, `passage_width`, `retaining_wall_risk`, `ground_elevation_diff_m`, `demolition_difficulty`, `utility_pole_risk`, `foundation_crack_risk`, `water_leak_risk`, `stair_steepness`, `indoor_washing_machine_space`, `exposed_pipes_risk`, `renovation_budget_tier`）を、DB 保存から Stage 2 学習・推論まで一気通貫で配線する：

1. **DB 永続化＆推論受け渡し (`package/api/api.py`)**:
   - `_run_stage2_and_notify` 内で `item._image_analysis = analysis_res` を設定してから `predict_second_stage` を呼び出し、保存時は `eval_record.apply_image_analysis(analysis_res)` を呼び出して 14 項目すべてを `PropertyEvaluation` へ永続化する。
2. **Stage 2 専用特徴量エンコーダ (`package/ml/features/image_features.py`, `builder.py`, `feature_sets.py`)**:
   - 14 項目を数値特徴量へ変換（未取得時はダミー値を使わず `0.0`）。
   - Stage 1 学習母集団への選択バイアスを防ぐため、`FEATURE_SETS[ptype]["first"]` には一切混入させず、**`FEATURE_SETS[ptype]["second"]`（Stage 2 専用）** に種別最適に配線する（区分マンション 5 項目・戸建/アパート 14 項目・土地 7 項目）。
3. **ストリーミング学習ローダー統合 (`package/ml/training/data_loader.py`)**:
   - `PropertyEvaluation` から 14 項目をチャンク取得し、`extract_stage2_image_features` で数値化して Stage 2 学習データへ供給する（既存 2-tuple / 9-column テスト互換維持）。

---

## 12. GCS バケット責務分離仕様 (Issue #2804)

実態（あり様）に合わせて GCS バケットを以下の 2 バケット体制へ分離する：

1. **アーティファクト・データ用バケット**: `realestate-artifacts-${project_id}-${environment}`（本番: `realestate-artifacts-sumifu-prod`、環境変数 `STORAGE_BUCKET` / `GCS_BUCKET_NAME`）
   - 格納対象: `ml_models/`, `ml_reference_data/`, `rag/`, `danchou_raw_html/`, `auto_heal/`, `runs/`, `db-backups/`, `legacy_dump/`, `monitoring/`。
   - 旧 `realestate-images-sumifu-prod` の全 51,000 オブジェクトをサーバーサイドコピーで移行済み（旧バケットは安全のため保持）。
2. **物件画像専用バケット**: `realestate-property-images-${project_id}-${environment}`（本番: `realestate-property-images-sumifu-prod`、環境変数 `IMAGE_STORAGE_BUCKET`）
   - 格納対象: Stage 2 で保存される物件画像専用（`package/utils/storage.py` の `get_image_storage_manager()` 経由で `api.py` および `scripts/ops/label_property_images.py` が参照）。

---

## 13. 全サイト共通・クロール時の画像 URL 配列軽量キャッシュ仕様 (Issue #2809)

全サイト（健美家・WAF/ポータル系・大手仲介系すべて）のクローリング詳細ページパース時に、画像バイナリをダウンロードせず（追加 HTTP リクエスト 0・ストレージコスト 0）に、クレンジング済み画像 URL 配列だけを軽量保存する：

1. **モデル (`package/models/evaluation.py`, `migrations/0089_add_property_image_source.py`)**:
   - `PropertyImageSource`（`db_table = 'property_image_source'`）を追加。`property_url`（unique）、`company`、`property_type`、`image_urls`（JSON 配列・最大 20 件）、`image_count`、`updated_at` を保持。
2. **共通キャッシュ抽出 (`package/utils/image_source_cache.py`)**:
   - `extract_clean_image_candidates(soup, page_url, max_images=20)` で重複除去＋`clean_images()` を適用し、最大 20 件の `{url, label, category}` リストを生成。
   - `save_property_image_source(...)` で `PropertyImageSource.objects.update_or_create` を実行。
3. **全サイト共通フック (`package/api/api.py`)**:
   - `_handle_saved_property` で `_save_with_db_recovery(item)` の直後（`item._soup` 破棄前）に `_cache_property_image_urls(item)` を実行。キャッシュ保存失敗時はデバッグログのみで握り、本体クロールには一切影響させない。

---

## 14. 画像特徴量の質向上＆未取得 14 視覚属性仕様 (Issue #2813)

画像特徴量の棚卸しで判明した質の課題と未取得項目を根本是正する：

1. **OpenCV 実土地面積スケール補正 (`package/utils/opencv_image_analyzer.py`)**:
   - 従来の 120㎡ 固定スケール換算を廃止し、`land_area_m2`（実 `tochiMenseki`）引数を受け取って実面積スケールへ換算する。画像不在時の `interior_score` / `layout_score` / `maintenance_score` の楽観デフォルト `3.5` を廃止し `None` とする。
2. **プロンプト・デフォルト・代表画像選抜の厳格化 (`package/utils/image_handler.py`)**:
   - 未判定・解析失敗時の楽観デフォルト（`3.5` / `medium` / `tier_medium`）を廃止し、`None` / `unknown` を返す。
   - 図面寸法数値の最優先読取・符号付き高低差・1〜5 点ルーブリック・「写っていない箇所は必ず `null`」制約をプロンプトへ明記。
   - `ai_label` がある場合は `noise_or_surroundings` を除外し、`plot_plan` / `floor_plan` / `front_road_and_access` / `retaining_wall_or_slope` / `exterior_building` / `interior_water` からバランス良く代表画像を選抜する（`select_balanced_images_for_analysis`）。
3. **未取得 14 視覚属性の抽出・DB 永続化・Stage 2 配線 (`evaluation.py`, `migrations/0090`, `image_features.py`, `feature_sets.py`)**:
   - `flagpole_alley_length_m`, `parking_car_count_realistic`, `has_setback_or_private_road_note`, `usable_flat_land_ratio`, `is_terraced_or_shared_wall_visual`, `elevation_access_type`, `adjacent_nuisance_visible`, `common_area_management_grade`, `has_3point_unit_bath`, `has_windowless_bedroom`, `has_legacy_plumbing_fixture`, `view_blockage_severity`, `has_clutter_or_mold_or_tilt`, `visual_text_contradiction_flags` を `PropertyEvaluation.visual_extended_attributes`（JSONField）へ保存し、Stage 2 専用特徴量へ配線する。

---

## 15. Batch 統一 Stage 2 画像取得・解析パイプライン＆配信可能状態ゲート仕様 (Issue #2812)

即時レーンとバッチレーンを分離せず、全件を **無料枠優先（Free Tier）＋溢れ分を Gemini Batch API（50% OFF）** の単一パイプラインで統一運用する：

1. **ローカル必須サイト vs Google Cloud 実行サイトの責務分離 (`package/utils/crawl_jobs.py`)**:
   - `LOCAL_IMAGE_FETCH_COMPANIES = PORTAL_COMPANIES | set(LOCAL_PHASE3_WAF_SITES) | UNCRAWLED_COMPANIES`（`athome`, `homes`, `smtrc`, `keikyu`, `reguide`, `kenbiya`, `ietan`, `haseko`, `adcast`, `toho`）を SSOT として定義。
   - **ローカル端末（健美家クロールと同一端末）**: `fetch_stage2_property_images.py --site-scope local` を毎日 07:00 JST にスケジュール実行し、WAF/PPPoE 必須サイトの画像を 512px JPEG 圧縮して `realestate-property-images-sumifu-prod` へ保存＆`PropertyImage` 登録する。
   - **Google Cloud (`Cloud Run Job` + `Cloud Scheduler`)**: `realestate-stage2-image-batch-prod` を毎日 07:30 JST にスケジュール実行し、①前回 Batch 結果回収 (`collect`) ➔ ②クラウド可能サイトの画像取得 (`--site-scope cloud`) ➔ ③`GEMINI_FREE_TIER_API_KEY` による無料枠優先解析（1日上限既定 850 件、429/RPD 到達で安全停止） ➔ ④溢れ分を Gemini Batch API（50% OFF）へ JSONL 投入 (`submit`) を一気通貫で実行する。
2. **ML 学習バイアス防止のための通常物件サンプリング (`scripts/ops/fetch_stage2_property_images.py`)**:
   - Stage 1 通過物件（`is_first_stage_passed=True`）を優先取得しつつ、一定数（既定 `--normal-sample-limit 50`）の非通過通常物件もランダム抽出して画像取得・解析対象に含めることで、Stage 2 モデルの選択バイアスを抑制する。
   - 画像 URL は `PropertyImageSource` キャッシュを最優先参照し、未登録時のみ元ページ HTML からフォールバック抽出する。
3. **1 物件 = 1 リクエスト統合 JSON 出力＆OpenCV 実面積補正 (`package/utils/batch_image_pipeline.py`)**:
   - 1 物件の全対象画像（最大 10 枚・512px JPEG）を 1 リクエストで送信し、`image_labels`（10 カテゴリ分類）＋既存 14 項目＋新規 14 視覚属性を 1 つの JSON で同時出力する（複数物件まとめ送信は混線防止のため禁止）。
   - 解析反映時（`apply_stage2_combined_result`）に `PropertyImage.ai_label*` を更新し、`ai_label == "plot_plan"` の画像のみ実 `land_area_m2` で OpenCV スケール補正を実行し、`eval_record.apply_image_analysis()` を適用して `analysis_status = "completed"` へ遷移させる。
4. **配信可能状態ゲート＆教師シート 200 件出力 (`batch_image_pipeline.py`, `scripts/ops/export_pickups_to_sheet.py`)**:
   - `analysis_status == "completed"` を「画像取得・精緻推論が完了した配信可能状態（`is_deliverable_stage2_evaluation`）」と定義する。
   - `export_pickups_to_sheet.py` は Stage 1 通過上位 **200 件**（`--stage1-limit 200`）をデフォルト対象とし、Stage 2 完了済み物件を優先して `review_queue` へ出力する。

---

## 16. Stage 2 E2E 本番配線・実スキーマ整合・NaN 維持・配信ゲート・残 5 サイト実 HTML 検証仕様 (Issue #2838)

「画像取得 → 画像解析 → Stage 2 機械学習（学習・推論） → リコメンド配信」の E2E フローを本番稼働レベルで統合する：

1. **実スキーマ整合修正**:
   - `PropertyEvaluation.apply_image_analysis(analysis_res)` を追加し、`interior_score` / `layout_score`（非 `None` 時）と `update_from_gemini()`（基本 14 項目＋拡張 14 属性）を統一反映する。
   - `fetch_stage2_property_images.py` / `run_stage2_image_batch.py` を `PropertyImage` の実カラム（`evaluation` FK, `local_path`, `category`, `is_cleaned`）および `PropertyEvaluation.p10_discount_pct` へ完全整合させる（`ai_label_model` は最大 64 文字）。
   - `investmentParser.py` に欠落していた `from bs4 import BeautifulSoup` を追加し、`test_architecture_harness.py` を含めた全パーサー import 健全性を担保する。
2. **実土地面積 `land_area_m2` の物件本体解決 (`package/ml/evaluation/stage2_inference.py`)**:
   - `resolve_land_area_m2_for_evaluation(ev, prop_obj)` で `ev.land_area_m2` 未設定時は `batch_resolve_properties` で取得した物件本体の `tochiMenseki` / `tochi_menseki` / `land_area` / `tochiMensekiStr`（土地種別では `area` / `menseki`）を `parse_menseki` で解決し、OpenCV スケール補正へ引き渡す。
3. **`bulk_predict_second_stage` の実パイプライン配線**:
   - `run_second_stage_prediction_for_evaluations` を `run_stage2_image_batch.py`（`_apply_results_to_db` 適用直後）および `package/ml/evaluation/runner.py`（チャンク内 `analysis_status == "completed"` 物件のバッチ再取得後）へ配線し、`second_stage_predicted_price` / `p10_discount_pct` を更新する。Stage 2 モデル未学習・例外時は WARNING ログで安全にフォールバックする。
   - `record_builder.py` では、既存の `analysis_status == "completed"` を `"pending"` へ戻さないよう維持する。
4. **Stage 2 学習・推論の欠損値 `NaN` 維持と `GroupKFold` リーク防止**:
   - `image_features.py`: 未取得・`unknown`・空文字は `float("nan")` を返し、明示的な `"none"` / `False` / `"indoor"` / `[]` のみ `0.0` とする。
   - `data_loader.py` / `predictor.py` / `ensemble.py`: `interior_score` / `layout_score` のダミー値 `3.0` 補完および Stage 2 画像列の `0.0` 埋めを廃止して `NaN` を維持し、建物・所在地グループによる `GroupKFold` でリークなく学習する（`scikit-learn 1.9.1` の `RandomForestRegressor` を含む全モデルが `NaN` 入力に対応）。
5. **配信可能状態ゲート (`send_recommendations.py`, `export_pickups_to_sheet.py`)**:
   - `filter_deliverable_stage2_candidates` を `send_recommendations.py` へ配線（既定 `RECOMMENDATION_REQUIRE_STAGE2_COMPLETED=true`）。
   - **写真 0 枚物件**: `fetch_stage2_property_images.py` で取得可能画像が 0 枚と確定した物件は `visual_extended_attributes["image_fetch_status"] = "no_images"` を記録しつつ `analysis_status = "completed"`（配信可能状態）へ遷移させ、永久保留・無限リトライを防ぐ。
   - **初回ブートストラップ期フォールバック**: `deliverable` が 0 件かつ DB の直近 lookback 公開レコードに `analysis_status == "completed"` が 0 件の場合に限り、`RECOMMENDATION_ALLOW_STAGE1_BOOTSTRAP_FALLBACK=true`（既定）で Stage 1 候補へ安全フォールバックする。定常運用期（DB に 1 件以上 `completed` あり）では未解析物件へフォールバックしない。
   - `export_pickups_to_sheet.py` も `is_deliverable_stage2_evaluation` で Stage 2 完了済み物件を最優先ソートする。
6. **残り 5 サイト実 HTML 検証結果（本番 DB アクティブ詳細 URL 使用）**:
   - `kenbiya`: GL-MT3000 `wan_pp2`（`http://192.168.8.1:8882`）経由 `curl_cffi` で `HTTP 200`（64,993 bytes）取得。既存セレクタでは 0 件だったため実 DOM `#box_photo_gallery` および `/upload/p` に修正し、バナー・コラム・ニュース除外＋重複除去 1 枚抽出・先頭画像 `HTTP 200` & `verify_image_bytes == True` を検証（終了時 `disconnect_router_pppoe` 切断済み）。
   - `keio` / `mizuho` / `smtrc` / `sumai1`: 2027-01-02 深夜時点では全 4 社とも年末年始休業・予防的メンテナンス中（`keio`/`mizuho`/`smtrc`: HTTP 503、`sumai1`: HTTP 200 メンテ画面 0 img）。営業再開後に同一手順で再検証対象。

---

## 17. Flow 1 / Flow 2 根本不具合解消・教師フィードバック DB 永続化・閉ループ価格算定チューニング仕様 (Issue #2864)

E2E 本番点検で判明した両フローの根本不具合を解消し、教師信号の DB 永続化から ML 再学習・推論補正までを完全に接続する：

### 17.1 教師フィードバック DB 永続化 (`PickupTeacherFeedback`) & 閉ループ配線
1. **モデル & マイグレーション**:
   - `package/models/evaluation.py` に `PickupTeacherFeedback`（`db_table = "pickup_teacher_feedback"`）を定義し、`migrations/0091_add_pickup_teacher_feedback.py` を追加する。
   - `scripts/ops/import_teacher_feedback.py` に `--save-db` オプションを追加し、`evaluation_id` で重複排除（後勝ち）した上で `bulk_create(batch_size=200, update_conflicts=True)` により一括 upsert 永続化する（MySQL / SQLite 両互換、オフライン CSV 集計互換を維持するため Django 初期化は遅延インポート、Issue #2875）。
2. **日次誤差フィードバック実カラム修正 & 有界 PK チャンク読込 (`package/ml/training/daily_feedback.py`)**:
   - `load_previous_evaluation_feedback()` が存在しない `updated_at` / `actual_price` を参照していた不具合および `property_evaluation` フルスキャンによる MySQL Error 2013 を解消し、第一経路として `ViewerActiveProperty` の `evaluation_id` PK キーセットチャンク読込（5,000 件単位）を使用する（Issue #2875）。
   - `ViewerActiveProperty` が空・未同期の場合のみ、`PropertyEvaluation` の実カラム（`analyzed_at`, `price_man`, `first_stage_predicted_price`, `second_stage_predicted_price`, `prefecture`, `city`）に対して「`analyzed_at >= since` 有界 ID 取得（最大 20,000 件）→ `id__in` PK チャンク取得（2,000 件単位）」の 2 段階フォールバックを行う。
   - `normalize_ml_property_type()` で `invest_apartment`/`investment*` → `"apartment"`、`invest_kodate`/`investmentkodate` → `"kodate"` に統一し、エリアキー `f"{prefecture}_{city}"` を生成してエリア別残差補正を有効化する。
3. **教師ハードネガティブ重み付け & 選択バイアス安全な過大予測減衰補正**:
   - `load_teacher_feedback_records()` で `PickupTeacherFeedback` を読み込み、`build_teacher_hard_negative_error_map()` で `ML_OVERESTIMATE` / `REJECT` / `PASS` の乖離率を `error_feedback_map` へ統合し、`train.py` (`pipeline.py`) の `apply_error_feedback_weights()` で学習重みをブーストする。
   - `compute_teacher_price_bias_table(..., normalize_ptype=True)` の結果を `teacher_price_bias_corrections.joblib` として `artifacts.py` (`DAILY_FEEDBACK_METADATA_FILES`) 経由で永続化する。
   - `apply_teacher_overestimate_dampening(preds, asking_prices, teacher_factor)`: 選択バイアスによる全体歪みを防ぐため、`pred <= asking` は一切変更せず、`pred > asking` の割安予測テールのみ `asking + (pred - asking) * teacher_factor` へ平滑減衰する。
   - `model_registry.py` (`teacher_bias_factor`) および `predictor.py` (`_apply_bias_and_teacher_calibration`) により、`bulk_predict` / `bulk_predict_with_p10` / `predict_both_stages` のすべてで市場全体の `residual_bias_factor` と教師過大予測減衰補正を一貫適用する（P10 下限値も比率スケールして `p10 <= pt` を維持）。

### 17.2 Stage 2 画像特徴量 `NaN` 厳格維持（MySQL `NOT NULL` 既定値汚染防止）
- `package/ml/features/image_features.py` に `has_observed_stage2_image_analysis(analysis_status, visual_ext)` を追加し、`analysis_status != "completed"`（未解析）および `image_fetch_status == "no_images"`（無画像完了）は実測値なしと判定する。
- `package/ml/training/data_loader.py` の `_fetch_eval_cache_chunk()` 末尾に `analysis_status` を追加し、未解析・`no_images` 行の Stage 2 画像特徴量をすべて `NaN` に統一する（旧 9 列・24 列形式互換を維持）。
- `package/ml/evaluation/stage2_inference.py` の `build_image_analysis_dict_from_eval()` でも未解析・`no_images` 行は `{}` を返し、DB デフォルト値（`none` / `medium` / `tier_medium`）の推論混入を遮断する。

### 17.3 教師シート出力の有界化 & 優先順位修正
- `scripts/ops/export_pickups_to_sheet.py` の `_fetch_pickup_candidates()` は全 57 万行の `evaluation_id__in` 構築を廃止し、`ViewerActiveProperty` 側で `is_slack_notified` / `is_site_pickup` を先行取得した上で高割安候補のみ有界 ID 照合（`<= limit_scan`）で補完する。
- `package/ml/teacher_feedback.py` の `select_pickup_rows_for_export()` は Stage 2 完了済みフラグ（`_stage2_completed`）を各バケット最優先にソートし、純粋 Stage 1 通過候補（`is_slack_notified=False` かつ `is_site_pickup=False`）をフォールバックバケットとして保持する。

### 17.4 推薦クエリタイムアウト解消 (`send_recommendations.py`)
- `_fetch_recommendation_candidates()` の `fallback` クエリで巨大な `exclude(id__in=seen_ids)`（`NOT IN` 肥大化）を廃止し、`exclude(property_type__in=all_types)` に変更して Error 2013 を防止する。
- `TRACK_PRICE_DROP` の `PropertyPriceHistory` サブクエリに `recorded_at__gte=lookback_cutoff` を付与して走査範囲を有界化する。

---

## 18. Stage 1 補充枠の合計 200 件拡張・`pickup_source="stage1"`・SQL 既存 ID 除外 (Issue #2870)

Issue `#2864`（PR `#2865`）による有界クエリ化・`fallback_stage1_rows` 保持・`_stage2_completed` 優先ソートを継承しつつ、残る 3 点を補強する：

1. **合計上限（`slack_limit + site_limit = 200`）全体への Stage 1 補充 (`package/ml/teacher_feedback.py`)**:
   - `select_pickup_rows_for_export(..., total_limit=None)` は `slack` 枠が不足した場合（未出力 Slack 通知済み 0 件等）でも、`fallback_stage1_rows` から合計上限 `max_total = total_limit or (slack_limit + site_limit)` まで補充する。
   - `_is_stage2_completed()` は `_stage2_completed` / `is_stage2_completed` / `analysis_status == "completed"` を統一判定する。
2. **純粋 Stage 1 通過物件の `pickup_source` 明確化**:
   - `_resolve_pickup_source()` は `is_slack_notified=False` かつ `is_site_pickup=False`（`primary_pickup_track` 空）の行に `"stage1"` を付与する。
3. **SQL レイヤーでの既存出力済み ID 除外 (`scripts/ops/export_pickups_to_sheet.py`)**:
   - `_fetch_pickup_candidates(limit_scan=2000, existing_eval_ids=...)` は `primary_qs` と `extra_qs` の双方で `exclude(evaluation_id__in=existing_eval_ids)` を `[:limit_scan]` スライス前に適用し、`review_queue` が 2,000 行を超えても未出力上位物件を枯渇させない。

---

## 19. 画像解析 ML フロー・価格算定処理の全 7 課題一括解消仕様 (Issue #2904)

監査で検出された P0〜P2 の全 7 課題を根本解消し、本番再学習・E2E 検証まで一貫対応する：

1. **本番 `second_stage` モデル 4 種別の新画像特徴量再学習**:
   - `mansion` / `kodate` / `apartment` / `tochi` の全 4 種別を `STAGE2_IMAGE_*` 特徴量付きで `realestate-ml-pipeline-prod` により再学習し、GCS `ml_models/` の旧モデル（画像特徴量 `0/28`）を刷新する。
2. **`ensure_models_available()` 差分補完 & `ModelRegistry` 全 getter 自動同期 (`package/ml/inference/model_registry.py`)**:
   - ローカルに旧 `.joblib` が残存していても不足ファイルを GCS から差分ダウンロードできるよう `required_files` / `_SYNCED_MODEL_DIRS` を導入する。
   - `smearing` / `weights` / `location_encoder` / `p10_conformal_offset` / `residual_bias_factor` / `teacher_bias_factor` を含む全 getter および `preload()` で `_ensure_files()` を呼び出し、1 引数 monkeypatch 互換を維持する。
3. **教師フィードバック自動 DB 取込 & エリア別教師バイアス補正 (`terraform/cloud_run_job.tf`, `scripts/ops/run_ml_pipeline.py`, `package/ml/training/daily_feedback.py`)**:
   - `ml_pipeline_job` に `TEACHER_FEEDBACK_SHEET_ID` Secret を配線し、Step 3 再学習の直前に Step 1.9/5 として `import_teacher_feedback.py --save-db --include-imported` を耐障害実行する（`--skip-teacher-import` で抑止可）。
   - `load_teacher_feedback_records()` で `PropertyEvaluation` から `prefecture` / `city` をバッチ解決して `area_key` を付与し、`compute_teacher_price_bias_table()` でエリア別 Empirical-Bayes 補正テーブル `"areas"` を生成する。
4. **Stage 2 実 `second_stage_p10.joblib` 推論 & `ViewerActiveProperty` 即時同期 (`predictor.py`, `predict.py`, `stage2_inference.py`, `viewer_active_sync.py`, `run_stage2_image_batch.py`)**:
   - `bulk_predict_with_p10()` に `interior_scores` / `layout_scores` 引数を追加し、`bulk_predict_second_stage_with_p10()` を公開する。
   - `run_second_stage_prediction_for_evaluations()` は実 Stage 2 P10 予測値を用いて `p10_discount_pct` および `prediction_uncertainty_ratio` を更新する（旧 1 配列戻り値モック互換を維持）。
   - `sync_evaluations_to_viewer_active()` を追加し、`run_stage2_image_batch.py` の DB 反映直後にアクティブ物件を即時同期する。
5. **画像特徴量 `0` 値の保持 (`package/ml/features/image_features.py`)**:
   - `_to_nonneg_float()` を追加し、`img_flagpole_alley_length_m` / `img_parking_car_count` / `img_usable_flat_land_ratio` の `0`（駐車場 0 台・平坦地比率 0% 等）を `NaN` に潰さず保持する。
6. **「築20年」楽観補完廃止 & 極端外れ値隔離 (`parsers.py`, `investment_evaluator.py`, `anomaly_detector.py`, `record_builder.py`, `fetch_stage2_property_images.py`, `run_stage2_image_batch.py`)**:
   - `calculate_chikunen_feature()` は `tochi` で `(0.0, 1.0)` を返し、パース不能文字列でも保守値（木造/戸建 `38.0`・他 `30.0`, `is_chikunen_unknown=1.0`）を返す。
   - `investment_evaluator.py` の積算・融資計算は `_resolve_conservative_age()` を使用する（`parse_chikunen(..., default=20)` シグネチャ互換は維持）。
   - `anomaly_detector.py` に `MAX_VALID_LAND_AREA_M2 = 100_000.0` / `MAX_VALID_BUILDING_AREA_M2 = 50_000.0`（`area_outlier`）および `pred_man >= MAX_VALID_PRICE_MAN`（`prediction_divergence_outlier`）を追加し、`record_builder.py` で `is_anomaly=True` 時は `is_first_stage_passed=False` とし、Stage 2 取得・解析クエリに `is_anomaly=False` を徹底する。
7. **`api.py` インライン `tochi` 疑似スコア汚染防止 (`package/api/api.py`)**:
   - `_resolve_stage2_analysis_inputs()` の `tochi` 応答に `_deterministic_skip_image_ai: True` を付与し、`_apply_inline_stage2_analysis_result()` で疑似 `3.0` スコアの DB 保存および `analysis_status="completed"` 上書きを抑止する（Batch 側での実土地画像解析対象を維持）。

---

## 20. Stage 2 有効 P10 下限予測価格 SSOT 同期・差分自動修復仕様 (Issue #2917)

`PropertyEvaluation` は一次スクリーニング記録として `first_stage_p10_price` を保持しつつ、`stage2_inference.py` で `second_stage_predicted_price` / `prediction_uncertainty_ratio` / `p10_discount_pct` を更新する。下流参照が Stage 1 の `first_stage_p10_price` を無条件に読むことによる不整合（例: `predicted_price_man` は Stage 2 なのに `p10_price_man` や `p10_discount_pct` が Stage 1 のまま残存する問題）を、DDL マイグレーション不要の SSOT 解決関数と差分検知フィンガープリント拡張で根本解消する。

1. **有効 P10 算出 SSOT ヘルパー (`package/ml/viewer_field_helpers.py`)**:
   - `compute_effective_p10_price_man(first_stage_p10, second_stage_pred, uncertainty_ratio, first_stage_pred=None)` および `resolve_effective_p10_price_man(eval_rec)` を定義する：
     - **Stage 1 のみ**（`second_stage_predicted_price` が未設定または `<= 0`）: `first_stage_p10_price` をそのまま返す。
     - **Stage 2 完了**（`second_stage_predicted_price > 0`）:
       1. `prediction_uncertainty_ratio` が有効範囲（`0.0 <= unc <= 0.9999`）の場合: `clamped_unc = min(0.95, max(0.0, unc))` を用い、`raw = pred2 * (1.0 - clamped_unc)` を算出する（`raw >= 1.0` なら `float(round(raw))`、未満なら `round(raw, 1)`）。
       2. `prediction_uncertainty_ratio` が未設定/無効で、`first_stage_predicted_price > 0` かつ `0 < first_stage_p10_price <= first_stage_predicted_price` の場合: Stage 1 の不確実性比率 `(pred1 - p10_s1) / pred1` を `pred2` に適用する。
       3. それ以外で `first_stage_p10_price > 0` の場合: `min(p10_s1, pred2)` に上限クランプし、P10 が `second_stage_predicted_price` を上回らないことを保証する。
   - `_build_index_defaults()` は `resolve_effective_p10_price_man(eval_rec)` を使用し、`evaluation_ssot.py:populate_evaluation_ssot_fields()` 実行時も Stage 2 の `p10_discount_pct` を保持する。

2. **`ViewerActiveProperty` 同期 & フィンガープリント差分自動修復 (`package/ml/viewer_active_sync.py`)**:
   - `build_active_property_defaults()` は `p10_man = resolve_effective_p10_price_man(ev)` を格納し、Stage 2 完了行では `p10_discount_pct` も有効 P10 基準で整合算出する（`_resolve_active_p10_discount_pct()`）。
   - `_ActiveRowFingerprint` に `predicted_price_rounded` / `p10_price_rounded` / `p10_discount_rounded` を追加し、`_load_existing_active_fingerprints()` / `_scan_active_and_dirty_ids()` / `_has_valuation_drift()` を通じて `analyzed_at` 未更新の Stage 2 変化や既存不整合行を日次同期で自動検知・修復する。
   - `routes/viewer_api_routes.py:_serialize_evaluation()` は生の Stage 1 / Stage 2 個別フィールド契約を維持するため変更しない（本番 EstateScope は `ViewerActiveProperty` 経由のため自動修正される）。

3. **推奨通知・優先度スコア (`scripts/ops/send_recommendations.py`)**:
   - `_compute_p10_priority_bonus()` および `_build_recommendation_msg()` は `resolve_effective_p10_price_man(eval_rec)` を参照し、Stage 2 予測価格と同一基準の P10 下限価格で判定・通知する。

4. **Stage 2 推論時 P10 上限クランプ (`package/ml/evaluation/stage2_inference.py`)**:
   - `_apply_stage2_p10_fields()` で `p10_val > pred2` の推論結果を受け取った場合は Stage 1 不確実性へフォールバックせず `bounded_p10 = min(p10_val, pred2)` にクランプし、`prediction_uncertainty_ratio = 0.0` と整合 `p10_discount_pct` を保存する。

---

## 21. 価格改定時の P10 割安率・一次合否自動再計算および `second_stage_predicted_price=0` 汚染防止仕様 (Issue #2920)

本番 DB 調査により、`viewer_active_property` の全 `p10_discount_pct` 不整合 **1,487 / 1,487 件（100%）**・`property_evaluation` の **1,523 / 1,523 件（100%）** が「価格改定後・未再評価（`latest_price_changed_at > analyzed_at`）」で発生し、さらに `property_evaluation` に `second_stage_predicted_price = 0` のレガシー・推論失敗プレースホルダーが **20,067 件** 残存していることが確認された。以下で根本対処する：

1. **価格改定時の自動再計算 (`package/ml/evaluation_ssot.py`)**:
   - `_recompute_p10_and_stage1_pass_on_price_change(ev, new_man)` を追加し、`_apply_price_revision_to_eval()` 内で `ev.price_man = new_man` 更新直後に呼び出す。
   - **P10 割安率 (`p10_discount_pct`)**: `resolve_effective_p10_price_man(ev)` で有効 P10 価格（Stage 2 完了時は Stage 2 基準、未完了時は `first_stage_p10_price`）を取得し、`_compute_p10_discount_pct(new_man, eff_p10)` を再計算・設定する。
   - **一次合格フラグ (`is_first_stage_passed`)**: `is_anomaly=True` の場合は常に `False` を維持し、それ以外は `_check_first_stage_passed()` と同一基準（`first_stage_p10_price > 0` なら `first_stage_p10_price >= new_man`、なければ `first_stage_predicted_price >= new_man`）で再判定する（値上げによる陳腐化合格と値下げによる取りこぼしを双方防止）。
   - `touch_evaluations_price_changed()` の `bulk_update` 対象に `p10_discount_pct` と `is_first_stage_passed` を追加する。

2. **`ViewerActiveProperty` 同期時の常時再算出 (`package/ml/viewer_active_sync.py`)**:
   - `_resolve_active_p10_discount_pct(price_man, stored_p10_disc, p10_man)` は、Stage 2 / Stage 1 を問わず `price_man > 0` かつ `p10_man > 0` で `_compute_p10_discount_pct(price_man, p10_man)` が算出できる場合は常に算出値を優先し、算出不能（`None`）の場合のみ `stored_p10_disc` にフォールバックする。
   - `_ActiveRowFingerprint` の差分検知（`_has_valuation_drift()`）により、既存の陳腐化 `p10_discount_pct` 行も自動修復される。

3. **`second_stage_predicted_price <= 0` 汚染防止 (`package/api/api.py`, `routes/evaluation_routes.py`, `scripts/debug_tools/evaluate_all_properties.py`)**:
   - `package/api/api.py`: `_positive_stage2_price_or_none()` および `_has_valid_stage2_prediction()` を導入し、インライン Stage 2 推論で `price_stage2 <= 0` の場合は `None` を保存する。また既存評価のスキップ判定（L3285）は `is not None` ではなく `> 0` 判定とし、過去の `0` 汚染行が永久スキップされないようにする。
   - `routes/evaluation_routes.py`: `_lookup_cached_evaluation()` で `second_stage_predicted_price <= 0` を未算出とみなし `first_pred` にフォールバックする。
   - `scripts/debug_tools/evaluate_all_properties.py`: 非正 `pred2`（`<= 0`）を `None` として保存する。

---

## 22. `tochi` の旧 `築20年` 残存抑止・建物 ML 過大暴走 (>2.0x) ガード・区分木造異常遮断仕様 (Issue #2927)

Round 1〜4 反映後の教師フィードバック `PENDING` 142 件（2027-01-02 分）の実データ分析により、以下の 3 点が引き続き混入していたため根本抑止する：

1. **`tochi` の旧 `age_years`（`築20年`）残存抑止 (`package/ml/viewer_active_sync.py`, `package/ml/teacher_feedback.py`)**:
   - `viewer_active_sync.py`: `build_active_property_defaults()` で `property_type == "tochi"` の場合は `ev.age_years` の旧 DB 値をコピーせず常に `None` へ正規化する。
   - `teacher_feedback.py`: `_collect_spec_parts()` で `property_type == "tochi"` の場合は `age_years` が非 `None` でも `築{age}年` を出力しない。
2. **建物種別の極端な ML 過大暴走ガード (`package/ml/pickup_quality_guard.py`)**:
   - `MAX_BUILDING_ML_TO_PRICE_RATIO = 2.0` を定義し、`detect_extreme_ml_overestimate_risk(row)` を追加する。
   - 建物種別（`tochi` 以外）で `predicted_price_man > price_man * 2.0` の暴走予測を `extreme_ml_overestimate(X.XXx)` として `detect_pickup_quality_exclusion()` で共通遮断する。
   - `tochi` は Golden Set の `WATCH`（`evaluation_id=510249`, `2.59x`）を保持するため本上限の対象外とする。
   - 全 952 件の教師評価に対し、建物種別の暴走物件 **101 件**（うち `PENDING` 142 件中 **46 件**）を `WATCH` 誤遮断 **0 件（3/3 保持）** で遮断できることを確認済み。
3. **区分マンション木造誤パース異常遮断 (`package/ml/pickup_quality_guard.py`)**:
   - `has_anomalous_dscr_or_area()` で `property_type == "mansion"` かつ `structure` が `"W"` / `"木造"` の行を `anomalous_mansion_wood_structure` として遮断する（`PENDING` 142 件中 4 件、`WATCH` 誤遮断 0 件）。

---

## 23. 教師シート 3 レーン分離・`bus_access` 距離検算実効化・極端割高ガード仕様 (Issue #2934)

Precision（本番ピックアップ品質）と Recall（Stage 1 境界・取りこぼし監視）を分離評価しつつ、残存する `bus_access` 距離誤パースと極端割高物件を遮断する：

1. **教師評価シート 3 レーン分離 (`package/ml/teacher_feedback.py`, `scripts/ops/export_pickups_to_sheet.py`)**:
   - 既存 25 列（A〜Y）契約を維持したまま、`pickup_source`（C 列）で以下の 3 レーンを明確に分離する：
     - **A. 本番ピックアップ監査 (`pickup_audit`: `both` / `slack` / `site`)**: 品質ガードを通過した本番ピックアップ物件の適合率（Precision）を監査。
     - **B. Stage 1 ニアミス落ち (`stage1_near_miss`)**: 非ピックアップ物件のうち `p10_discount_pct` が `[-15.0, 10.0)` の境界付近物件を抽出し、過剰足切り（Recall 低下）を監視。
     - **C. 少量ランダム (`random_sample`)**: `is_anomaly=False` のアクティブ物件からランダム抽出し、選択バイアス防止・正例探索に活用。
   - `summarize_teacher_feedback()` および `render_feedback_markdown_report()` に `by_lane`（`pickup_audit` / `stage1_near_miss` / `random_sample` / `stage1_legacy`）集計を追加し、本番適合率が他レーンで希釈されないようにする。
   - `export_pickups_to_sheet.py` に `--near-miss-limit`（既定 70）/ `--random-limit`（既定 30）を追加し、`pickup_audit` 候補にも `detect_pickup_quality_exclusion()` を適用する。
2. **`bus_access` 距離検算の実効化 (`package/ml/pickup_quality_guard.py`)**:
   - `resolve_station_straight_distance_m(row)` を追加し、`station_straight_distance_m` 未設定時でも `latitude` / `longitude` と `station_lat` / `station_lng` が存在すれば Haversine 直線距離（m）を算出して `detect_walk_distance_mismatch()` を実効化する。
3. **極端割高ピックアップ遮断 (`package/ml/pickup_quality_guard.py`)**:
   - `detect_extreme_overpriced_pickup(row)` を追加し、`primary_pickup_track == "high_cf"` を除く物件で `p10_discount_pct < -50.0` または `price_man > predicted_price_man * 1.3` を `extreme_overpriced_pickup` として遮断する（Golden Set `WATCH` 3/3 保持）。

---

## 24. 補助一次評価経路の P10 基準・異常値除外 SSOT 統一仕様 (Issue #2933)

通常スケジュール外・既定無効の以下 3 経路に残存していた旧一次合否ルール（点予測 `pred >= ask`・異常値未除外）を共通ヘルパー `apply_stage1_prediction_fields()` へ統一し、全評価経路で 100% 同一の P10 基準・異常値除外 SSOT を強制する：

1. **共通ヘルパー (`package/ml/evaluation/record_builder.py`)**:
   - `_evaluate_anomaly_for_eval(ev, prop)` および `apply_stage1_prediction_fields(ev, asking_price_man, price_stage1, p10_stage1=None, prop=None)` を定義する。
   - `first_stage_predicted_price` / `first_stage_p10_price` / `prediction_uncertainty_ratio` / `p10_discount_pct` を設定し、`prop` 指定時は `evaluate_property_anomaly(prop, ev)` の結果（`is_anomaly` / `anomaly_reason`）を反映したうえで、`is_anomaly=True` なら `is_first_stage_passed = False` を強制し、非異常なら `_check_first_stage_passed(asking_price_man, price_stage1, p10_dec)` で判定する。

2. **インライン一次評価 (`package/api/api.py:_run_stage1_eval`)**:
   - `_predict_inline_stage1_with_p10()` を追加し、既定 `predict_first_stage` 利用時は `bulk_predict_first_stage_with_p10([item])` を呼び出して `first_stage_p10_price` / `prediction_uncertainty_ratio` を永続化する（カスタム `predict_first_stage` 注入互換を維持）。
   - `populate_evaluation_ssot_fields()` 実行後に `is_anomaly=True` の場合は `is_first_stage_passed = False` を強制保存し、返り値も `bool(eval_record.is_first_stage_passed)` を返す。

3. **手動再評価スクリプト (`scripts/ops/fast_reevaluate_evaluations.py`)**:
   - チャンク処理ヘルパー `_reevaluate_chunk()` を抽出し、`bulk_predict_first_stage_with_p10` と `apply_stage1_prediction_fields()` を用いて `first_stage_predicted_price` / `first_stage_p10_price` / `prediction_uncertainty_ratio` / `p10_discount_pct` / `is_anomaly` / `anomaly_reason` / `is_first_stage_passed` を一括更新する（`EVAL_DB_WRITE_BATCH_SIZE` と既存モック互換を維持）。

4. **異常予測修復スクリプト (`scripts/maintenance/repair_anomalous_predictions.py`)**:
   - `bulk_predict_first_stage` 未パッチ時は `bulk_predict_first_stage_with_p10()` を呼び出し、`apply_stage1_prediction_fields()` を通じて上記 7 列を含む更新を適用する（既存テストの `bulk_predict_first_stage` パッチ互換を維持）。


---

## 25. 意味的ズレベクトル ($\vec{\Delta}_i = (\vec{\Delta}_{\text{axis}}, \vec{\Delta}_{\text{sem}})$) 継続フィードバックループ仕様 (Issue #2940)

固定 4 層・5 カテゴリ分類では表現できない複合要因および未知の失敗パターンを継続的に評価・還元するため、教師評価行ごとに「モデルの見立て − 教師の見立て」の意味的ズレそのものを二重連続ベクトルとして保持・更新する：

1. **二重連続ズレベクトル (`package/ml/teacher_residual_vector.py`)**:
   - **$\vec{\Delta}_{\text{axis}}$ (12 ドメイン意味軸・符号付き)**:
     `location_anchor`, `station_access`, `scale_area`, `age_earthquake`, `structure_units`, `legal_rights`, `fixed_cost_hoa`, `macro_demand`, `land_shape_hazard`, `visual_condition`, `yield_cashflow`, `input_integrity` の 12 軸。LightGBM `pred_contrib=True`（TreeSHAP）寄与比率（35%）と教師マルチタグ・主因・要約キーワード配分（65%）を統合し、最新予測対数残差 $r_i = \mathrm{clip}(\ln(\hat{y}_i^{\text{latest}} / y_i^{\text{teacher}}), -2.5, 2.5)$ を掛ける。
   - **$\vec{\Delta}_{\text{sem}}$ (768 次元・Gemini Embedding 差分)**:
     `gemini-embedding-001`（`output_dimensionality=768`, `task_type="SEMANTIC_SIMILARITY"`）で `model_view_text` と `teacher_view_text` を埋め込み、**手動 L2 正規化**後に $\mathrm{L2Norm}(\mathbf{e}_{\text{model}} - \mathbf{e}_{\text{teacher}}) \times |r_i|$ を算出する。`content_hash` ベースの増分キャッシュにより再計算コストを抑え、API キー不在・エラー時は軸ベクトル単体へ安全にフォールバックする。
   - **連続クリーン重み $w_{\text{clean}}(i) \in [0.05, 1.0]$**:
     `input_integrity`（パース不良）や Stage 1 未解析の `visual_condition` 比重に応じて滑らかに減衰させ、非 ML 起因のノイズが数値補正を歪めることを防止する。
   - **決定的クラスタリング・前回比比較・k-NN 近傍検索**:
     $|r_i| \ge 0.15$ の顕著残差を正規化空間でコサイン・セントロイドクラスタリングし、残差エネルギー $\sum |r_i|$ 降順で集約。前回スナップショットとの軸別エネルギー比較により `IMPROVED` / `REGRESSED` / `STABLE`（副作用含む）を検知する。将来の動的 Few-Shot・局所慎重化のため `query_similar_residual_neighbors()` を提供する。

2. **非振動・生 OOF 基準 ＆ 連続クリーン重みフィードバック (`ensemble.py`, `daily_feedback.py`, `pipeline.py`, `artifacts.py`)**:
   - `TrainedEnsemble` に未ダンピングの `oof_pred_prices` を保持し、`train_property_type()` で `first_ensemble` 学習直後に URL 照合した `raw_oof_predicted_price_man` 優先・指数時間減衰（既定半減期 90 日）・`clean_ml_weight` 重み付き中央値で `teacher_price_bias_corrections.joblib` を更新する（既存呼び出し互換を維持）。
   - `load_teacher_feedback_records()` は `evaluation_id` / `exported_date` / `reason_tags` / `teacher_summary` / `suggested_rule` および `PropertyEvaluation` 最新有効予測価格（`latest_ml_predicted_price_man` / `latest_eval_stage`）を付与する。
   - `build_teacher_hard_negative_error_map()` は `latest_ml_predicted_price_man` を優先参照し、`clean_ml_weight` を乗算して `PARSER` 起因ノイズへの過学習を抑制する。
   - `DAILY_FEEDBACK_METADATA_FILES` に `teacher_residual_vectors.joblib` を追加し、GCS `ml_models/` と自動同期する。

3. **スプレッドシート拡張・自動同期・破損修復 (`teacher_feedback.py`, `scripts/ops/sync_teacher_residual_vectors.py`, `run_ml_pipeline.py`)**:
   - `GoogleSheetsClient` に `get_spreadsheet_metadata()` / `ensure_sheet_tab()` / `batch_update_ranges()` を追加。既存 25 列契約（`A〜Y`）および教師入力・診断列（`R〜AA`）は絶対に上書きしない。
   - `review_queue` を 34 列へ拡張し、システム自動同期列 **`AB〜AG`**（`latest_eval_stage`, `latest_ml_pred_man`, `latest_p10_discount_pct`, `latest_gap_vs_teacher_pct`, `residual_vector_top_axes`, `residual_cluster_and_weight`）および新規 **`residual_clusters`** タブ（12 意味軸の前回比推移表＋自動発見クラスタ表）を日次更新する。
   - `--repair-sheet-bugs` 指定時のみ、旧 `#2920` バグ破損セル（`ml_predicted_price_man <= 0` の J/K 列、価格改定ズレの K 列）および `summary_kpi` の `stage1` / `stage1_near_miss` / `random_sample`・最新残差 KPI 行を安全に修復する。
   - `run_ml_pipeline.py` の Step 5 後に `_maybe_run_teacher_residual_vector_sync()` を配線する（`TEACHER_FEEDBACK_SHEET_ID` 設定時かつ `--skip-teacher-import` 未指定時）。

4. **実運用ハードニング (Issue #2944)**:
   - **TreeSHAP アンラップとジオコーディング抑制**: `AnchorResidualEstimator` は `pred_contrib=True` 非対応のため、`_fill_group_shap()` では `base_estimator` をアンラップして呼び出す（`align_features` 失敗時も `base_est` へフォールバック）。あわせて `_compute_lgbm_shap_axis_map()` 実行中は `ALLOW_ONDEMAND_OPEN_GEO="0"` を一時適用して `try/finally` で復元する。
   - **Gemini 埋め込みペーシングと部分キャッシュ保持**: Free Tier 制限（100 テキスト/分）に合わせ、高残差優先ソート・45 件（90 テキスト）/62 秒チャンク間ペーシング・`retryDelay` / `retry in Xs` 解析による 429 待機（最大 4 回）・`--max-new-embeddings`（既定 90、`0` で無制限）・`--embedding-batch-interval-sec`（既定 62.0）を備える。途中エラー時も成功済みチャンクの `unit_diff_cache` を保持して返却し、GCS 上の既存 `teacher_residual_vectors.joblib` を事前同期して増分蓄積する。
   - **`summary_kpi` 数式シフト防止・自動修復**: `GoogleSheetsClient.read_values()` に `value_render_option` を追加。`_apply_sheet_updates()` では `repair_sheet_bugs` より先に `ensure_sheet_tab("review_queue", min_cols=34)` を実行し、`_build_summary_kpi_repair_updates()` は `value_render_option="FORMULA"` で既存数式を検証して `AL2:AL` 等へシフトした行を `review_queue!AE2:AE` へ修復する。

