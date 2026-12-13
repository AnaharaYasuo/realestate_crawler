# Python 依存パッケージ整合性仕様 (`src/crawler/requirements.txt`)

## 概要
Remote Agents クラウド環境およびクリーンな Linux 環境で `pip install -r src/crawler/requirements.txt` が依存解決エラー（`ResolutionImpossible`）なく完了するためのバージョン整合ルールを定義する（Issue #2149）。

## 必須ピン制約
1. **`python-dateutil`**: `botocore==1.44.9` が要求する `python-dateutil<3.0.0,>=2.1` を満たすため、`2.9.0.post0`（3.0.0 未満）に固定する。
2. **`tenacity`**: `google-genai==3.3.0` が要求する `tenacity<9.2.0,>=8.2.3` を満たすため、`9.1.4`（9.2.0 未満）に固定する。
3. **`pydantic-core`**: `pydantic==2.14.3` と厳密一致する `2.50.4` に固定する。

## 検証基準
- `pip install --dry-run -q -r src/crawler/requirements.txt` が終了コード 0 で完了すること。
- `src/crawler/tests/unit/test_requirements_pins.py` が合格すること。
