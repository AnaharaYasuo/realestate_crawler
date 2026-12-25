# -*- coding: utf-8 -*-
"""Unit tests for generate_building_master.py OperationalError 2013 recovery (Issue #2482)."""
from unittest.mock import MagicMock, patch

import pytest
from django.db import OperationalError

from scripts.data_import import generate_building_master as gbm


def test_default_upsert_chunk_size_is_bounded():
    assert 100 <= gbm.DEFAULT_UPSERT_CHUNK_SIZE <= 500


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (OperationalError(2013, "Lost connection to server during query"), True),
        (OperationalError(2006, "MySQL server has gone away"), True),
        (OperationalError(1213, "Deadlock found when trying to get lock"), True),
        (OperationalError(1205, "Lock wait timeout exceeded"), True),
        (OperationalError(1045, "Access denied for user"), False),
    ],
)
def test_is_transient_operational_error(exc, expected):
    assert gbm._is_transient_operational_error(exc) is expected


def test_execute_upsert_chunk_with_retry_recovers_from_2013():
    cursor = MagicMock()
    cursor.execute.side_effect = [
        OperationalError(2013, "Lost connection to server during query"),
        None,
    ]
    ctx = MagicMock()
    ctx.__enter__.return_value = cursor
    ctx.__exit__.return_value = False

    with (
        patch.object(gbm, "close_old_connections") as mock_close_old,
        patch.object(gbm.connection, "cursor", return_value=ctx),
        patch.object(gbm.connection, "close") as mock_conn_close,
        patch.object(gbm.time, "sleep") as mock_sleep,
    ):
        gbm._execute_upsert_chunk_with_retry("INSERT INTO t VALUES (%s)", ["v1"], max_retries=3, base_delay=0.5)

    assert cursor.execute.call_count == 2
    assert mock_close_old.call_count == 2
    mock_conn_close.assert_called_once()
    mock_sleep.assert_called_once_with(0.5)


def test_execute_upsert_chunk_with_retry_raises_non_transient_immediately():
    cursor = MagicMock()
    cursor.execute.side_effect = OperationalError(1045, "Access denied")
    ctx = MagicMock()
    ctx.__enter__.return_value = cursor
    ctx.__exit__.return_value = False

    with (
        patch.object(gbm, "close_old_connections"),
        patch.object(gbm.connection, "cursor", return_value=ctx),
        patch.object(gbm.connection, "close") as mock_conn_close,
        patch.object(gbm.time, "sleep") as mock_sleep,
        pytest.raises(OperationalError),
    ):
        gbm._execute_upsert_chunk_with_retry("INSERT INTO t VALUES (%s)", ["v1"], max_retries=3, base_delay=0.5)

    assert cursor.execute.call_count == 1
    mock_conn_close.assert_not_called()
    mock_sleep.assert_not_called()
