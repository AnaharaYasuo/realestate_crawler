"""Unit tests for Issue #2020: MitsuiInvestmentParser 現行賃料 (年間) annualRent extraction."""

import pytest

from package.parser.mitsuiParser import MitsuiInvestmentKodateParser


class TestMitsuiCurrentAnnualRent:
    @pytest.mark.parametrize(
        ("specs", "expected_raw", "expected_yen"),
        [
            ({"現行賃料 (年間)": "888,000円"}, "888,000円", 888000),
            ({"現行賃料(年間)": "1,200,000円"}, "1,200,000円", 1200000),
            ({"現行賃料（年間）": "960,000円"}, "960,000円", 960000),
            ({"現行賃料": "720,000円"}, "720,000円", 720000),
            ({"現行年間賃料": "600,000円"}, "600,000円", 600000),
            ({"想定賃料(年間)": "1,000,000円", "現行賃料 (年間)": "888,000円"}, "1,000,000円", 1000000),
        ],
    )
    def test_lookup_and_convert_current_annual_rent(self, specs, expected_raw, expected_yen):
        raw = MitsuiInvestmentKodateParser._lookup_annual_rent_value(specs)
        assert raw == expected_raw
        assert MitsuiInvestmentKodateParser._convert_annual_rent(str(raw)) == expected_yen
