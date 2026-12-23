from unittest.mock import AsyncMock, patch

import pytest

from package.parser.kenbiyaParser import KenbiyaMansionParser


@pytest.mark.asyncio
async def test_proxy_500_during_peer_pppoe_rotation_does_not_raise_server_down():
    """Issue #2397: Proxy 500 errors while a peer is rotating PPPoE must not count toward ServerDownException."""
    parser = KenbiyaMansionParser()
    url = "https://www.kenbiya.com/list/pre-13/"
    err = RuntimeError("Failed to perform, curl: (7) CONNECT tunnel failed, response 500.")

    with (
        patch.object(parser, "get_active_rotation_remaining_seconds", return_value=12.0),
        patch("asyncio.sleep", new_callable=AsyncMock) as mock_sleep,
    ):
        for _ in range(10):
            await parser._handle_transport_error(err, url, max_timeouts=3)

    assert getattr(parser, "consecutive_timeouts", 0) == 0
    assert mock_sleep.await_count == 10


@pytest.mark.asyncio
async def test_successful_pppoe_recovery_resets_consecutive_timeouts():
    """Issue #2397: Successful PPPoE recovery resets consecutive_timeouts so later rotations do not trip ServerDown."""
    parser = KenbiyaMansionParser()
    url = "https://www.kenbiya.com/list/pre-13/"
    err = RuntimeError("Failed to perform, curl: (7) CONNECT tunnel failed, response 500.")

    with (
        patch.object(parser, "get_active_rotation_remaining_seconds", return_value=0.0),
        patch.object(parser, "_handle_503_with_pppoe_recovery", new_callable=AsyncMock, return_value=True) as mock_rec,
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        for _ in range(10):
            await parser._handle_transport_error(err, url, max_timeouts=3)

    assert mock_rec.await_count == 5
    assert parser.consecutive_timeouts == 0
