"""Issue #2713: validate_data.py の Dirty Check + bulk_update 高速化回帰テスト。"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.db import OperationalError

from scripts.maintenance import validate_data as vd


def _make_eval(**overrides):
    defaults = {
        "pk": 1,
        "property_url": "https://example.com/1",
        "is_published": True,
        "delisted_at": None,
        "needs_recrawl": False,
        "needs_parser_fix": False,
        "data_quality_issue": "",
        "heal_status": "healthy",
        "first_stage_predicted_price": 5000.0,
        "second_stage_predicted_price": 5100.0,
        "dcf_theoretical_price": 4900.0,
        "is_first_stage_passed": True,
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def test_persist_eval_changes_skips_unchanged_and_bulk_updates_dirty():
    orig_clean = _make_eval(pk=1, property_url="https://example.com/1")
    updated_clean = _make_eval(pk=1, property_url="https://example.com/1")

    orig_dirty = _make_eval(pk=2, property_url="https://example.com/2", needs_recrawl=False)
    updated_dirty = _make_eval(pk=2, property_url="https://example.com/2", needs_recrawl=True)

    eval_lookup = {
        "https://example.com/1": orig_clean,
        "https://example.com/2": orig_dirty,
    }
    results = [
        ({"url": "https://example.com/1", "status": "valid"}, updated_clean),
        ({"url": "https://example.com/2", "status": "invalid"}, updated_dirty),
    ]

    with (
        patch.object(vd.transaction, "atomic", return_value=MagicMock()),
        patch.object(vd.PropertyEvaluation.objects, "bulk_update") as mock_bulk,
    ):
        errs = vd._persist_eval_changes(results, eval_lookup)

    assert errs == 0
    from package.ml.constants import EVAL_DB_WRITE_BATCH_SIZE

    mock_bulk.assert_called_once_with(
        [updated_dirty], vd._TRACKED_EVAL_FIELDS, batch_size=EVAL_DB_WRITE_BATCH_SIZE
    )


def test_persist_eval_changes_falls_back_to_individual_save_on_operational_error():
    orig_dirty = _make_eval(pk=10, property_url="https://example.com/10", heal_status="healthy")
    updated_dirty = _make_eval(pk=10, property_url="https://example.com/10", heal_status="detected")

    eval_lookup = {"https://example.com/10": orig_dirty}
    results = [({"url": "https://example.com/10", "status": "invalid"}, updated_dirty)]

    with (
        patch.object(vd.transaction, "atomic", return_value=MagicMock()),
        patch.object(
            vd.PropertyEvaluation.objects,
            "bulk_update",
            side_effect=OperationalError(1205, "Lock wait timeout exceeded"),
        ),
        patch.object(vd, "_safe_reset_connection") as mock_reset,
        patch.object(vd, "_save_eval_with_retry") as mock_save,
    ):
        errs = vd._persist_eval_changes(results, eval_lookup)

    assert errs == 0
    mock_reset.assert_called_once()
    mock_save.assert_called_once_with(updated_dirty)
