# ML 特徴量名キャッシュのメモリ再利用安全化仕様 (Issues #2057, #2541)

## 1. 背景・根本原因
- `ModelRegistry.clear_models()` (Issue #1872) は、2GiB RAM 制約下のバルク評価 (`runner.py`) において物件種別グループを切り替えるたびに学習済みモデルキャッシュを解放し、`gc.collect()` を実行する。
- しかし、`package/ml/inference/ensemble.py` の `_FEATURE_NAMES_CACHE` は `dict[int, list[str]]` として `id(model)`（メモリアドレス）をキーに特徴量名リストを保持しており、`clear_models()` 時にもクリアされていなかった。
- このため、先にロード・解放された種別モデル（例: `kodate` / 160特徴量）のメモリアドレスが、後続でロードされた別種別モデル（例: `mansion` / 103特徴量）に Python アロケータによって再利用された際、古いモデルの 160 特徴量リストが誤返却され、`LightGBMError: The number of features in data (160) is not the same as it was in training data (103)` でバルク評価 (`Step 3/5: Batch Estimation & Investment Evaluation`) が失敗していた。

## 2. 設計仕様
1. **弱参照キャッシュ (`weakref.WeakKeyDictionary`) への移行**:
   - `ensemble.py` の `_FEATURE_NAMES_CACHE` を `id(model)` キーの通常辞書から `weakref.WeakKeyDictionary[Any, list[str]]` に変更する。
   - モデルオブジェクトが GC された時点でキャッシュエントリが自動削除されるため、メモリアドレス再利用による別モデルへのキャッシュ汚染を構造的に防止する。
   - 弱参照非対応のオブジェクトが渡された場合はキャッシュへ登録せず、都度特徴量名を抽出して返却する。
2. **明示的クリア関数の提供と `ModelRegistry.clear_models()` 連携**:
   - `ensemble.py` に `clear_feature_names_cache()` を提供する。
   - `ModelRegistry.clear_models()` 実行時に `clear_feature_names_cache()` を呼び出し、モデル解放と同期して特徴量名キャッシュも確実に空にする。
