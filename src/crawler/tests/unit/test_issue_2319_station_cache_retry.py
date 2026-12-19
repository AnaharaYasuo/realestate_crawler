# -*- coding: utf-8 -*-
"""
TDD tests for Issue #2319:
1. ensure_station_cache retries transient DB disconnects (e.g. MySQL 2013) with connection reset.
2. ensure_station_cache does NOT latch _station_cache_loaded = True on failure, allowing subsequent recovery.
3. send_recommendations aborts with RuntimeError when station cache cannot be loaded (preventing false depopulated-station exclusion of major stations).
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from django.db import OperationalError

from package.ml.features import reference_data as rd
from scripts.ops import send_recommendations as sr


def test_ensure_station_cache_retries_on_transient_db_disconnect():
    """一時的な DB 切断（MySQL Error 2013）時に接続リセット＋リトライで駅キャッシュを正常ロードできること"""
    rd.reset_reference_caches()
    fake_cls = MagicMock()
    fake_cls.objects.values.side_effect = [
        OperationalError(2013, "Lost connection to MySQL server during query"),
        [
            {"station_name": "赤坂", "passenger_volume": 59699},
            {"station_name": "六本木", "passenger_volume": 78691},
            {"station_name": "谷保", "passenger_volume": 17004},
        ],
    ]

    with (
        patch("package.models.evaluation.StationPotential", fake_cls),
        patch("package.ml.features.reference_data._reset_db_connections") as mock_reset,
        patch("package.ml.features.reference_data.time.sleep"),
    ):
        ok = rd.ensure_station_cache(max_attempts=3)

    assert ok is True
    assert mock_reset.call_count == 1
    assert rd.query_station_volume("赤坂") == 59699
    assert rd.query_station_volume("六本木") == 78691
    assert rd.query_station_volume("谷保") == 17004
    rd.reset_reference_caches()


def test_ensure_station_cache_does_not_latch_loaded_on_failure_and_recovers():
    """全試行失敗時に _station_cache_loaded=True にラッチせず、DB復旧後の次回呼び出しでロード成功すること"""
    rd.reset_reference_caches()
    fake_cls = MagicMock()
    fake_cls.objects.values.side_effect = OperationalError(2013, "Lost connection")

    with (
        patch("package.models.evaluation.StationPotential", fake_cls),
        patch("package.ml.features.reference_data._reset_db_connections"),
        patch("package.ml.features.reference_data.time.sleep"),
    ):
        ok_first = rd.ensure_station_cache(max_attempts=2)

    assert ok_first is False
    assert rd._station_cache_loaded is False
    assert len(rd._station_cache) == 0

    # DB 復旧後の次回呼び出し（query_station_volume 経由）で自動復旧すること
    fake_cls_recovered = MagicMock()
    fake_cls_recovered.objects.values.return_value = [
        {"station_name": "赤坂", "passenger_volume": 59699},
    ]
    with patch("package.models.evaluation.StationPotential", fake_cls_recovered):
        vol = rd.query_station_volume("赤坂")

    assert vol == 59699
    assert rd._station_cache_loaded is True
    rd.reset_reference_caches()


def test_send_recommendations_aborts_if_station_cache_load_fails():
    """send_recommendations() は駅キャッシュがロード不能(False)の場合、空キャッシュで全主要駅を誤除外せず中断すること"""
    with (
        patch.object(sr, "close_old_connections"),
        patch.object(sr, "connections"),
        patch.object(sr, "bound_mysql_timeouts"),
        patch.object(sr, "_notify_status"),
        patch.object(sr, "_notify_recommendation_alert") as mock_alert,
        patch.object(sr, "ensure_station_cache", return_value=False) as mock_ensure,
        patch.object(sr, "_fetch_recommendation_candidates") as mock_fetch,
    ):
        with pytest.raises(RuntimeError, match="StationPotential"):
            sr.send_recommendations()

    assert mock_ensure.call_count == 2
    mock_alert.assert_called_once()
    mock_fetch.assert_not_called()
