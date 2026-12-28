---
name: estatescope-dads-design-system
description: 'デジタル庁デザインシステム（DADS β版 v2.18.5）を継承した EstateScope ローカルデザインシステム（トークン、WCAG 2.2 AA アクセシビリティ不変制約、Dense 比較テーブル、投資分析独自コンポーネント、Figma 5画面同期規約）を強制・適用するスキルです。EstateScope の UI 設計・Figma 編集・フロントエンド実装・デザインレビュー時に必ず参照してください。'
---
# EstateScope ローカルデザインシステム（DADS v2.18.5 継承）

## 1. 継承関係（Architecture）
- **継承元（親）**: デジタル庁デザインシステム（DADS β版 v2.18.5 / `@digital-go-jp/design-tokens@2.1.0` / `@digital-go-jp/tailwind-theme-plugin@2.0.0`）
- **継承先（子＝画面の唯一の正本）**: EstateScope ローカルデザインシステム（v1.0.0）
- **正本ファイル（SSOT）**:
  - トークン JSON: `config/design_system/estatescope_dads_tokens.json`
  - CSS / Tailwind v4 テーマ: `config/design_system/estatescope_dads_theme.css`
  - Figma Variables 同期スクリプト: `config/design_system/figma_sync_estatescope_dads.js`
  - 対象 Figma ファイル: `5mz0A5nzt3RctsNkGUNYeJ`（`EstateScope × realestate_crawler Wireframes` / Collection `VariableCollectionId:4:2`）

## 2. 絶対に変更してはならない DADS 不変制約（Immutable Accessibility Invariants）
1. **コントラスト比（WCAG 2.2 AA / JIS X 8341-3:2016）**:
   - テキストと背景: **`4.5:1` 以上**（白背景では DADS `solid-gray-536 (#767676)` より薄い文字色禁止。EstateScope 標準の補助テキストは `solid-gray-600 (#666666)` = `5.74:1`）。
   - 枠線・区切り線・アイコン等の非テキスト要素: **`3.0:1` 以上**（白背景上は `border/default: #949494` = `3.03:1`、キャンバス `#f2f2f2` 上は `border/canvas: #7f7f7f` = `3.55:1`）。
   - **影のみカード禁止**: ドロップシャドウだけでなく必ず `3.0:1` 以上の枠線を併用する。
2. **フォーカスインジケーター固定**:
   - キーボード操作時の **`Black (#000000)` + `Yellow-300 (#ffd43d)` の 2 重構造** をいかなる場合も変更してはならない。
3. **セマンティック色相の意味保存**:
   - 緑＝合格/お宝（`pass`）、黄/橙＝指値準合格/要注意（`warn`）、赤＝不合格/異常値隔離/地雷リスク（`danger`）、グレー＝中立情報（`info`, 枠線 `#767676`）の対応を逆転させない。
4. **操作性・色覚多様性・強制カラーモード**:
   - ボタン・タブ・入力などの操作ターゲットは **`44×44 CSS px` 以上**。
   - 本文・フォームラベルは **`16px` 基準**（読み物本文の行高 `1.5` 以上）。
   - フォームの必須ラベルは接頭辞 **`※`**（U+203B）、エラーテキストは接頭辞 **`＊`**（U+FF0A）を必ず付与。
   - リンクは青 `#00118f`（訪問済 `#5109ad`）＋ **下線必須**。
   - アイコンは必ず可視ラベルと併用する（アイコン単体ボタン禁止）。
   - `@media (forced-colors: active)` でも境界・フォーカスが判別できる実装を維持する。

## 3. EstateScope ローカル拡張ルール（Local Overrides & Extensions）
- **キーカラー**: DADS `light-blue` 深色軸を採用（`brand/primary: #00428c`, hover `#00316a`, active `#00234b`, secondary `#0055ad`, surface-subtle `#f0f9ff`）。
- **数値・比較テーブル**:
  - 利回り・P10割安度・価格・CF・DSCR などの数値は必ず `font-variant-numeric: tabular-nums`（`.es-numeric`）を適用し桁を揃える。
  - 比較ボード（画面04）は DADS 公認の **Dense テーブル**（`text-dns-14N-130` / セル結合なし / ストライプ時も枠線コントラスト `3:1` 以上）を使用する。
- **独自コンポーネント規約**:
  - `P10割安度バッジ`: 枠線付きピル＋数値ラベル＋状態テキスト（色のみ依存禁止）。
  - `異常値隔離バナー/カード`: DADS 通知バナー準拠（`danger` または `info` 枠線 `>= 3:1` ＋理由テキスト明示）。
  - `3段階ストレステスト表` / `価格×P10散布図`: 凡例・プロット点は「色＋形状」の併用で色覚多様性に対応。
- **情報設計（IA）原則**:
  - メインナビは投資判断 5 画面に集中させ、アカウント管理・API 連携は必ず **`設定 > システム・管理者`** 配下に分離する。

## 4. 画面別チェックリスト（Figma 5 画面）
| 画面 | Node ID | DADS ローカル適用チェック |
|---|---|---|
| 01_Mobile_事前条件＆融資前提設定 | `5:3` | ラベル `16px`、必須 `※`、エラー `＊`、44px タップ領域、選択肢5件以下はラジオボタン優先 |
| 02_Mobile_毎日の一次仕分けフィード | `5:110` | キャンバス上カード枠 `#7f7f7f` (`3.55:1`)、異常値隔離バッジ枠 `>= 3:1`、下部3択ボタン `>= 44px` |
| 03_Mobile_即席セカンドオピニオン | `5:207` | URL 入力フォーム `16px`・フォーカス枠、3段階ストレステスト表に `tabular-nums` |
| 04_Desktop_買い付け候補の比較・決裁ボード | `6:39` | DADS `Dense` 比較テーブル（セル結合禁止）、横並び数値 `tabular-nums`、CTA `#00428c` |
| 05_Desktop_相場観・割安分布＆市場の答え合わせ | `7:68` | KPI 4項目カード枠 `>= 3:1`、散布図の色＋形状凡例、ログ一覧 `Dense` 適用 |

## 5. 実装・同期手順
1. **フロントエンド（Tailwind CSS v4 + React）**:
   ```bash
   npm install @digital-go-jp/design-tokens @digital-go-jp/tailwind-theme-plugin
   ```
   ```css
   @import 'tailwindcss';
   @import '@digital-go-jp/tailwind-theme-plugin/v4';
   @import './estatescope_dads_theme.css';
   ```
2. **Figma 同期**:
   - Figma MCP (`use_figma`) が利用可能なときは `config/design_system/figma_sync_estatescope_dads.js` を `fileKey: "5mz0A5nzt3RctsNkGUNYeJ"` に対して実行し、`Wireframe Tokens`（Collection `4:2`）を一括更新する。
3. **機械検証（必須）**:
   - トークンや CSS 変更時は必ず `pytest src/crawler/tests/unit/test_estatescope_design_system.py` を実行し、全コントラスト比と DADS 不変条件が合格することを確認する。
