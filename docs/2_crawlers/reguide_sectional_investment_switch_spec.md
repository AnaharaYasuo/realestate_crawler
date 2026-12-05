# RE-Guide 投資用区分マンションの種別スイッチ除外仕様 (Issue #2015)

## 1. 背景・課題
RE-Guide（`re-guide.jp/investment/`）は収益物件専門ポータルであり、一棟アパート・一棟マンションだけでなく投資用区分マンション（タイトル例: `投資用マンション(区分)`）も単一モデル `ReguideInvestment` / `ReguideInvestmentParser`（`property_type = "investment"`）で管理している。

従来、`BaseParser._maybe_switch_parser()` において `PropertyTypeDetector.detect()` が投資用区分マンションを `mansion` と判定した場合、`re-guide.jp` には独立した `mansion` パーサーが存在しないため `IncompatiblePropertyTypeException` が送出され、対象物件の大部分がスキップされる問題が発生していた。

## 2. 仕様
- `BaseParser._maybe_switch_parser()` において、URL に `re-guide.jp/investment/` を含み、かつ `self.property_type == "investment"` かつ `detected_type == "mansion"` の場合はパーサー切り替えを行わず、`ReguideInvestmentParser` をそのまま維持する。
- これにより、投資用区分マンションを `ReguideInvestment` として正常にパース・更新する。

## 3. 検証
- 単体テスト: `src/crawler/tests/unit/test_reguide_investment_compatibility.py` に `test_reguide_maybe_switch_parser_sectional_investment_mansion` を追加。
- 実HTML検証: `https://re-guide.jp/investment/420069/` 等の実ページで `IncompatiblePropertyTypeException` が発生せず正常パースされることを確認。
