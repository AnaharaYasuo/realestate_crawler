from types import SimpleNamespace
from unittest.mock import patch

from package.ml.features.reference_data import (
    LandPricePointRecord,
    _aggregate_weighted_points,
    _point_use_weight,
)
from package.ml.investment_evaluator import (
    SEKISAN_ROSENKA_FACTOR,
    calculate_sekisan_price,
)
from scripts.ops.send_recommendations import _format_dcf_slack_lines


def _make_lp_record(chome: str, land_use: str, land_price: int) -> LandPricePointRecord:
    return LandPricePointRecord(
        prefecture="愛知県",
        city="名古屋市熱田区",
        chome_key=chome,
        latitude=35.14,
        longitude=136.90,
        land_price=land_price,
        land_use=land_use,
        growth_rate=0.0,
        has_gas=True,
        has_water=True,
        has_sewer=True,
    )


class TestMicroLandPriceRobustAggregation:
    """Issue #2291: Geometric weighted mean and commercial outlier cap prevent sekisan inflation."""

    def test_point_use_weight_suppresses_commercial_leak_for_residential(self):
        comm_rec = _make_lp_record("波寄町", "commercial", 1500000)
        res_rec = _make_lp_record("波寄町", "residential", 400000)
        assert _point_use_weight(comm_rec, 0.0) == 0.05
        assert _point_use_weight(res_rec, 0.0) == 1.0

    def test_geometric_mean_and_cap_resist_commercial_outlier(self):
        comm_outlier = _make_lp_record("金山町", "commercial", 2000000)
        res_pt = _make_lp_record("波寄町", "residential", 400000)
        # Arithmetic mean would be 1,200,000; geometric mean is ~894,427 and capped at 2.5 * 345,000 = 862,500
        price, _ = _aggregate_weighted_points(
            [(comm_outlier, 1.0), (res_pt, 1.0)],
            fallback_price=345000,
            comm_weight=0.5,
        )
        assert price <= round(345000 * 2.5)
        assert price < 900000


class TestSekisanRosenkaCalculation:
    """Issue #2291: Sekisan land value applies rosenka factor (0.80)."""

    def test_sekisan_applies_rosenka_factor(self):
        prop = SimpleNamespace(
            tochiMenseki=73.69,
            tatemonoMenseki=83.44,
            kouzou="木造",
            chikunengetsuStr="2017年12月",
            chikunengetsu=None,
            roadWidth=4.0,
        )
        with (
            patch("package.ml.investment_evaluator.get_average_land_price", return_value=345000),
            patch("package.ml.investment_evaluator._resolve_spatial_land_price_for_sekisan", return_value=438000),
            patch("package.ml.investment_evaluator._resolve_sekisan_legal_multiplier", return_value=1.0),
        ):
            sekisan = calculate_sekisan_price(prop, "愛知県", "名古屋市熱田区")
        # Land: 73.69 * 438000 * 0.80 / 10000 = 2582.1万, Building: ~591.7万 -> ~3173万 (not 7966万)
        assert SEKISAN_ROSENKA_FACTOR == 0.80
        assert 3000 <= sekisan <= 3400


class TestYieldAndRentDisplaySeparation:
    """Issue #2291: Market expected yield and asking-price gross yield are clearly separated."""

    def test_format_dcf_and_yield_lines_separates_market_and_asking_yield(self):
        eval_rec = SimpleNamespace(
            dcf_theoretical_price=5025,
            expected_gross_yield=6.44,
            expected_net_yield=4.61,
            estimated_annual_rent=2055000,
        )
        lines = _format_dcf_slack_lines(eval_rec, asking_price_man=4540)
        assert "市場期待利回り(表面/実質): 6.44% / 4.61%" in lines
        assert "想定年間賃料: 205.5万円/年 (売出比表面利回り: 4.53%)" in lines
