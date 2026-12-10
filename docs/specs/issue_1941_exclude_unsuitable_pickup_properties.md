# Issue #1941: 割安物件ピックアップにおける不適格物件（借地・再建築不可・駅遠・田舎）のプログラム／AI双方での除外仕様

## 1. 背景・目的
割安物件のピックアップ（お宝物件リコメンド配信: `send_recommendations.py` および AI 定性評価: `report_generator.py`）において、表面上の割安率や利回りが高く見えるものの実需・投資上の流動性や融資適格性に重大な難がある以下4類型の物件を、**プログラムでの一次スクリーニング**と**AIでの二次スクリーニング・定性評価**の双方で確実に除外する。

1. **借地権物件**（旧法借地権・新法借地権・定期借地権・賃借権・地上権・転借地・底地等）
2. **再建築不可物件**（再建築不可・建築不可・建替不可・無道路地・未接道・43条但し書き等）
3. **駅距離が遠い物件**（最寄り駅徒歩15分以上、全経路バス利用、または車移動前提）
4. **田舎・過疎エリアの物件**（最寄り駅の1日乗降客数1万人未満／非公開・データなし、または郡部・村エリア）

---

## 2. プログラムでのピックアップ制限（Stage 1: `send_recommendations.py`）

`_evaluate_candidate(eval_rec, prop)` において、既存の `is_bus_access_property` / `is_excessive_walk_minutes` / `is_depopulated_station_area` に加え、以下の判定関数を適用して除外する。

### 2.1 借地権物件の除外 (`is_leasehold_property(prop)`) (Issue #1941, #2096)
- 検査対象フィールド: `tochiKenri`, `tochikenri`, `landRight`, `kenri`, `propertyName`, `title`, `name`, `bukkenName`, `chidaiStr`, `other`, `biko`, `comment`, `remarks`, `catchCopy`, `appealPoint`
- 月額地代チェック: `chidai`（数値・円）が正の値（`> 0`）である物件は借地権物件として除外する。
- 除外キーワード（正規表現）: `定期借地`, `旧法借地`, `新法借地`, `転借地`, `借地権`, `借地`, `賃借権`, `地上権`, `定期地上`, `普通地上`, `旧法地上`, `新法地上`, `定期賃借`, `普通賃借`, `旧法賃借`, `新法賃借`, `一般定期`, `事業用定期`, `建物譲渡特約付`, `底地`（「権」を省略したサイト表記も網羅する）
- 誤検知防止: 「借地権なし」「借地ではありません」「所有権（借地権なし）」等の否定表現、および `tochiKenri` が明示的に `所有権` のみかつ `chidai` が未設定または `0` である場合は除外しない（ただし備考等に明確な借地記載がある場合は除外）。

### 2.2 再建築不可物件の除外 (`is_non_rebuildable_property(prop)`)
- 検査対象フィールド: `setsudou`, `saikenchiku`, `title`, `name`, `bukkenName`, `other`, `biko`, `comment`, `remarks`, `catchCopy`, `appealPoint`, `hourei`
- 除外キーワード（正規表現）: `再建築不可`, `建築不可`, `建替不可`, `建て替え不可`, `建替え不可`, `再建築できません`, `再建築はできません`, `無道路地`, `未接道`, `接道義務.{0,6}(満たさ|不適合|なし)`, `43条但し書き`, `43条ただし書き`, `43条2項`
- 誤検知防止: 「再建築可」「再建築可能」は除外しない。

### 2.3 駅距離が遠い物件の除外強化 (`is_excessive_walk_minutes(prop)`)
- 既存仕様: 最寄り駅徒歩15分以上（`> MAX_RECOMMEND_WALK_MINUTES = 14`）は除外。
- 強化仕様: 徒歩分数が取得できず、アクセス情報（`traffic` や `railwayWalkMinute*Str`）に「車○分」「自動車○分」等の車移動前提表記が含まれる場合も駅遠として除外する。

### 2.4 田舎・過疎エリアの除外 (`is_rural_area_property(prop)` + `is_depopulated_station_area(prop)`)
- 既存仕様: 最寄り駅の1日乗降客数 `10,000` 人未満（またはデータなし・非公開）は除外。
- 強化仕様 (`is_rural_area_property(prop)`):
  - 所在地（`prefecture`, `city`, `address`, `shozaichi`）に郡部・村（例: `○○郡`, `○○村`）が含まれる場合は田舎・過疎エリアとして除外する（`○○市` や `東京都○○区` に含まれる町名・大字は誤検知しない）。

---

## 3. AIでのピックアップ制限（Stage 2: `report_generator.py` & `send_recommendations.py`）

DBの正規化カラムに現れない「物件詳細Webページ本文 (`site_text`)」に借地・再建築不可・駅遠・田舎の記載があるケースも含め、AI定性評価および最終配信段階で二重に遮断する。

### 3.1 プロンプト制限 (`report_generator.py`: `_build_rag_prompt`)
- AI鑑定プロンプトに「ピックアップ除外判定ルール」を明記する。
  - 借地権・再建築不可・駅距離が遠い（徒歩15分以上／バス便／車移動前提）・田舎／過疎エリア（乗降客数1万人未満／郡部・村・需要希薄地）のいずれかに該当する場合：
    - `"exclude_from_pickup": true`
    - `"exclude_reason": "<具体的な該当理由>"`
    - `investment_rating` は `"B"`、`capital_gain_score` は `20` 以下に制限する。

### 3.2 Web本文 (`site_text`) のプログラム補完判定 (`report_generator.py`)
- Gemini の応答に `exclude_from_pickup` が `false` または未設定であっても、取得した `site_text` に明確な借地・再建築不可の記載が検出された場合は `report_data["exclude_from_pickup"] = True` および `exclude_reason` を自動付与する。

### 3.3 Stage 2 配信スキップ (`send_recommendations.py`) (Issue #1941, #2096)
- `send_recommendations()` の配信ループにおいて、`cached_rep.get("exclude_from_pickup")` が真（`True`）の物件は Slack 配信をスキップし、除外件数・理由をログに記録する。
- さらに、DBに既保存の `eval_rec.ai_evaluation_summary` が存在し今回新規にレポート生成を行わなかった場合（`cached_rep` が `None` の場合）でも、保存済みレポート本文（JSONまたは文字列）に `exclude_from_pickup: true` または借地権・定期借地権・定期地上権等の除外キーワードが含まれている場合は同様に Slack 配信をスキップする。
- 全候補が AI 除外によってスキップされた場合は「配信失敗（Slack API障害等）」ではなく正常な除外（`dispatch_all_failed = False`）として扱う。

---

## 4. テスト計画
- `src/crawler/tests/unit/test_issue_1941_exclude_unsuitable_pickup.py` を新規作成し、以下を網羅する：
  - 借地権（`tochiKenri="借地権"`, `定期借地権`, `賃借権`, `地上権`, 備考欄記載、所有権は通過）
  - 再建築不可（`setsudou="再建築不可"`, 備考欄「建築不可」「43条但し書き」「無道路地」、通常接道・再建築可能は通過）
  - 駅遠（徒歩15分以上、バス利用のみ、車10分、徒歩10分は通過）
  - 田舎エリア（郡部・村の住所、乗降客数1万人未満駅、都市部・主要駅は通過）
  - AIプロンプトに除外ルールおよび `exclude_from_pickup` 出力要件が含まれること
  - `generate_professional_and_danchou_report` が AI の `exclude_from_pickup: true` および `site_text` の借地・再建築不可検出を反映すること
  - `send_recommendations()` が `exclude_from_pickup: True` の物件を Slack 配信からスキップし、全件AI除外時に誤アラートを出さないこと
