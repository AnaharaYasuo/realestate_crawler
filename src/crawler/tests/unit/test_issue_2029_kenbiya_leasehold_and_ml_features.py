"""Unit tests for Issue #2029: Kenbiya leasehold extraction, ML negative condition features, and recommendation guard."""

from __future__ import annotations

from types import SimpleNamespace

from bs4 import BeautifulSoup

from package.ml.features.building import extract_building_master_and_amenity_features
from package.ml.features.feature_sets import FEATURE_SETS
from package.parser.kenbiyaParser import KenbiyaTochiParser
from scripts.ops.send_recommendations import is_leasehold_property


def test_kenbiya_parse_rights_extracts_leasehold_from_body_fallback() -> None:
    parser = KenbiyaTochiParser()
    html = """
    <html><body>
      <h1>名古屋市 売地 750万円</h1>
      <div class="remarks">本物件は旧法借地権付きの売地です。地代は月額1.5万円。</div>
    </body></html>
    """
    soup = BeautifulSoup(html, "html.parser")
    assert "借地権" in parser._parseRights(soup, specs={})


def test_kenbiya_parse_rights_ignores_negated_leasehold() -> None:
    parser = KenbiyaTochiParser()
    html = """
    <html><body>
      <div class="remarks">借地権なし・所有権の整形地です。</div>
    </body></html>
    """
    soup = BeautifulSoup(html, "html.parser")
    assert parser._parseRights(soup, specs={}) == ""


def test_ml_features_leasehold_and_negative_special_condition() -> None:
    prop = SimpleNamespace(visual_adjustment_percent=0.0)
    flags_pos = extract_building_master_and_amenity_features(
        prop,
        combined_text="定期借地 2棟あり 残置物あり 傾斜地 投資用",
        bm_lookup={},
    )
    assert flags_pos["is_leasehold"] == 1.0
    assert flags_pos["has_negative_special_condition"] == 1.0

    flags_neg = extract_building_master_and_amenity_features(
        prop,
        combined_text="借地権なし 南向き整形地 築浅ファミリーマンション",
        bm_lookup={},
    )
    assert flags_neg["is_leasehold"] == 0.0
    assert flags_neg["has_negative_special_condition"] == 0.0

    for ptype in ("kodate", "apartment", "tochi"):
        assert "has_negative_special_condition" in FEATURE_SETS[ptype]["first"]
        assert "has_negative_special_condition" in FEATURE_SETS[ptype]["second"]


def test_send_recommendations_is_leasehold_checks_lowercase_tochikenri() -> None:
    prop = SimpleNamespace(tochikenri="旧法借地権", title="名古屋市売地")
    assert is_leasehold_property(prop) is True
