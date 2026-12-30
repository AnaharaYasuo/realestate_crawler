"""Issue #2701: HTTP 503 メンテナンスによる SiteCrawlAbortedException の graceful exit 判定テスト。"""

from __future__ import annotations

from package.api.api import SiteCrawlAbortedException


def _is_http_503_maintenance_abort(exc: Exception) -> bool:
    return isinstance(exc, SiteCrawlAbortedException) and (
        "503" in str(exc) or "service unavailable" in str(exc).lower()
    )


def test_site_crawl_aborted_503_is_classified_as_maintenance():
    exc = SiteCrawlAbortedException(
        "Crawl aborted for site 'smtrc': HTTP Status 503 Service Unavailable: https://smtrc.jp/..."
    )
    assert _is_http_503_maintenance_abort(exc) is True


def test_site_crawl_aborted_service_unavailable_case_insensitive():
    exc = SiteCrawlAbortedException("Crawl aborted for site 'keio': Service Unavailable")
    assert _is_http_503_maintenance_abort(exc) is True


def test_site_crawl_aborted_429_is_not_classified_as_503_maintenance():
    exc = SiteCrawlAbortedException("Crawl aborted for site 'kenbiya': HTTP Status 429 Too Many Requests")
    assert _is_http_503_maintenance_abort(exc) is False
