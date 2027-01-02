"""Issue #2911: train.py (run_training) 中のオンデマンド外部 GSI HTTP 呼び出し遮断テスト"""

from __future__ import annotations

import os
from unittest.mock import patch

import pytest
from package.ml.training import pipeline
from package.utils.open_data_cache_sync import allow_ondemand_open_geo


def test_suppress_ondemand_open_geo_sets_and_restores_env(monkeypatch):
    """ALLOW_ONDEMAND_OPEN_GEO='1' を一時的に '0' へ強制し、通常終了・例外終了ともに復元すること"""
    monkeypatch.setenv("ALLOW_ONDEMAND_OPEN_GEO", "1")
    with pipeline._suppress_ondemand_open_geo():
        assert os.environ.get("ALLOW_ONDEMAND_OPEN_GEO") == "0"
        assert allow_ondemand_open_geo() is False
    assert os.environ.get("ALLOW_ONDEMAND_OPEN_GEO") == "1"

    monkeypatch.delenv("ALLOW_ONDEMAND_OPEN_GEO", raising=False)
    with pytest.raises(RuntimeError, match="boom"):
        with pipeline._suppress_ondemand_open_geo():
            assert os.environ.get("ALLOW_ONDEMAND_OPEN_GEO") == "0"
            assert allow_ondemand_open_geo() is False
            raise RuntimeError("boom")
    assert "ALLOW_ONDEMAND_OPEN_GEO" not in os.environ


def test_run_training_suppresses_ondemand_open_geo(monkeypatch, tmp_path):
    """run_training() の特徴量抽出・種別学習ループ中に ALLOW_ONDEMAND_OPEN_GEO=0 が強制されること"""
    monkeypatch.setenv("ALLOW_ONDEMAND_OPEN_GEO", "1")
    observed: list[tuple[str, str | None, bool]] = []

    def _fake_stream(*_args, **_kwargs):
        observed.append(("stream", os.environ.get("ALLOW_ONDEMAND_OPEN_GEO"), allow_ondemand_open_geo()))
        return iter([])

    def _fake_train_ptype(ptype, stream, *_args, **_kwargs):
        list(stream)
        observed.append(("train", os.environ.get("ALLOW_ONDEMAND_OPEN_GEO"), allow_ondemand_open_geo()))
        return {
            "ptype": ptype,
            "valid_count": 0,
            "outliers_count": 0,
            "used_dummy": False,
            "duration_sec": 0.1,
            "mem_start_mb": 0.0,
            "mem_end_mb": 0.0,
            "proc_cpu_pct": 0.0,
        }

    with (
        patch.object(pipeline, "get_evaluation_and_duplicate_caches", return_value=({}, set())),
        patch.object(pipeline, "collect_model_classes_by_type", return_value={"mansion": []}),
        patch.object(pipeline, "build_market_master_from_models", return_value={}),
        patch.object(pipeline, "sync_daily_feedback_metadata_from_storage"),
        patch.object(pipeline, "sync_existing_metadata_from_storage"),
        patch.object(pipeline, "load_existing_metadata_dict", return_value={}),
        patch.object(pipeline, "_collect_daily_feedback_for_ptype", return_value={}),
        patch.object(pipeline, "stream_training_feature_chunks", side_effect=_fake_stream),
        patch.object(pipeline, "train_property_type", side_effect=_fake_train_ptype),
        patch.object(pipeline, "save_metadata"),
        patch.object(pipeline, "upload_models_to_storage"),
        patch.object(os.path, "dirname", side_effect=lambda p: str(tmp_path)),
    ):
        pipeline.run_training(target_property_types=["mansion"], allow_dummy_fallback=False)

    assert observed == [
        ("stream", "0", False),
        ("train", "0", False),
    ]
    assert os.environ.get("ALLOW_ONDEMAND_OPEN_GEO") == "1"
