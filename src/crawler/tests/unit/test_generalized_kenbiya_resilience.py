from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from package.parser.baseParser import (
    LoadPropertyPageException,
    ParserBase,
    ServerBusyException,
    TransientServerErrorException,
)


def test_transient_server_error_exception_does_not_abort_workers():
    """TransientServerErrorException must be a LoadPropertyPageException, NOT ServerBusyException."""
    exc = TransientServerErrorException("HTTP 502")
    assert isinstance(exc, LoadPropertyPageException)
    assert not isinstance(exc, ServerBusyException)


class _DummyParser(ParserBase):
    pass


_DummyParser.__abstractmethods__ = frozenset()


@pytest.mark.parametrize("status", [500, 502, 504])
def test_validate_http_status_raises_transient_error_on_500_502_504(status):
    parser = _DummyParser.__new__(_DummyParser)
    with pytest.raises(TransientServerErrorException):
        parser._validate_http_status(status, "https://example.com/prop/1")


@pytest.mark.asyncio
async def test_get_content_retries_transient_502_and_recovers():
    parser = _DummyParser.__new__(_DummyParser)
    parser.MAX_CONSECUTIVE_TIMEOUTS = 3
    parser.REQUEST_TIMEOUT_SEC = 10
    parser.consecutive_timeouts = 0

    calls = {"n": 0}

    async def fake_fetch(**kwargs):
        calls["n"] += 1
        if calls["n"] < 2:
            raise TransientServerErrorException("HTTP 502")
        return b"<html>ok</html>"

    with (
        patch("package.parser.baseParser.async_fetch_html_or_data", side_effect=fake_fetch),
        patch("asyncio.sleep", new_callable=AsyncMock) as mock_sleep,
    ):
        result = await parser._getContent(MagicMock(), "https://example.com/prop/1")

    assert result == b"<html>ok</html>"
    assert calls["n"] == 2
    mock_sleep.assert_awaited_once()
