"""Regression tests for auto-heal batch (#2075, #2429, #2590)."""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock, patch

import numpy as np
import pandas as pd
import pytest

from package.ml.inference.ensemble import (
    align_features,
    clear_feature_names_cache,
    extract_expected_feature_names,
)
from package.parser.baseParser import ServiceUnavailableException, SiteMaintenanceException
from package.parser.keioParser import KeioMansionParser
from scripts.ops.sync_auto_heal_issues import group_instruction_targets


class _DummyBooster:
    def __init__(self, cols: list[str]) -> None:
        self._cols = cols

    def feature_name(self) -> list[str]:
        return list(self._cols)


class _DummyBaseEstimator:
    def __init__(self, cols: list[str]) -> None:
        self.booster_ = _DummyBooster(cols)


class _DummyWrapperEstimator:
    def __init__(self, wrapper_cols: list[str], base_cols: list[str]) -> None:
        self.feature_names_in_ = np.array(wrapper_cols, dtype=object)
        self.base_estimator = _DummyBaseEstimator(base_cols)


def test_extract_expected_feature_names_prefers_base_estimator_over_wrapper() -> None:
    """Issue #2590: AnchorResidualEstimator 等のラッパーでは base_estimator の特徴量列を優先する。"""
    clear_feature_names_cache()
    base_cols = [f"f_{i}" for i in range(103)]
    wrapper_cols = [f"f_{i}" for i in range(160)]
    model = _DummyWrapperEstimator(wrapper_cols=wrapper_cols, base_cols=base_cols)

    expected = extract_expected_feature_names(model)
    assert expected == base_cols

    df = pd.DataFrame([{c: 1.0 for c in wrapper_cols}])
    aligned = align_features(df, model)
    assert list(aligned.columns) == base_cols
    assert aligned.shape == (1, 103)


def test_extract_expected_feature_names_does_not_recurse_on_magic_mock() -> None:
    """MagicMock 等の動的ベース属性を持つモックに対して無限再帰しないことを保証する。"""
    clear_feature_names_cache()
    mock_model = MagicMock()
    mock_model.feature_names_in_ = ["area", "age"]
    assert extract_expected_feature_names(mock_model) == ["area", "age"]


def test_keio_parser_raises_site_maintenance_on_http_503_maintenance_html() -> None:
    """Issues #2429/#2443/#2453: 京王不動産 REST API が HTTP 503 メンテナンス画面を返した時は SiteMaintenanceException を送出する。"""
    parser = KeioMansionParser()
    fake_resp = MagicMock()
    fake_resp.status_code = 503
    fake_resp.text = "<html><title>ホームページの利用停止について｜京王不動産</title></html>"

    url = "https://chukai.keiofudosan.co.jp/wp-json/wp/v2/get_search_result_sale?page_num=1"
    with patch("package.parser.keioParser.requests.get", return_value=fake_resp):
        with pytest.raises(SiteMaintenanceException):
            asyncio.run(parser.getResponseBs(None, url))


def test_keio_parser_raises_service_unavailable_on_generic_http_503() -> None:
    """HTTP 503 (汎用) の場合は ServiceUnavailableException を送出する。"""
    parser = KeioMansionParser()
    fake_resp = MagicMock()
    fake_resp.status_code = 503
    fake_resp.text = "Service Temporarily Unavailable"

    url = "https://chukai.keiofudosan.co.jp/wp-json/wp/v2/get_search_result_sale?page_num=1"
    with patch("package.parser.keioParser.requests.get", return_value=fake_resp):
        with pytest.raises(ServiceUnavailableException):
            asyncio.run(parser.getResponseBs(None, url))


def test_group_instruction_targets_skips_http_503_maintenance_and_related_pipeline_steps() -> None:
    """Issues #2075/#2083/#2212/#2214/#2215/#2535/#2550: HTTP 503 メンテナンス起因は auto-heal Issue 対象から除外する。"""
    instruction = {
        "targets": [
            {
                "company": "smtrc",
                "property_type": "kodate",
                "reason": "HTTP Status 503 Service Unavailable: https://smtrc.jp/list/...",
                "frequency": 5,
            },
            {
                "company": "mitsui",
                "property_type": "kodate",
                "reason": "price parse error",
                "frequency": 2,
            },
        ],
        "failed_pipeline_steps": ["smtrc-kodate", "smtrc-mansion", "mitsui-kodate"],
    }
    groups = group_instruction_targets(instruction)
    assert "smtrc:kodate" not in groups
    assert "pipeline:smtrc-kodate" not in groups
    assert "pipeline:smtrc-mansion" not in groups
    assert "mitsui:kodate" in groups
    assert "pipeline:mitsui-kodate" in groups
