# -*- coding: utf-8 -*-
import sys
from unittest.mock import MagicMock, patch

import pytest

from scripts.debug_tools import auto_heal_parsers
from scripts.ops import run_ml_pipeline


def test_scan_anomalies_does_not_fallback_to_all_published_when_zero_needs_parser_fix(
    tmp_path, monkeypatch
):
    """needs_parser_fix=True が 0 件のとき、全公開物件スキャンへフォールバックしないこと (Issue #1965)."""
    monkeypatch.setattr(auto_heal_parsers, "get_project_root", lambda: str(tmp_path))

    empty_qs = MagicMock()
    empty_qs.exclude.return_value = empty_qs
    empty_qs.__iter__.return_value = iter([])

    filter_mock = MagicMock(return_value=empty_qs)

    with (
        patch.object(auto_heal_parsers, "fetch_slack_error_targets", return_value=[]),
        patch.object(auto_heal_parsers, "scan_logs_for_tracebacks", return_value=[]),
        patch.object(auto_heal_parsers.PropertyEvaluation.objects, "filter", filter_mock),
        patch.object(auto_heal_parsers, "upload_instruction_to_gcs", return_value=True),
    ):
        auto_heal_parsers.scan_anomalies_and_generate_instructions(failed_steps=None)

    assert filter_mock.call_count == 1
    _, kwargs = filter_mock.call_args
    assert kwargs.get("needs_parser_fix") is True
    assert kwargs.get("is_published") is True
    empty_qs.exclude.assert_called_once_with(heal_status="source_data_invalid")


def test_run_command_timeout_kills_process_and_raises():
    """run_command が timeout_sec 超過時にプロセスを終了し RuntimeError を送出すること (Issue #1965)."""
    cmd = [sys.executable, "-c", "import time; time.sleep(10)"]
    with pytest.raises(RuntimeError, match="timed out"):
        run_ml_pipeline.run_command(cmd, "Timeout Test Step", timeout_sec=1)


def test_step_1_5_auto_heal_failure_does_not_block_pipeline():
    """Step 1.5/5 (auto_heal_parsers.py) が失敗・タイムアウトしても後続の割安物件通知をブロックしないこと (Issue #1965)."""
    calls = []

    def fake_run_command(cmd, desc, timeout_sec=None):
        calls.append((desc, timeout_sec))
        if "Step 1.5/5" in desc:
            raise RuntimeError("Step 'Step 1.5/5' timed out after 600s")

    with patch.object(run_ml_pipeline, "run_command", side_effect=fake_run_command):
        run_ml_pipeline._run_self_healing_recrawl_and_validation(
            maintenance_dir="/tmp/m",
            debug_tools_dir="/tmp/d",
            skip_url_check=True,
            skip_recrawl=True,
        )

    step_1_5_calls = [(d, t) for d, t in calls if "Step 1.5/5" in d]
    assert len(step_1_5_calls) == 1
    assert step_1_5_calls[0][1] == 600
