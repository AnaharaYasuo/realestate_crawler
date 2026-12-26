import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from package.api import api as api_mod
from package.api.api import (
    ApiRegistry,
    ParseDetailPageAsyncBase,
    ParseMiddlePageAsyncBase,
    SiteCrawlAbortedException,
)
from package.parser.baseParser import (
    AccessBlockedException,
    ServerBusyException,
    ServiceUnavailableException,
)


class _DummyMiddleProc(ParseMiddlePageAsyncBase):
    def __init__(self, parser):
        self.parser = parser
        self.url = "https://smtrc.jp/list/test"

    def _generateParser(self):
        return self.parser

    def _getApiKey(self):
        return "test_middle"

    def _getCloudPararellLimit(self):
        return 1

    def _getLocalPararellLimit(self):
        return 1

    def _getTimeOutSecond(self):
        return 10

    def _getParserFunc(self):
        return lambda x: []

    def _isBsMiddlePage(self):
        return True

    async def _callApi(self, url_list):
        return []


class _DummyDetailProc(ParseDetailPageAsyncBase):
    def __init__(self, parser, exc_to_raise):
        self.parser = parser
        self.url = "https://www.keikyu-sumai.com/detail/1"
        self._exc_to_raise = exc_to_raise

    def _generateParser(self):
        return self.parser

    def _getApiKey(self):
        return "test_detail"

    def _getCloudPararellLimit(self):
        return 1

    def _getLocalPararellLimit(self):
        return 1

    def _getTimeOutSecond(self):
        return 10

    def _getTreatPageArg(self):
        return self.url

    async def _treatPage(self, session, arg):
        raise self._exc_to_raise


@pytest.mark.parametrize(
    "exc",
    [
        ServerBusyException("smtrc WAF challenge (144 bytes)"),
        AccessBlockedException("HTTP Status 403 Forbidden"),
        ServiceUnavailableException("HTTP 503 Service Unavailable"),
    ],
)
def test_middle_page_fetch_aborts_site_on_server_busy_hierarchy(exc):
    parser = MagicMock()
    parser.getCharset.return_value = "utf-8"
    parser.getResponseBs = AsyncMock(side_effect=exc)
    proc = _DummyMiddleProc(parser)

    with (
        patch.object(proc, "_check_site_aborted", return_value="smtrc"),
        patch.object(proc, "mark_site_aborted") as mock_mark,
        patch.object(proc, "_save_error_html_by_url", new_callable=AsyncMock) as mock_save,
        patch.object(proc, "_touch_watchdog_progress"),
    ):
        with pytest.raises(SiteCrawlAbortedException):
            asyncio.run(proc._fetch_middle_page_response(MagicMock(), proc.url))

    mock_mark.assert_called_once()
    mock_save.assert_not_called()


@pytest.mark.parametrize(
    "exc",
    [
        ServerBusyException("mizuho 503"),
        AccessBlockedException("keikyu 403"),
    ],
)
def test_detail_page_run_aborts_site_on_server_busy_hierarchy(exc):
    parser = MagicMock()
    proc = _DummyDetailProc(parser, exc)

    with (
        patch.object(proc, "_check_site_aborted", return_value="keikyu"),
        patch.object(proc, "mark_site_aborted") as mock_mark,
        patch("package.utils.url_router.UrlRouter.create_parser", return_value=parser),
    ):
        with pytest.raises(SiteCrawlAbortedException):
            asyncio.run(proc._run(proc.url))

    mock_mark.assert_called_once()


def test_local_execution_silently_skips_site_crawl_aborted(monkeypatch):
    class _AbortedTarget:
        def main(self, url):
            raise SiteCrawlAbortedException("Crawl already aborted for site: tokyu")

    monkeypatch.setenv("CRAWLER_FIRE_AND_FORGET", "false")
    monkeypatch.setenv("LOCAL_EXECUTION_TIMEOUT_SEC", "5.0")

    proc = _DummyMiddleProc(MagicMock())
    proc.url = "https://www.livable.co.jp/kodate/list/"

    with (
        patch.object(ApiRegistry, "get", return_value=_AbortedTarget),
        patch.object(api_mod, "_record_fire_and_forget_failure") as mock_record,
        patch.object(api_mod.logger, "error") as mock_err,
        patch.object(proc, "_touch_watchdog_progress"),
    ):
        result = proc._handle_local_execution(
            "http://localhost:8000/tokyu_kodate_detail",
            "https://www.livable.co.jp/kodate/C11269135/",
        )

    assert result is not None
    mock_record.assert_not_called()
    mock_err.assert_not_called()
