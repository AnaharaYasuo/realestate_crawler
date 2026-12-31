"""Issue #2753: backfill_viewer_property_index の DB 切断リトライおよび JOIN+OR 分割回帰テスト。"""

from __future__ import annotations

from unittest.mock import patch

import pytest
from django.db import OperationalError

from scripts.maintenance import backfill_viewer_property_index as bvp


def test_execute_with_db_retry_recovers_after_2013():
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] == 1:
            raise OperationalError(2013, "Lost connection to server during query")
        return 42

    with (
        patch.object(bvp, "close_old_connections") as mock_close_old,
        patch.object(bvp, "connection") as mock_conn,
        patch.object(bvp.time, "sleep") as mock_sleep,
    ):
        assert bvp._execute_with_db_retry(flaky, label="test", max_retries=3, base_delay=0.1) == 42

    assert calls["n"] == 2
    mock_close_old.assert_called_once()
    mock_conn.close.assert_called_once()
    mock_sleep.assert_called_once_with(0.1)


def test_execute_with_db_retry_raises_after_exhaustion():
    def always_fail():
        raise OperationalError(2013, "Lost connection to server during query")

    with (
        patch.object(bvp, "close_old_connections"),
        patch.object(bvp, "connection"),
        patch.object(bvp.time, "sleep"),
        pytest.raises(OperationalError),
    ):
        bvp._execute_with_db_retry(always_fail, label="fail", max_retries=2, base_delay=0.01)


def test_reconcile_delisted_splits_or_conditions():
    seen_conds = []

    def fake_cond(_model, cond_kwargs, _ts, _chunk_limit):
        seen_conds.append(cond_kwargs)
        return 3

    with patch.object(bvp, "_reconcile_delisted_condition", side_effect=fake_cond):
        total = bvp.reconcile_delisted_viewer_index(batch_size=100)

    assert total == 6
    assert seen_conds == [
        {"evaluation__is_published": False},
        {"evaluation__duplicate_of__isnull": False},
    ]
