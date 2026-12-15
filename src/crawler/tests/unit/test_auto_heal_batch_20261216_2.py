"""Regression tests for auto-heal batch (#2228, #2229)."""

import logging
from unittest.mock import patch

import pytest
from bs4 import BeautifulSoup

from package.ml.inference.model_registry import ModelRegistry
from package.models.mid_brokers import IetanMansion
from package.parser.baseParser import SkipPropertyException
from package.parser.ietanParser import IetanMansionParser


def test_ietan_mansion_skips_non_mansion_store_office_title():
    """#2228: 店舗・事務所／住宅付店舗のオーナーチェンジ物件は permanent=True で除外する。"""
    html = """
    <html>
      <head><title>【ietan】東京都練馬区北町２丁目のオーナーチェンジ「店舗・事務所」｜東武練馬｜住宅付店舗</title></head>
      <body>
        <section class="estateProfile">
          <dl>
            <dt>物件名</dt><dd>東京都練馬区北町２丁目のオーナーチェンジ「店舗・事務所」</dd>
            <dt>価格</dt><dd>2億4,800万円</dd>
            <dt>所在地</dt><dd>東京都練馬区北町2丁目</dd>
          </dl>
        </section>
      </body>
    </html>
    """
    parser = IetanMansionParser()
    item = IetanMansion()
    item.pageUrl = "https://www.ietan.jp/mansion/detail/AAA16936"

    with pytest.raises(SkipPropertyException) as exc_info:
        parser._parsePropertyDetailPage(item, BeautifulSoup(html, "html.parser"))
    assert exc_info.value.permanent is True


def test_model_registry_skips_incompatible_sklearn_model_once(tmp_path, caplog):
    """#2229: scikit-learn ABI 不整合 (TypeError) は WARNING 1回のみで抑止し、clear_models 後も再試行しない。"""
    rf_path = tmp_path / "kodate_first_stage_rf.joblib"
    rf_path.write_bytes(b"incompatible-pickle")

    registry = ModelRegistry(model_dir=str(tmp_path))

    with (
        patch(
            "package.ml.inference.model_registry.joblib.load",
            side_effect=TypeError("__cinit__() takes exactly 4 positional arguments (3 given)"),
        ) as mock_load,
        caplog.at_level(logging.WARNING, logger="package.ml.inference.model_registry"),
    ):
        first = registry._load_single_model("kodate", "first_stage", "rf")
        registry.clear_models()
        second = registry._load_single_model("kodate", "first_stage", "rf")

    assert first is None
    assert second is None
    assert mock_load.call_count == 1
    assert any("Skipping incompatible kodate first_stage rf model" in r.message for r in caplog.records)
    assert not any(r.levelno >= logging.ERROR for r in caplog.records)
