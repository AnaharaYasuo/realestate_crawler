"""Regression tests for stale auto-heal filtering and Kenbiya tooltip property name guard (#1444..#1807)."""

from __future__ import annotations

import asyncio
import time
from unittest.mock import MagicMock, patch

from bs4 import BeautifulSoup
from package.parser.kenbiyaParser import KenbiyaTochiParser
from scripts.debug_tools import auto_heal_parsers


class _DummyResponse:
    def __init__(self, status: int, payload: dict):
        self.status = status
        self._payload = payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def json(self):
        return self._payload


class _DummySession:
    def __init__(self, captured_params: list[tuple[str, dict]]):
        self._captured = captured_params

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    def get(self, url: str, headers=None, params=None):
        self._captured.append((url, dict(params or {})))
        if "conversations.list" in url:
            return _DummyResponse(
                200,
                {
                    "ok": True,
                    "channels": [{"id": "C123", "name": "alerts-mansion"}],
                    "response_metadata": {"next_cursor": ""},
                },
            )
        return _DummyResponse(200, {"ok": True, "messages": [{"text": "alert", "ts": str(time.time())}]})


def test_fetch_all_slack_channel_messages_passes_oldest_lookback(monkeypatch):
    """Slack history fetch must pass `oldest` so months-old alerts do not cause zombie issue re-opens."""
    captured: list[tuple[str, dict]] = []
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-test-token")
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)

    with patch("aiohttp.ClientSession", return_value=_DummySession(captured)):
        msgs = asyncio.run(auto_heal_parsers.fetch_all_slack_channel_messages(limit=50, lookback_hours=72))

    assert len(msgs) == 1
    history_calls = [params for url, params in captured if "conversations.history" in url]
    assert len(history_calls) == 1
    assert "oldest" in history_calls[0]
    oldest_val = float(history_calls[0]["oldest"])
    now = time.time()
    assert now - 73 * 3600 <= oldest_val <= now - 71 * 3600


def test_scan_anomalies_filters_needs_parser_fix_by_three_days():
    """DB scan must filter needs_parser_fix=True records by analyzed_at__gte=three_days_ago."""
    mock_qs = MagicMock()
    mock_qs.exists.return_value = True
    mock_qs.__iter__.return_value = iter([])

    with (
        patch.object(auto_heal_parsers, "fetch_slack_error_targets", return_value=[]),
        patch.object(auto_heal_parsers, "scan_logs_for_tracebacks", return_value=[]),
        patch.object(auto_heal_parsers, "_clear_stale_instruction_and_sync_zero"),
        patch.object(auto_heal_parsers.PropertyEvaluation.objects, "filter", return_value=mock_qs) as mock_filter,
    ):
        auto_heal_parsers.scan_anomalies_and_generate_instructions()

    assert mock_filter.call_count >= 1
    first_kwargs = mock_filter.call_args_list[0].kwargs
    assert first_kwargs.get("needs_parser_fix") is True
    assert first_kwargs.get("is_published") is True
    assert "analyzed_at__gte" in first_kwargs


def test_kenbiya_parse_property_name_ignores_tooltip_placeholder():
    """Kenbiya tooltip text must not be used as propertyName; fallback to <title> instead."""
    html = """
    <html>
      <head><title>品川区売地テスト物件｜不動産投資の健美家</title></head>
      <body>
        <dl>
          <dt>物件名</dt>
          <dd>物件に対して情報提供会社が付けた名称を表示。</dd>
        </dl>
      </body>
    </html>
    """
    soup = BeautifulSoup(html, "html.parser")
    parser = KenbiyaTochiParser()
    assert parser._parsePropertyName(soup) == "品川区売地テスト物件"
