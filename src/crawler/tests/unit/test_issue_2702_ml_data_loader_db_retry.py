"""Issue #2702: package.ml.training.data_loader の DB 一時切断リトライ回帰テスト。"""

from __future__ import annotations

from unittest.mock import patch

import pytest
from django.db import OperationalError

from package.ml.training.data_loader import _execute_with_db_retry


def test_execute_with_db_retry_recovers_after_operational_error():
    """MySQL 2013 Lost connection 発生後に close_old_connections + connection.close して再試行成功すること。"""
    calls = {"count": 0}

    def flaky_query():
        calls["count"] += 1
        if calls["count"] == 1:
            raise OperationalError(2013, "Lost connection to server during query")
        return ["ok"]

    with (
        patch("package.ml.training.data_loader.close_old_connections") as mock_close_old,
        patch("package.ml.training.data_loader.connection") as mock_conn,
        patch("package.ml.training.data_loader.time.sleep") as mock_sleep,
    ):
        result = _execute_with_db_retry(flaky_query, label="test_query", max_retries=3, base_delay=0.1)

    assert result == ["ok"]
    assert calls["count"] == 2
    mock_close_old.assert_called_once()
    mock_conn.close.assert_called_once()
    mock_sleep.assert_called_once_with(0.1)


def test_execute_with_db_retry_raises_after_max_retries():
    """最大試行回数を超えた場合は OperationalError を再送出すること。"""

    def always_fails():
        raise OperationalError(2013, "Lost connection to server during query")

    with (
        patch("package.ml.training.data_loader.close_old_connections"),
        patch("package.ml.training.data_loader.connection"),
        patch("package.ml.training.data_loader.time.sleep"),
        pytest.raises(OperationalError, match="Lost connection"),
    ):
        _execute_with_db_retry(always_fails, label="always_fails", max_retries=2, base_delay=0.01)
