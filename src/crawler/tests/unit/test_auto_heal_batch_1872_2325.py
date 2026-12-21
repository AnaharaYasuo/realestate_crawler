"""Regression tests for batch auto-heal fixes (#1872, #2325)."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from bs4 import BeautifulSoup

from package.ml.inference.ensemble import align_features, extract_expected_feature_names
from package.ml.inference.predictor import predict_batch_ensemble_with_p10
from package.ml.training.anchor_residual import AnchorResidualEstimator
from package.models.odakyu import OdakyuMansion
from package.parser.baseParser import SkipPropertyException
from package.parser.odakyuParser import OdakyuMansionParser


class _FakeBooster:
    def __init__(self, feature_names: list[str]) -> None:
        self._feature_names = feature_names

    def feature_name(self) -> list[str]:
        return list(self._feature_names)


class _StrictLgbmLikeEstimator:
    """Mimics LightGBM strict feature-count check when feature_names_in_ is absent on wrapper."""

    def __init__(self, feature_names: list[str]) -> None:
        self.booster_ = _FakeBooster(feature_names)
        self._expected_len = len(feature_names)

    def predict(self, X: pd.DataFrame) -> np.ndarray:
        if X.shape[1] != self._expected_len:
            raise ValueError(
                f"The number of features in data ({X.shape[1]}) is not the same as it was in training data ({self._expected_len})."
            )
        return np.full(len(X), 0.1, dtype=float)


def test_extract_expected_feature_names_delegates_to_base_estimator() -> None:
    """Issue #1872: AnchorResidualEstimator without feature_names_in_ must delegate to base_estimator."""
    expected_cols = ["area", "anchor_log_unit_price"] + [f"f_{i}" for i in range(95)]
    base = _StrictLgbmLikeEstimator(expected_cols)
    wrapper = AnchorResidualEstimator(base_estimator=base)
    wrapper._use_anchor = True
    assert wrapper.feature_names_in_ is None

    extracted = extract_expected_feature_names(wrapper)
    assert extracted == expected_cols

    wide_cols = expected_cols + [f"extra_{i}" for i in range(63)]
    df_wide = pd.DataFrame({col: [100.0 if col == "area" else 1.5] for col in wide_cols})
    assert df_wide.shape[1] == 160

    aligned = align_features(df_wide, wrapper)
    assert list(aligned.columns) == expected_cols
    assert aligned.shape == (1, 97)

    point_preds, p10_preds = predict_batch_ensemble_with_p10(
        models={"lgb": wrapper},
        weights={"lgb": 1.0},
        smearing_factor=1.0,
        df=df_wide,
        p10_model=wrapper,
        p10_conformal_offset=0.05,
    )
    assert len(point_preds) == 1
    assert len(p10_preds) == 1
    assert point_preds[0] > 0.0
    assert 0.0 < p10_preds[0] <= point_preds[0]


def test_odakyu_mansion_skips_ls1_and_commercial_permanently() -> None:
    """Issue #2325: LS1 / commercial property URLs must raise permanent SkipPropertyException for delisting."""
    html = """
    <html>
      <head>
        <title>【LS1】東京都町田市玉川学園７丁目 売店舗 4,800万円 %｜不動産投資・収益物件の情報サイト</title>
      </head>
      <body><h1>東京都町田市玉川学園７丁目 売店舗</h1></body>
    </html>
    """
    soup = BeautifulSoup(html, "html.parser")
    parser = OdakyuMansionParser()
    item = OdakyuMansion()
    item.pageUrl = "https://ls1.odakyu-chukai.com/properties/56"

    with pytest.raises(SkipPropertyException) as exc_info:
        parser._parsePropertyDetailPage(item, soup)

    assert exc_info.value.permanent is True
