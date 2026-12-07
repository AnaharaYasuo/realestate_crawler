"""Unit tests for Issue #2032: DB reconnect 9001/2027 backoff and explicit empty middle page."""
from unittest.mock import MagicMock, patch

import pytest
from django.db import OperationalError

from package.api.api import ParseMiddlePageAsyncBase
from package.api.differential import _DB_RECONNECT_KEYWORDS, _query_existing_records_sync


def test_db_reconnect_keywords_include_9001_and_2027():
    assert "9001" in _DB_RECONNECT_KEYWORDS
    assert "2027" in _DB_RECONNECT_KEYWORDS
    assert "max connect timeout" in _DB_RECONNECT_KEYWORDS
    assert "malformed packet" in _DB_RECONNECT_KEYWORDS


def test_query_existing_records_sync_retries_2027_and_9001_with_backoff():
    mock_model = MagicMock()
    calls = {"n": 0}

    def fake_filter(**kwargs):
        calls["n"] += 1
        qs = MagicMock()
        if calls["n"] == 1:
            qs.values.side_effect = OperationalError(2027, "Received malformed packet")
        elif calls["n"] == 2:
            qs.values.side_effect = OperationalError(
                9001, "Max connect timeout reached while reaching hostgroup 0 after 10128ms"
            )
        else:
            qs.values.return_value = [
                {
                    "pageUrl": "https://www.kenbiya.com/pp1/s/tokyo/test/",
                    "price": 1000,
                    "updateDateTime": None,
                    "inputDateTime": None,
                }
            ]
        return qs

    mock_model.objects.filter.side_effect = fake_filter

    with (
        patch("package.api.differential._recover_db_connection", return_value=True) as mock_rec,
        patch("time.sleep") as mock_sleep,
    ):
        res = _query_existing_records_sync(mock_model, ["https://www.kenbiya.com/pp1/s/tokyo/test/"])

    assert "https://www.kenbiya.com/pp1/s/tokyo/test/" in res
    assert calls["n"] == 3
    assert mock_rec.call_count == 2
    assert [c.args[0] for c in mock_sleep.call_args_list] == [5.0, 15.0]


def test_is_explicit_empty_result_page():
    assert ParseMiddlePageAsyncBase._is_explicit_empty_result_page("<div>条件に一致する物件は見つかりませんでした。</div>") is True
    assert ParseMiddlePageAsyncBase._is_explicit_empty_result_page("<div>該当する物件はありません</div>") is True
    assert ParseMiddlePageAsyncBase._is_explicit_empty_result_page("<div><html>normal page</html></div>") is False
    assert ParseMiddlePageAsyncBase._is_explicit_empty_result_page(None) is False
