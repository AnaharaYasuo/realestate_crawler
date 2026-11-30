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
    """DB scan must filter needs_parser_fix=True records by analyzed_at or last_detail_fetched_at within 3 days (#1951)."""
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
    first_call = mock_filter.call_args_list[0]
    first_args = first_call.args
    first_kwargs = first_call.kwargs
    assert first_kwargs.get("needs_parser_fix") is True
    assert first_kwargs.get("is_published") is True
    assert len(first_args) == 1
    q_str = str(first_args[0])
    assert "analyzed_at__gte" in q_str
    assert "last_detail_fetched_at__gte" in q_str


def test_build_target_includes_missing_required_fields_with_none_analyzed_at():
    """Records with missing required fields (e.g. building area) and analyzed_at=None must become auto-heal targets (#1951)."""
    from datetime import UTC, datetime
    from types import SimpleNamespace

    fetched_at = datetime(2026, 12, 1, 5, 30, 0, tzinfo=UTC)
    ev = SimpleNamespace(
        company="athome",
        property_type="kodate",
        property_id=101,
        property_url="https://www.athome.co.jp/buy_other/1171717507/",
        needs_parser_fix=True,
        data_quality_issue="必須項目欠損 (建物面積が未抽出)",
        heal_status="detected",
        analyzed_at=None,
        last_detail_fetched_at=fetched_at,
        save=MagicMock(),
    )
    prop = SimpleNamespace(
        pageUrl="https://www.athome.co.jp/buy_other/1171717507/",
        propertyName="テスト戸建",
        address="東京都世田谷区1-1-1",
        traffic="東急田園都市線 徒歩10分",
        price=50000000,
        tatemonoMenseki=0,
        tochiMenseki=100.0,
        madori="4LDK",
        chikunengetsuStr="2020年1月",
    )

    with (
        patch.object(auto_heal_parsers, "_resolve_property_for_eval", return_value=prop),
        patch.dict(auto_heal_parsers.MODEL_MAP, {("athome", "kodate"): MagicMock()}),
    ):
        target = auto_heal_parsers._build_target_from_eval_anomaly(ev)

    assert target is not None
    assert target["company"] == "athome"
    assert target["property_type"] == "kodate"
    assert "建物面積が未抽出" in target["reason"]
    assert target["detected_at"] == "2026-12-01 05:30:00"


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
