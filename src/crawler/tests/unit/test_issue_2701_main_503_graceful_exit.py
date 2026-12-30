"""Issue #2701: HTTP 503 メンテナンスによる SiteCrawlAbortedException の graceful exit 判定テスト。"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

import main as crawler_main
from package.api.api import SiteCrawlAbortedException


def test_site_crawl_aborted_503_is_classified_as_maintenance():
    exc = SiteCrawlAbortedException(
        "Crawl aborted for site 'smtrc': HTTP Status 503 Service Unavailable: https://smtrc.jp/..."
    )
    assert crawler_main._is_graceful_maintenance_abort(exc) is True


def test_site_crawl_aborted_service_unavailable_case_insensitive():
    exc = SiteCrawlAbortedException("Crawl aborted for site 'keio': Service Unavailable")
    assert crawler_main._is_graceful_maintenance_abort(exc) is True


def test_site_crawl_aborted_429_is_not_classified_as_503_maintenance():
    exc = SiteCrawlAbortedException("Crawl aborted for site 'kenbiya': HTTP Status 429 Too Many Requests")
    assert crawler_main._is_graceful_maintenance_abort(exc) is False


def test_terminate_crawl_gracefully_exits_zero():
    exc = SiteCrawlAbortedException("HTTP Status 503 Service Unavailable")
    stop_event = MagicMock()
    with (
        patch.object(crawler_main, "_shutdown_local_worker_executor_nonblocking") as mock_shutdown,
        patch.object(crawler_main.FailureReporter, "record_job_failure") as mock_record,
        patch.object(crawler_main, "export_job_metrics") as mock_metrics,
        patch.object(crawler_main, "cleanup_crawler_progress") as mock_cleanup,
        pytest.raises(SystemExit) as exit_info,
    ):
        crawler_main._terminate_crawl_gracefully("smtrc", "kodate", exc, stop_event)

    assert exit_info.value.code == 0
    mock_shutdown.assert_called_once()
    mock_record.assert_called_once()
    mock_metrics.assert_called_once_with("smtrc", "kodate", is_empty_result=True)
    stop_event.set.assert_called_once()
    mock_cleanup.assert_called_once_with("smtrc", "kodate")
