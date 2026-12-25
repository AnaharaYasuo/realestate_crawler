import asyncio
import json
from unittest.mock import AsyncMock, patch

import pytest

from package.parser.baseParser import ListingEndedException
from package.parser.rearieParser import RearieKodateParser, RearieTochiParser
from package.utils.url_router import UrlRouter


def test_rearie_api_html_404_raises_listing_ended():
    html_404 = b'<!DOCTYPE html>\n<html><head><title>Error</title></head><body>Not Found</body></html>'

    async def _run():
        with patch(
            "package.parser.rearieParser.async_fetch_html_or_data",
            new=AsyncMock(return_value=html_404),
        ):
            kodate_parser = RearieKodateParser()
            with pytest.raises(ListingEndedException):
                await kodate_parser.parsePropertyDetailPage(
                    session=object(),
                    url="https://homes.panasonic.com/rearie/buy/property/house/detail.html?id=33128",
                )

            tochi_parser = RearieTochiParser()
            with pytest.raises(ListingEndedException):
                await tochi_parser.parsePropertyDetailPage(
                    session=object(),
                    url="https://homes.panasonic.com/rearie/buy/property/land/detail.html?id=32442",
                )

    asyncio.run(_run())


def test_rearie_api_empty_data_and_non_html_invalid_json():
    async def _run():
        kodate_parser = RearieKodateParser()
        with patch(
            "package.parser.rearieParser.async_fetch_html_or_data",
            new=AsyncMock(return_value=b'{"data": {}}'),
        ):
            with pytest.raises(ListingEndedException):
                await kodate_parser.parsePropertyDetailPage(
                    session=object(),
                    url="https://homes.panasonic.com/rearie/buy/property/house/detail.html?id=33128",
                )

        with patch(
            "package.parser.rearieParser.async_fetch_html_or_data",
            new=AsyncMock(return_value=b"not-json-plain-text"),
        ):
            with pytest.raises(json.JSONDecodeError):
                await kodate_parser.parsePropertyDetailPage(
                    session=object(),
                    url="https://homes.panasonic.com/rearie/buy/property/house/detail.html?id=33128",
                )

    asyncio.run(_run())


@pytest.mark.parametrize(
    "property_type,expected_cls",
    [
        ("mansion", "MisawaMansionParser"),
        ("kodate", "MisawaKodateParser"),
        ("tochi", "MisawaTochiParser"),
        ("invest_kodate", "MisawaInvestmentKodateParser"),
        ("invest_apartment", "MisawaInvestmentApartmentParser"),
        ("apartment", "MisawaInvestmentApartmentParser"),
        ("investmentapartment", "MisawaInvestmentApartmentParser"),
    ],
)
def test_misawa_detail_url_resolves_by_property_type(property_type, expected_cls):
    url = "https://realestate.misawa.co.jp/search/sale/detail/9534784/"
    route = UrlRouter.resolve(url, property_type=property_type)
    assert route is not None
    assert route["site"] == "misawa"
    assert route["parser_cls"] == expected_cls
