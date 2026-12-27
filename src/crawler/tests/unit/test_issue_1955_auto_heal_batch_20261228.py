import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from package.api.api import ParseDetailPageAsyncBase
from package.parser.baseParser import SkipPropertyException
from package.parser.mizuhoParser import MizuhoKodateParser
from package.parser.nomuraParser import NomuraInvestmentParser
from package.parser.smtrcParser import SmtrcParser


def test_mizuho_503_triggers_playwright_bypass():
    """HTTP 503 (Akamai WAF Access Denied) routes to _playwright_bypass_or_raise (#2295/#2534)."""
    parser = MizuhoKodateParser()
    fake_resp = MagicMock()
    fake_resp.status = 503
    expected = b"<html><body>bypassed</body></html>"
    with patch.object(parser, "_playwright_bypass_or_raise", new=AsyncMock(return_value=expected)) as mock_bypass:
        result = asyncio.run(
            parser._handle_http_status(
                fake_resp,
                "https://www.mizuho-re.co.jp/buyers/search/area/kodate/area_11/list/",
            )
        )
    assert result == expected
    mock_bypass.assert_awaited_once_with(
        "https://www.mizuho-re.co.jp/buyers/search/area/kodate/area_11/list/",
        503,
    )


def test_smtrc_build_playwright_proxy_config(monkeypatch):
    """SMTRC_PROXY_URL is parsed into Playwright proxy dict with credentials (#2083/#2212)."""
    monkeypatch.setenv("SMTRC_PROXY_URL", "http://user1:pass%40word@proxy.example.com:8080")
    cfg = SmtrcParser._build_playwright_proxy_config()
    assert cfg == {
        "server": "http://proxy.example.com:8080",
        "username": "user1",
        "password": "pass@word",
    }

    monkeypatch.delenv("SMTRC_PROXY_URL", raising=False)
    monkeypatch.delenv("RESIDENTIAL_PROXY_URL", raising=False)
    assert SmtrcParser._build_playwright_proxy_config() is None


def test_api_save_item_record_recovers_duplicate_entry_1062():
    """_save_item_record falls back to _handle_duplicate_entry_fallback on MySQL 1062 (#2142)."""
    class _DummyDetailApi(ParseDetailPageAsyncBase):
        def _generateParser(self):
            return None

        def _getApiKey(self):
            return ""

        def _getCloudPararellLimit(self):
            return 1

        def _getLocalPararellLimit(self):
            return 1

        def _getTimeOutSecond(self):
            return 10

    api = object.__new__(_DummyDetailApi)
    item = MagicMock()
    item.propertyName = "テストマンション"
    item.pageUrl = "https://www.athome.co.jp/mansion/1199215324/"
    item.full_clean.return_value = None
    item.save.side_effect = Exception('(1062, "Duplicate entry \'https://www.athome.co.jp/mansion/1199215324/\'")')

    with patch.object(api, "_handle_duplicate_entry_fallback", return_value=True) as mock_fb:
        assert api._save_item_record(item) is True
    mock_fb.assert_called_once()


def test_nomura_investment_skips_unquoted_yield_and_rent_permanently():
    """Nomura investment listing with missing yield & rent raises permanent SkipPropertyException (#2538)."""
    item = SimpleNamespace(
        propertyName="横浜市西区東久保町 一棟アパート",
        grossYield="0",
        annualRent=0,
        monthlyRent=0,
    )
    with pytest.raises(SkipPropertyException) as exc_info:
        NomuraInvestmentParser._require_invest_yield_and_rent(item)
    assert exc_info.value.permanent is True

    valid_item = SimpleNamespace(
        propertyName="横浜市西区東久保町 一棟アパート",
        grossYield="6.5",
        annualRent=7800000,
        monthlyRent=650000,
    )
    NomuraInvestmentParser._require_invest_yield_and_rent(valid_item)
