"""Regression tests for Issues #2057 and #2541: feature name cache safety across model GC/clear_models."""

import gc

import pandas as pd

from package.ml.inference.ensemble import (
    _FEATURE_NAMES_CACHE,
    align_features,
    clear_feature_names_cache,
    extract_expected_feature_names,
)
from package.ml.inference.model_registry import ModelRegistry


class _DummyModel:
    def __init__(self, features: list[str]) -> None:
        self.feature_names_in_ = features


def test_feature_names_cache_does_not_leak_after_gc():
    """GCされた旧モデルのメモリアドレスが再利用されても特徴量名キャッシュが汚染されないこと (#2541)"""
    clear_feature_names_cache()

    kodate_cols = [f"k_{i}" for i in range(160)]
    mansion_cols = [f"m_{i}" for i in range(103)]

    m1 = _DummyModel(kodate_cols)
    assert extract_expected_feature_names(m1) == kodate_cols
    assert len(_FEATURE_NAMES_CACHE) == 1

    del m1
    gc.collect()
    assert len(_FEATURE_NAMES_CACHE) == 0

    m2 = _DummyModel(mansion_cols)
    extracted = extract_expected_feature_names(m2)
    assert extracted == mansion_cols
    assert len(extracted) == 103

    df = pd.DataFrame([{c: 1.0 for c in kodate_cols}])
    aligned = align_features(df, m2)
    assert list(aligned.columns) == mansion_cols
    assert aligned.shape[1] == 103


def test_model_registry_clear_models_clears_feature_names_cache(tmp_path):
    """ModelRegistry.clear_models() が _FEATURE_NAMES_CACHE も確実にクリアすること (#2541, #2057)"""
    clear_feature_names_cache()
    reg = ModelRegistry(model_dir=str(tmp_path))
    m = _DummyModel(["a", "b", "c"])
    reg._models[("kodate", "first_stage")] = {"lgb": m}
    assert extract_expected_feature_names(m) == ["a", "b", "c"]
    assert len(_FEATURE_NAMES_CACHE) == 1

    reg.clear_models()
    assert len(_FEATURE_NAMES_CACHE) == 0
