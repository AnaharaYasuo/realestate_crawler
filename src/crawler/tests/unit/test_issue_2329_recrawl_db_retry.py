"""Regression tests for Issue #2329: recrawl_anomalies DB disconnect retry."""
from unittest.mock import patch

import pytest
from django.db import OperationalError

from scripts.maintenance.recrawl_anomalies import TargetPropertyRef, fetch_assigned_targets


def test_fetch_assigned_targets_retries_on_operational_error_2013():
    expected = [TargetPropertyRef("https://ls1.odakyu-chukai.com/properties/53", 1)]
    calls = {"count": 0}

    def flaky_fetch(**_kwargs):
        calls["count"] += 1
        if calls["count"] == 1:
            raise OperationalError(2013, "Lost connection to server during query")
        return expected

    with (
        patch("scripts.maintenance.recrawl_anomalies._fetch_assigned_targets_once", side_effect=flaky_fetch),
        patch("scripts.maintenance.recrawl_anomalies.close_old_connections") as mock_close_old,
        patch("scripts.maintenance.recrawl_anomalies.connection") as mock_conn,
        patch("scripts.maintenance.recrawl_anomalies.time.sleep") as mock_sleep,
    ):
        result = fetch_assigned_targets(task_index=0, task_count=8)

    assert result == expected
    assert calls["count"] == 2
    assert mock_close_old.call_count >= 2
    mock_conn.close.assert_called_once()
    mock_sleep.assert_called_once_with(1.0)


def test_fetch_assigned_targets_raises_after_max_retries():
    err = OperationalError(2013, "Lost connection to server during query")
    with (
        patch("scripts.maintenance.recrawl_anomalies._fetch_assigned_targets_once", side_effect=err) as mock_fetch,
        patch("scripts.maintenance.recrawl_anomalies.close_old_connections"),
        patch("scripts.maintenance.recrawl_anomalies.connection") as mock_conn,
        patch("scripts.maintenance.recrawl_anomalies.time.sleep") as mock_sleep,
    ):
        with pytest.raises(OperationalError):
            fetch_assigned_targets(task_index=0, task_count=8, max_retries=3)

    assert mock_fetch.call_count == 3
    assert mock_conn.close.call_count == 3
    assert mock_sleep.call_count == 2
