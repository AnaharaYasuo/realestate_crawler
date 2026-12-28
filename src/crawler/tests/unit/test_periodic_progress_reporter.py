"""Unit tests for PeriodicProgressReporter (Issue #2530: mandatory 30-minute periodic reporting)."""
import logging
import threading
import time
from unittest.mock import AsyncMock, patch

from package.utils.periodic_progress_reporter import (
    DEFAULT_REPORT_INTERVAL_SECONDS,
    PeriodicProgressReporter,
)


def test_default_interval_is_30_minutes():
    assert DEFAULT_REPORT_INTERVAL_SECONDS == 1800
    reporter = PeriodicProgressReporter(job_name="test_job")
    assert reporter.interval_seconds == 1800


def test_format_message_with_dict_and_string_status():
    reporter = PeriodicProgressReporter(
        job_name="daily_crawl",
        status_provider=lambda: {"completed": 10, "total": 95, "failed": 0},
        notify_slack=False,
    )
    msg = reporter.build_report_message()
    assert "[PeriodicProgressReport]" in msg
    assert "daily_crawl" in msg
    assert "completed=10" in msg
    assert "total=95" in msg
    assert "failed=0" in msg

    reporter_str = PeriodicProgressReporter(
        job_name="ml_pipeline",
        status_provider=lambda: "stage=training",
        notify_slack=False,
    )
    msg_str = reporter_str.build_report_message()
    assert "ml_pipeline" in msg_str
    assert "stage=training" in msg_str


def test_periodic_thread_emits_reports_and_stops_cleanly(caplog):
    emitted = []
    event = threading.Event()

    def _status():
        emitted.append(time.monotonic())
        if len(emitted) >= 2:
            event.set()
        return {"tick": len(emitted)}

    with caplog.at_level(logging.INFO):
        with PeriodicProgressReporter(
            job_name="fast_job",
            status_provider=_status,
            interval_seconds=0.05,
            notify_slack=False,
        ) as reporter:
            assert event.wait(timeout=2.0), "PeriodicProgressReporter did not fire twice in time"
            assert reporter.report_count >= 2

    # Ensure background thread has exited cleanly after context exit
    assert reporter._thread is None or not reporter._thread.is_alive()
    assert any("[PeriodicProgressReport]" in rec.message for rec in caplog.records)


def test_status_provider_and_slack_errors_are_isolated():
    def _boom():
        raise RuntimeError("transient provider error")

    with patch(
        "package.utils.periodic_progress_reporter._send_slack_progress",
        side_effect=RuntimeError("slack unreachable"),
    ):
        reporter = PeriodicProgressReporter(
            job_name="resilient_job",
            status_provider=_boom,
            interval_seconds=1800,
            notify_slack=True,
        )
        # Must never raise even when both status_provider and Slack fail
        msg = reporter.emit_now()
        assert "resilient_job" in msg
        assert "status_error" in msg
        assert reporter.report_count == 1


def test_slack_notification_invoked_when_enabled():
    mock_send = AsyncMock(return_value=True)
    with patch("package.utils.slack.send_crawling_summary_alert", new=mock_send):
        reporter = PeriodicProgressReporter(
            job_name="slack_job",
            status_provider=lambda: {"done": 5},
            interval_seconds=1800,
            notify_slack=True,
        )
        reporter.emit_now()
        mock_send.assert_called_once()
        sent_text = mock_send.call_args[0][0]
        assert "slack_job" in sent_text
        assert "done=5" in sent_text
