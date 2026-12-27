"""Reusable 30-minute periodic progress reporter for all long-running jobs (Issue #2530).

Every batch/pipeline job in this repository MUST run a ``PeriodicProgressReporter``
(default interval: 1800 seconds = 30 minutes) so operators receive regular progress
heartbeats in both structured logs and Slack without ever blocking or crashing the job.
"""
from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any, Self

logger = logging.getLogger(__name__)

DEFAULT_REPORT_INTERVAL_SECONDS: int = 1800  # 30 minutes
_JST = timezone(timedelta(hours=9))


def _send_slack_progress(message: str, channel: str | None = None) -> bool:
    """Best-effort synchronous wrapper around async Slack helpers."""
    from package.utils.slack import send_crawling_summary_alert, send_dev_report

    async def _dispatch() -> bool:
        if channel:
            return await send_dev_report(message, channel=channel)
        return await send_crawling_summary_alert(message)

    return asyncio.run(_dispatch())


class PeriodicProgressReporter:
    """Background daemon reporter emitting job progress every ``interval_seconds`` (default 30 min)."""

    def __init__(
        self,
        job_name: str,
        status_provider: Callable[[], dict[str, Any] | str] | None = None,
        interval_seconds: float | None = None,
        notify_slack: bool = True,
        slack_channel: str | None = None,
    ) -> None:
        self.job_name = job_name
        self.status_provider = status_provider
        if interval_seconds is None:
            env_interval = os.getenv("PERIODIC_REPORT_INTERVAL_SECONDS")
            self.interval_seconds: float = (
                float(env_interval) if env_interval else float(DEFAULT_REPORT_INTERVAL_SECONDS)
            )
        else:
            self.interval_seconds = float(interval_seconds)
        self.notify_slack = notify_slack
        self.slack_channel = slack_channel
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._started_at: float = time.monotonic()
        self.report_count: int = 0

    def _collect_status_text(self) -> str:
        if self.status_provider is None:
            return "status=running"
        try:
            raw = self.status_provider()
        except Exception as exc:  # noqa: BLE001
            logger.warning("[PeriodicProgressReport] status_provider failed for %s: %s", self.job_name, exc)
            return f"status_error={type(exc).__name__}"

        if isinstance(raw, dict):
            return ", ".join(f"{k}={v}" for k, v in raw.items())
        return str(raw)

    def build_report_message(self) -> str:
        elapsed_min = (time.monotonic() - self._started_at) / 60.0
        now_jst = datetime.now(_JST).strftime("%Y-%m-%d %H:%M:%S JST")
        details = self._collect_status_text()
        return (
            f"⏱️ [PeriodicProgressReport] {self.job_name} | "
            f"経過: {elapsed_min:.1f}分 | 時刻: {now_jst} | {details}"
        )

    def emit_now(self) -> str:
        """Emit one progress report immediately (log + best-effort Slack)."""
        message = self.build_report_message()
        self.report_count += 1
        logger.info(message)
        if self.notify_slack:
            try:
                _send_slack_progress(message, channel=self.slack_channel)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[PeriodicProgressReport] Slack notification skipped/failed for %s: %s",
                    self.job_name,
                    exc,
                )
        return message

    def _run_loop(self) -> None:
        interval = max(self.interval_seconds, 0.01)
        while not self._stop_event.wait(timeout=interval):
            self.emit_now()

    def start(self) -> PeriodicProgressReporter:
        if self._thread is not None and self._thread.is_alive():
            return self
        self._started_at = time.monotonic()
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop,
            name=f"periodic-report-{self.job_name}",
            daemon=True,
        )
        self._thread.start()
        return self

    def stop(self, timeout: float = 5.0) -> None:
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=timeout)
        self._thread = None

    def __enter__(self) -> Self:
        return self.start()


    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.stop()
