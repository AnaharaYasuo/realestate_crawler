from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from bs4 import BeautifulSoup

from package.parser.baseParser import SkipPropertyException
from package.parser.ietanParser import IetanMansionParser
from package.parser.kenbiyaParser import (
    KenbiyaInvestmentApartmentParser,
    KenbiyaKodateParser,
)
from package.utils.data_validator import PropertyDataValidator


class TestAutoHealBatch1460SmtrcFutureYear:
    def test_future_completion_within_5_years_is_allowed(self):
        current_year = datetime.now(UTC).year
        target_year = current_year + 4
        item = SimpleNamespace(
            chikunengetsu=datetime(target_year, 3, 1),
            chikunengetsuStr=f"{target_year}年3月予定",
        )
        reasons: list[str] = []
        PropertyDataValidator._validate_age(item, "mansion", reasons)
        assert reasons == []

    def test_far_future_year_beyond_5_years_is_rejected(self):
        current_year = datetime.now(UTC).year
        far_year = current_year + 8
        item = SimpleNamespace(
            chikunengetsu=datetime(far_year, 1, 1),
            chikunengetsuStr=f"{far_year}年1月",
        )
        reasons: list[str] = []
        PropertyDataValidator._validate_age(item, "mansion", reasons)
        assert any("未来年" in r for r in reasons)


class TestAutoHealBatch1465IetanPermanentSkip:
    def test_ietan_mansion_skips_kodate_url_permanently(self):
        parser = IetanMansionParser()
        item = SimpleNamespace(pageUrl="https://www.ietan.jp/kodate/detail/AAA16936")
        soup = BeautifulSoup("<html><body>dummy</body></html>", "html.parser")
        with pytest.raises(SkipPropertyException) as exc_info:
            parser._parsePropertyDetailPage(item, soup)
        assert getattr(exc_info.value, "permanent", False) is True


class TestAutoHealBatch2039KenbiyaKodatePermanentSkip:
    def test_kenbiya_kodate_skips_tochi_pp5_url_permanently(self):
        parser = KenbiyaKodateParser()
        item = SimpleNamespace(
            pageUrl="https://www.kenbiya.com/pp5/s/tokyo/shinjuku-ku/re_4881237dbz/"
        )
        soup = BeautifulSoup("<html><body>dummy</body></html>", "html.parser")
        with pytest.raises(SkipPropertyException) as exc_info:
            parser._parsePropertyDetailPage(item, soup)
        assert getattr(exc_info.value, "permanent", False) is True


class TestAutoHealBatch2057KenbiyaYieldRentDisclaimer:
    def test_strips_disclaimer_noise_from_yield_and_rent(self):
        parser = KenbiyaInvestmentApartmentParser()
        soup = BeautifulSoup("<html><body></body></html>", "html.parser")
        specs = {
            "想定利回り": "10.5%（満室時想定）※想定利回りは10年後の保証ではありません",
            "想定年間収入": "360万円（満室時想定）※想定賃料は100%保証するものではありません",
            "想定賃料": "30万円 ※想定賃料には共益費等が含まれます",
        }
        assert float(parser._parseGrossYield(soup, specs)) == pytest.approx(10.5)
        assert parser._parseAnnualRent(soup, specs) == 3_600_000
        assert parser._parseMonthlyRent(soup, specs) == 300_000
