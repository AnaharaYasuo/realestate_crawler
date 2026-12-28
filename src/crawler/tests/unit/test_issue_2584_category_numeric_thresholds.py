"""Unit tests for Issue #2584 category-specific numeric thresholds."""

from __future__ import annotations

import datetime
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

CRAWLER_ROOT = Path(__file__).resolve().parents[2]
if str(CRAWLER_ROOT) not in sys.path:
    sys.path.insert(0, str(CRAWLER_ROOT))


def test_category_extended_thresholds_validation_and_range_order() -> None:
    from package.ml.recommendation_filter_config import (
        FilterConfigValidationError,
        validate_and_build_filter_config,
    )

    cfg = validate_and_build_filter_config(
        {
            "categories": {
                "invest_apartment": {
                    "min_units": 8,
                    "max_units": 20,
                    "min_area_per_unit_m2": 18.0,
                    "max_area_per_unit_m2": 45.0,
                    "min_gross_yield_pct": 8.0,
                    "max_gross_yield_pct": 25.0,
                    "max_building_age_years": 35,
                },
                "mansion": {
                    "min_area_m2": 40.0,
                    "max_area_m2": 80.0,
                    "max_monthly_fixed_cost_yen": 35000,
                },
                "tochi": {
                    "min_land_area_m2": 100.0,
                    "max_land_area_m2": 300.0,
                    "min_maguchi_m": 4.0,
                },
            }
        }
    )
    ap = cfg.categories["invest_apartment"]
    assert ap.min_units == 8 and ap.max_units == 20
    assert ap.min_area_per_unit_m2 == 18.0 and ap.max_area_per_unit_m2 == 45.0
    assert ap.min_gross_yield_pct == 8.0 and ap.max_gross_yield_pct == 25.0
    assert ap.max_building_age_years == 35
    assert cfg.categories["mansion"].max_monthly_fixed_cost_yen == 35000
    assert cfg.categories["tochi"].min_maguchi_m == 4.0

    # Inverted ranges must raise FilterConfigValidationError
    with pytest.raises(FilterConfigValidationError):
        validate_and_build_filter_config({"categories": {"invest_apartment": {"min_units": 20, "max_units": 10}}})

    with pytest.raises(FilterConfigValidationError):
        validate_and_build_filter_config(
            {"categories": {"invest_apartment": {"min_area_per_unit_m2": 30.0, "max_area_per_unit_m2": 20.0}}}
        )

    with pytest.raises(FilterConfigValidationError):
        validate_and_build_filter_config(
            {"categories": {"invest_apartment": {"min_gross_yield_pct": 15.0, "max_gross_yield_pct": 10.0}}}
        )


def test_send_recommendations_evaluates_extended_thresholds() -> None:
    from package.ml.recommendation_filter_config import validate_and_build_filter_config
    from scripts.ops.send_recommendations import _check_category_extended_thresholds, _check_category_units_exclusion

    cfg = validate_and_build_filter_config(
        {
            "categories": {
                "invest_apartment": {
                    "min_units": 8,
                    "max_units": 16,
                    "min_area_per_unit_m2": 20.0,
                    "max_area_per_unit_m2": 40.0,
                    "min_gross_yield_pct": 8.0,
                    "max_gross_yield_pct": 20.0,
                    "max_building_age_years": 30,
                },
                "mansion": {
                    "min_area_m2": 40.0,
                    "max_area_m2": 80.0,
                    "max_monthly_fixed_cost_yen": 30000,
                },
                "tochi": {
                    "min_land_area_m2": 100.0,
                    "max_land_area_m2": 250.0,
                    "min_maguchi_m": 4.0,
                },
            }
        }
    )

    ap_cfg = cfg.categories["invest_apartment"]
    good_ap = SimpleNamespace(
        totalUnits=10,
        tatemonoMenseki=250.0,
        grossYield=10.5,
        chikunengetsu=datetime.date(datetime.date.today().year - 20, 1, 1),
    )
    assert _check_category_units_exclusion("invest_apartment", ap_cfg, good_ap) is None
    assert _check_category_extended_thresholds("invest_apartment", ap_cfg, good_ap) is None

    too_many_units = SimpleNamespace(totalUnits=20)
    assert "units > 16" in (_check_category_units_exclusion("invest_apartment", ap_cfg, too_many_units) or "")

    tiny_unit = SimpleNamespace(totalUnits=10, tatemonoMenseki=150.0, grossYield=10.5)
    assert "area_per_unit < 20.0" in (_check_category_extended_thresholds("invest_apartment", ap_cfg, tiny_unit) or "")

    low_yield = SimpleNamespace(totalUnits=10, tatemonoMenseki=250.0, grossYield=6.5)
    assert "gross_yield < 8.0" in (_check_category_extended_thresholds("invest_apartment", ap_cfg, low_yield) or "")

    too_old = SimpleNamespace(
        totalUnits=10,
        tatemonoMenseki=250.0,
        grossYield=10.5,
        chikunengetsu=datetime.date(datetime.date.today().year - 40, 1, 1),
    )
    assert "building_age > 30" in (_check_category_extended_thresholds("invest_apartment", ap_cfg, too_old) or "")

    heavy_mansion = SimpleNamespace(senyuMenseki=55.0, kanrihi=20000, syuzenTsumitate=15000)
    assert "monthly_fixed_cost > 30000" in (
        _check_category_extended_thresholds("mansion", cfg.categories["mansion"], heavy_mansion) or ""
    )

    narrow_tochi = SimpleNamespace(tochiMenseki=150.0, maguchi=2.5)
    assert "maguchi < 4.0" in (
        _check_category_extended_thresholds("tochi", cfg.categories["tochi"], narrow_tochi) or ""
    )
