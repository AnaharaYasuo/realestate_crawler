"""
Round 4-A テスト (Issue #2793):
- ML 特徴量セット拡張（区分マンション・一棟アパート）＆ダミー値なし検証
- 学習データクレンジング（特集URL・土地=建物一致・戸当たり面積破綻）
- パーサー実データ抽出精度向上（健美家4列テーブル・総戸数単独表記、東急リバブル区分混入遮断）
"""

from decimal import Decimal

import pandas as pd
import pytest
from bs4 import BeautifulSoup

from package.ml.features.building import (
    extract_mansion_and_apartment_quality_features,
    extract_total_units,
)
from package.ml.features.feature_sets import FEATURE_SETS
from package.ml.features.legal_furuya import extract_combined_text_for_prop
from package.ml.training.cleaning import _is_non_detail_listing_url, clean_training_data
from package.parser.baseParser import SkipPropertyException
from package.parser.kenbiyaParser import KenbiyaInvestmentApartmentParser, KenbiyaMansionParser


def test_feature_sets_include_round4a_mansion_and_apartment_features():
    mansion_feats = set(FEATURE_SETS["mansion"]["first"])
    for expected in (
        "is_leasehold",
        "monthly_land_rent",
        "land_rent_liability",
        "has_psychological_defect",
        "has_negative_special_condition",
        "hoa_per_sqm",
        "total_units",
        "is_owner_change",
        "is_self_managed",
        "is_terrace_or_townhouse",
    ):
        assert expected in mansion_feats, f"Missing mansion feature: {expected}"

    apt_feats = set(FEATURE_SETS["apartment"]["first"])
    for expected in (
        "total_units",
        "area_per_unit",
        "occupancy_rate_est",
        "land_to_building_area_ratio",
    ):
        assert expected in apt_feats, f"Missing apartment feature: {expected}"


def test_extract_mansion_and_apartment_quality_features_real_values_and_no_dummy():
    mansion_prop = {
        "kanriKeitai": "自主管理",
        "genkyo": "賃貸中（オーナーチェンジ）",
        "biko": "テラスハウス形式、総戸数12戸",
        "soukosu": 12,
    }
    combined = extract_combined_text_for_prop(mansion_prop)
    feats = extract_mansion_and_apartment_quality_features(
        property_obj=mansion_prop,
        combined_text=combined,
        area=50.0,
        tatemono_area=50.0,
        tochi_area=0.0,
        kanrihi=18000,
        syuzen=12000,
    )
    assert feats["total_units"] == pytest.approx(12.0)
    assert feats["hoa_per_sqm"] == pytest.approx(600.0)
    assert feats["is_owner_change"] == pytest.approx(1.0)
    assert feats["is_self_managed"] == pytest.approx(1.0)
    assert feats["is_terrace_or_townhouse"] == pytest.approx(1.0)

    # 欠損時はダミー値（例: 仮の戸数や85%稼働率）を入れずに 0.0 を返す
    empty_feats = extract_mansion_and_apartment_quality_features(
        property_obj={},
        combined_text="",
        area=0.0,
        tatemono_area=0.0,
        tochi_area=0.0,
        kanrihi=0,
        syuzen=0,
    )
    assert empty_feats["total_units"] == pytest.approx(0.0)
    assert empty_feats["hoa_per_sqm"] == pytest.approx(0.0)
    assert empty_feats["area_per_unit"] == pytest.approx(0.0)
    assert empty_feats["occupancy_rate_est"] == pytest.approx(0.0)
    assert empty_feats["land_to_building_area_ratio"] == pytest.approx(0.0)


def test_extract_apartment_ratios_and_occupancy():
    apt_prop = {
        "soukosu": 8,
        "genkyoRimawari": 7.2,
        "manshitsuRimawari": 9.0,
    }
    feats = extract_mansion_and_apartment_quality_features(
        property_obj=apt_prop,
        combined_text="",
        area=240.0,
        tatemono_area=240.0,
        tochi_area=180.0,
        kanrihi=0,
        syuzen=0,
    )
    assert feats["total_units"] == pytest.approx(8.0)
    assert feats["area_per_unit"] == pytest.approx(30.0)
    assert feats["occupancy_rate_est"] == pytest.approx(0.8)
    assert feats["land_to_building_area_ratio"] == pytest.approx(0.75)


def test_extract_total_units_from_text_when_attr_missing():
    assert extract_total_units({}, "鉄筋コンクリート造 5階建 総戸数：24戸") == pytest.approx(24.0)
    assert extract_total_units({}, "詳細不明") == pytest.approx(0.0)


def test_cleaning_filters_nomu_special_and_apartment_structural_anomalies():
    assert _is_non_detail_listing_url("https://www.nomu.com/pro/special/apart_high_yield/") is True
    assert _is_non_detail_listing_url("https://www.nomu.com/pro/bukken_local_id/123456/") is False

    df = pd.DataFrame(
        [
            # 正常アパート
            {
                "price": 8000,
                "area": 240.0,
                "tochi_menseki": 180.0,
                "chikunen": 15,
                "total_units": 8,
                "prefecture": "東京都",
                "city": "練馬区",
                "pageUrl": "https://www.kenbiya.com/pp2/s/tokyo/nerima/re_12345/",
            },
            # 土地面積 == 建物面積 異常行
            {
                "price": 9000,
                "area": 463.2,
                "tochi_menseki": 463.2,
                "chikunen": 8,
                "total_units": 6,
                "prefecture": "神奈川県",
                "city": "横浜市",
                "pageUrl": "https://www.kenbiya.com/pp2/s/kanagawa/yokohama/re_4898064wyu/",
            },
            # 戸当たり面積破綻（区分40.8㎡に総戸数42戸が混入）
            {
                "price": 3200,
                "area": 40.8,
                "tochi_menseki": 0.0,
                "chikunen": 20,
                "total_units": 42,
                "prefecture": "東京都",
                "city": "港区",
                "pageUrl": "https://www.livable.co.jp/toushi/a12345/",
            },
            # nomu.com/pro/special 特集ページ汚染
            {
                "price": 7500,
                "area": 200.0,
                "tochi_menseki": 150.0,
                "chikunen": 12,
                "total_units": 6,
                "prefecture": "東京都",
                "city": "世田谷区",
                "pageUrl": "https://www.nomu.com/pro/special/apart/",
            },
        ]
    )
    cleaned = clean_training_data(df, "apartment")
    assert len(cleaned) == 1
    assert cleaned.iloc[0]["city"] == "練馬区"


def test_kenbiya_4col_table_specs_and_standalone_soukosu():
    html = """
    <html><body>
      <div class="property">
        <table>
          <tr>
            <th>土地面積</th><td>180.5㎡</td>
            <th>建物面積</th><td>240.0㎡</td>
          </tr>
          <tr>
            <th>総戸数</th><td>12戸</td>
            <th>土地権利</th><td>借地権</td>
          </tr>
        </table>
      </div>
    </body></html>
    """
    soup = BeautifulSoup(html, "html.parser")
    apt_parser = KenbiyaInvestmentApartmentParser()
    specs = apt_parser._get_specs(soup)
    assert specs["土地面積"] == "180.5㎡"
    assert specs["建物面積"] == "240.0㎡"
    assert specs["総戸数"] == "12戸"
    assert specs["土地権利"] == "借地権"
    assert apt_parser._extract_soukosu_from_specs(specs) == 12

    mansion_parser = KenbiyaMansionParser()
    assert mansion_parser._parseSouKosu(soup, specs) == 12


def test_tokyu_investment_apartment_skips_condo_area_unit_mismatch(monkeypatch):
    from package.parser.tokyuParser import TokyuInvestmentApartmentParser, TokyuInvestmentParser

    class _DummyItem:
        pageUrl = "https://www.livable.co.jp/toushi/a99999/"
        tatemonoMenseki = Decimal("40.8")
        soukosu = 42
        propertyType = ""

    monkeypatch.setattr(
        TokyuInvestmentParser,
        "_parsePropertyDetailPage",
        lambda self, item, response: item,
    )
    parser = TokyuInvestmentApartmentParser()
    with pytest.raises(SkipPropertyException, match="single-unit area/units mismatch"):
        parser._parsePropertyDetailPage(_DummyItem(), BeautifulSoup("<html></html>", "html.parser"))
