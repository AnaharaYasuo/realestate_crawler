# クローラー欠落チェック・バリデーション標準仕様（Layer 1〜5 SSOT）

本ドキュメントは、`realestate_crawler` における全サイト・全物件種別共通の **データ欠落チェックおよび妥当性バリデーション（Layer 1〜5）** の正本（SSOT）である。  
既存クローラーおよび新規追加するすべてのサイト・種別は、本番稼働時・全件テスト時のいずれにおいても本仕様と同等以上のチェックを必ず通過しなければならない。

---

## 1. 5層バリデーション体系

```
HTML取得 ➔ _parsePropertyDetailPage()
  │
  ├─ [Layer 1] ParserBase.clean_parsed_item() -> validate_extracted_fields()
  │              種別別必須スペック抽出検証 ([PARSER_EXTRACTION_ERROR])
  │
  ├─ [Layer 2] ParserBase.validate_required_fields()
  │              厳格必須ゲート (price / address 欠落時は LoadPropertyPageException)
  │
  ├─ [Layer 3] ParseDetailPageAsyncBase._save_item_record() -> item.full_clean()
  │              Django モデルスキーマ・型・桁数・max_length 検証
  │
  ├─ [Layer 4] tag_property_integrity() -> PropertyDataValidator.validate_property()
  │              統一データ品質・欠落・異常値バリデータ (NG時は Auto-Heal / needs_recrawl)
  │
  └─ [Layer 5] compute_field_fill_rates() / validate_property_batch()
                 バッチ充填率・異常値率・駅不明率ドリフト監視
```

---

## 2. 各層の対象項目・検証ルール詳細

### Layer 1: 種別別スペック抽出検証（`ParserBase.validate_extracted_fields`）
- **実装**: `src/crawler/package/parser/baseParser.py`（`EXPECTED_SPEC_FIELDS_BY_TYPE` / `validate_extracted_fields`）
- **実行タイミング**: `clean_parsed_item(item)` 内で自動実行。不備がある場合は `[PARSER_EXTRACTION_ERROR]` を構造化ログ出力。

| 物件種別 | 検証対象項目 | 判定ルール |
| :--- | :--- | :--- |
| `mansion` | `price`, `address`, `senyuMenseki`, `madori`, `chikunengetsuStr`, `kouzou`（モデル定義時） | 数値項目は `None` / 空文字 / `<= 0` で NG。文字列項目は `None` / 空文字 / `"none"` / `"null"` で NG |
| `kodate` | `price`, `address`, `tochiMenseki`, `tatemonoMenseki`, `madori`, `chikunengetsuStr`, `kouzou` | 同上（建築中・未完成物件は `tatemonoMenseki` / `chikunengetsuStr` 免除） |
| `tochi` | `price`, `address`, `tochiMenseki` | 同上 |
| `investment` | `price`, `address`, `grossYield`, `annualRent`（または `monthlyRent`）, `kouzou` | `annualRent` / `monthlyRent` はいずれかが `> 0` であること |

> **補足**: 面積数値フィールド（`senyuMenseki` / `tochiMenseki` / `tatemonoMenseki`）が空の場合、`*Str` から `converter.parse_menseki` で自動フォールバック再パースを試行した上で判定する。

---

### Layer 2: 厳格必須フィールドゲート（`ParserBase.validate_required_fields`）
- **実装**: `src/crawler/package/parser/baseParser.py`（`validate_required_fields`）
- **実行タイミング**: `parsePropertyDetailPage()` の最終ゲート。
- **検証対象**:
  - `price`: `None` または `<= 0` で NG
  - `address`: 空文字で NG
- **NG 時挙動**: `LoadPropertyPageException` を送出し、不正レコードの DB 保存を強制ブロック。

---

### Layer 3: Django モデルスキーマ検証（`item.full_clean()`）
- **実装**: `src/crawler/package/api/api.py`（`ParseDetailPageAsyncBase._save_item_record`）
- **実行タイミング**: DB 保存（`item.save()`）直前。
- **検証対象**: モデル定義の全フィールド（`null=False` / `blank=False` / `max_length` / `DecimalField` 桁数・小数桁 / 日付型）。
- **NG 時挙動**: `ValidationError` を捕捉して保存をスキップし、対象 URL の生 HTML をエラー証跡として保存。

---

### Layer 4: 統一データ品質・欠落バリデータ（`PropertyDataValidator.validate_property`）
- **実装**: `src/crawler/package/utils/data_validator.py`（`PropertyDataValidator.validate_property` / `tag_property_integrity`）
- **実行タイミング**: DB 保存直後に全件自動実行。1件でも NG なら `PropertyEvaluation` に `needs_parser_fix=True`, `needs_recrawl=True`, `heal_status="detected"` を付与し、Auto-Heal 対象化する。

| カテゴリ | 対象項目 | 検証ルール・閾値 |
| :--- | :--- | :--- |
| **共通必須** | `propertyName` | 空・`-`・`None`・`nan` を NG |
| **共通必須** | `address` | 空を NG ＋ 担当店舗・ビル階数住所の誤抽出（`〒...ビル/階` 等）を NG |
| **共通必須** | 交通（`traffic`, `station1`, `railway1`, `busStation1`）＋ **所要時間** | 居住用・土地で交通名未抽出、または徒歩/バス所要時間（数値・`徒歩`/`バス`/`分`/`m`/`km` 表記）未抽出を NG |
| **価格妥当性** | `price` | 一般物件: `100万円 〜 50億円`（築40年超マンション: `50万円〜`、山林・借地・投資区分等: `1万円〜`） |
| **面積妥当性** | `senyuMenseki` / `tochiMenseki` / `tatemonoMenseki` | マンション: `> 10㎡`（狭小7〜10㎡特例あり）、その他: `> 5㎡`。居住用は `<= 10,000㎡`（大敷地戸建特例あり） |
| **平米単価** | `price / area` | `1,000円/㎡ 〜 5,000万円/㎡`（低廉地目・大敷地特例あり） |
| **築年妥当性** | `chikunengetsu` / `chikunengetsuStr` | 戸建: `1850年 〜 現在年+5年`、その他: `1900年 〜 現在年+5年` |
| **`mansion` 固有** | `senyuMenseki`, **所在階（`kaisu`等）**, `madori`, `chikunengetsu` | 専有面積 `> 0`、**所在階が非空かつ総階数のみ（例:「地上7階」）でないこと**、間取り・築年月が非空 |
| **`kodate` 固有** | `tatemonoMenseki`, `tochiMenseki`, `madori`, `chikunengetsu` | 建物面積 `> 0`、土地面積 `> 0`、間取り・築年月が非空（未完成・建築中は築年月免除） |
| **`tochi` 固有** | `tochiMenseki`, **`kenpei`（建ぺい率）**, **`youseki`（容積率）** | 土地面積 `> 0`。モデルに `kenpei` / `youseki` が定義され低廉地目でない場合、未抽出を NG |
| **`investment` 固有** | `grossYield` / `yieldRate` | `0% 〜 100%`（1,000万円未満の低廉投資物件のみ上限 `1,000%`） |

---

### Layer 5: バッチ充填率・ドリフト監視（`compute_field_fill_rates` / `validate_property_batch`）
- **実装**:
  - `src/crawler/package/utils/job_metrics.py`（`compute_field_fill_rates`）
  - `src/crawler/package/validation/data_contract.py`（`validate_property_batch`）
- **監視項目**:
  - 基本監視フィールド: `propertyName`, `price`, `address`, `station1`, `railway1`, `railwayWalkMinute1`
  - 種別別主要スペック: 専有/土地/建物面積、間取り、築年月、所在階、構造、管理費、修繕積立金、用途地域、建ぺい率、容積率、利回り、年間賃料
- **契約閾値（デフォルト）**:
  - 必須項目充填率 `>= 70%`（新規サイト受け入れ基準は主要スペック `>= 90%`、元サイト欠損を除く）
  - 異常値率 `<= 10%`
  - 駅名不明率 `<= 30%`

---

## 3. 新規サイト・パーサー変更時の必須検証手順

新規サイトのオンボーディングやパーサー改修時は、ユニットテスト・`test_live_crawl_guarantee.py` に加え、実サイト HTML に対して **Layer 1〜5 すべて**（`clean_parsed_item` → `validate_extracted_fields` → `validate_required_fields` → `item.full_clean(exclude=["pageUrl"], validate_unique=False)` → `PropertyDataValidator.validate_property` → `compute_field_fill_rates`）を実行し、パーサー由来の欠落が 0 件であることを確認してから PR を仕上げること。
