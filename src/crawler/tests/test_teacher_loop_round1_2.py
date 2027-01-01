"""
810件教師フィードバック Round 1+2 根本修正 (Issue #2788) のユニットテストおよび Golden Set 回帰テスト。
"""

from __future__ import annotations

from types import SimpleNamespace

from package.ml.investment_evaluator import parse_chikunen
from package.ml.pickup_quality_guard import (
    detect_pickup_quality_exclusion,
    has_anomalous_dscr_or_area,
    is_completely_missing_specs,
    is_non_detail_listing_url,
)
from package.ml.recommendation_filter_config import get_default_recommendation_filter_config
from package.ml.site_pickup_selector import _passes_common_site_guard
from package.ml.viewer_field_helpers import _extract_age_years


def test_parse_chikunen_and_extract_age_years_no_default_20_for_tochi_or_missing():
    # 既存互換: default 省略時は従来通り 20
    assert parse_chikunen("") == 20
    # 明示的 default=None では 20 へ誤補完しない
    assert parse_chikunen("", default=None) is None
    assert parse_chikunen("不明", default=None) is None

    # 土地(tochi)は chikunengetsu があっても None
    tochi_prop = SimpleNamespace(chikunengetsu=None, chikunengetsuStr="2006年1月")
    assert _extract_age_years(tochi_prop, property_type="tochi") is None

    # 築年欠損の戸建は築20年に誤補完されず None
    missing_kodate = SimpleNamespace(chikunengetsu=None, chikunengetsuStr="")
    assert _extract_age_years(missing_kodate, property_type="kodate") is None


def test_non_detail_listing_urls_blocked():
    assert is_non_detail_listing_url("https://www.nomu.com/pro/special/yield6_1/") is True
    assert is_non_detail_listing_url("https://www.nomu.com/pro/kubun/") is True
    assert is_non_detail_listing_url("https://www.nomu.com/pro/store/") is True
    assert is_non_detail_listing_url("https://www.nomu.com/pro/bukken_local_id/R8771948/") is False
    assert is_non_detail_listing_url("https://www.kenbiya.com/pp2/s/kanagawa/yokohama-shi/17/re_4863474njs/") is False


def test_completely_missing_specs_and_anomalies_blocked():
    # #20 相当: 全スペック欠損
    empty_row = SimpleNamespace(property_name="", address="", station_name="", land_area_m2=None, building_area_m2=None)
    assert is_completely_missing_specs(empty_row) is True

    # #3 相当: 土地 == 建物面積完全一致の一棟物件
    same_area = SimpleNamespace(property_type="invest_apartment", land_area_m2=463.2, building_area_m2=463.2, dscr=1.1)
    assert has_anomalous_dscr_or_area(same_area) is not None

    # #6 相当: DSCR 異常値 (13.98)
    bad_dscr = SimpleNamespace(property_type="invest_apartment", land_area_m2=200.0, building_area_m2=120.0, dscr=13.98)
    assert has_anomalous_dscr_or_area(bad_dscr) is not None


def test_golden_set_regression_blocks_rejects_and_keeps_watch():
    cfg = get_default_recommendation_filter_config()

    # Golden WATCH #701 (築5年木造5戸・布袋駅乗降7,329・実質8.10%・DSCR1.72) -> 必ず通過!
    watch_701 = SimpleNamespace(
        property_type="invest_apartment",
        property_name="Maisonette park 布袋駅",
        page_url="https://www.kenbiya.com/pp2/s/aichi/konan-shi/re_701/",
        prefecture="愛知県",
        address="愛知県江南市布袋町",
        station_name="布袋",
        walk_min=14,
        station_passenger_volume=7329,
        age_years=5,
        land_area_m2=180.0,
        building_area_m2=150.0,
        price_man=3493,
        expected_net_yield_pct=8.10,
        dscr=1.72,
        is_anomaly=False,
    )
    assert _passes_common_site_guard(watch_701, cfg) is True

    # Golden WATCH #23 (所沢の土地・徒歩9分・乗降10万人超) -> 必ず通過!
    watch_23 = SimpleNamespace(
        property_type="tochi",
        property_name="埼玉県所沢市 投資用土地",
        page_url="https://www.kenbiya.com/pp4/s/saitama/tokorozawa-shi/re_23/",
        prefecture="埼玉県",
        address="埼玉県所沢市東町",
        station_name="所沢",
        walk_min=9,
        station_passenger_volume=100000,
        age_years=None,
        land_area_m2=172.0,
        building_area_m2=None,
        price_man=4499,
        expected_net_yield_pct=None,
        dscr=None,
        is_anomaly=False,
    )
    assert _passes_common_site_guard(watch_23, cfg) is True

    # Golden REJECT: 低利回り区分マンション (3.75%) -> 遮断!
    reject_mansion = SimpleNamespace(
        property_type="mansion",
        property_name="品川タワマン",
        page_url="https://www.rehouse.co.jp/buy/mansion/bkdetail/1/",
        prefecture="東京都",
        address="東京都港区港南",
        station_name="品川",
        walk_min=12,
        station_passenger_volume=300000,
        age_years=21,
        building_area_m2=59.1,
        price_man=7980,
        expected_net_yield_pct=3.75,
        dscr=None,
        is_anomaly=False,
    )
    assert _passes_common_site_guard(reject_mansion, cfg) is False
    assert "low_mansion_net_yield" in (detect_pickup_quality_exclusion(reject_mansion) or "")

    # Golden REJECT: 築55年旧耐震木造 -> 遮断!
    reject_old = SimpleNamespace(
        property_type="invest_apartment",
        property_name="築古木造",
        page_url="https://www.kenbiya.com/pp2/s/kanagawa/re_old/",
        prefecture="神奈川県",
        address="神奈川県横浜市青葉区",
        station_name="あざみ野",
        walk_min=12,
        station_passenger_volume=120000,
        age_years=55,
        land_area_m2=150.0,
        building_area_m2=100.0,
        price_man=880,
        expected_net_yield_pct=8.0,
        dscr=1.4,
        is_anomaly=False,
    )
    assert _passes_common_site_guard(reject_old, cfg) is False
    assert "old_earthquake_age" in (detect_pickup_quality_exclusion(reject_old) or "")
