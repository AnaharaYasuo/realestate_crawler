import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

from package.api.api import ParseDetailPageAsyncBase
from package.parser.baseParser import (
    IncompatiblePropertyTypeException,
    SkipPropertyException,
)


class _DummyDetailProc(ParseDetailPageAsyncBase):
    def _generateParser(self):
        return MagicMock()

    def _getApiKey(self):
        return "dummy"

    def _getCloudPararellLimit(self):
        return 1

    def _getLocalPararellLimit(self):
        return 1

    def _getTimeOutSecond(self):
        return 10


def _make_proc():
    proc = _DummyDetailProc.__new__(_DummyDetailProc)
    proc.url = "https://www.re-guide.jp/investment/422724/"
    proc.parser = MagicMock()
    proc.parser.createEntity.return_value = MagicMock()
    proc.parser.createEntity.return_value.__class__.__name__ = "ReguideInvestment"
    return proc


def test_incompatible_property_type_does_not_log_crawler_failure():
    proc = _make_proc()
    classified = proc._classify_fetch_exception(
        IncompatiblePropertyTypeException("missing yield and rent"), is_retry=False
    )
    assert classified == (None, False, None, True)

    proc._fetch_detail_item = AsyncMock(return_value=classified)
    with patch("package.api.api.CrawlerReporter.failure") as mock_failure:
        result = asyncio.run(proc._treatPage(None))
    assert result is None
    mock_failure.assert_not_called()


def test_non_permanent_skip_property_does_not_log_crawler_failure():
    proc = _make_proc()
    classified = proc._classify_fetch_exception(
        SkipPropertyException("transient skip"), is_retry=False
    )
    assert classified == (None, False, None, True)

    proc._fetch_detail_item = AsyncMock(return_value=classified)
    with patch("package.api.api.CrawlerReporter.failure") as mock_failure:
        result = asyncio.run(proc._treatPage(None))
    assert result is None
    mock_failure.assert_not_called()


def test_unexpected_none_item_still_logs_crawler_failure():
    proc = _make_proc()
    proc._fetch_detail_item = AsyncMock(return_value=(None, False, None))
    with patch("package.api.api.CrawlerReporter.failure") as mock_failure:
        result = asyncio.run(proc._treatPage(None))
    assert result is None
    mock_failure.assert_called_once_with(
        proc.url, "ReguideInvestment", "Item is None"
    )
