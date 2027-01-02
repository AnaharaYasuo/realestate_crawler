"""
Issue #2857: Stage 2 画像取得の HTTP ステータス別ハンドリングと warning ログ化の単体テスト。
"""

from __future__ import annotations

import logging
import urllib.error
from types import SimpleNamespace
from unittest.mock import patch

from package.utils.batch_image_pipeline import DELIVERABLE_ANALYSIS_STATUS
from scripts.ops import fetch_stage2_property_images as fetch_mod


class _FakeEval:
    def __init__(self, prop_url: str = "https://example.com/prop/1") -> None:
        self.id = 1
        self.company = "reguide"
        self.property_type = "kodate"
        self.property_url = prop_url
        self.is_published = True
        self.delisted_at = None
        self.analysis_status = "pending"
        self.visual_extended_attributes = {}
        self.saved_fields = None

    def save(self, update_fields=None) -> None:
        self.saved_fields = update_fields


def test_http_get_result_logs_warning_and_returns_status_code(caplog):
    err = urllib.error.HTTPError(
        url="https://smtrc.jp/detail/1",
        code=503,
        msg="Service Unavailable",
        hdrs=None,
        fp=None,
    )
    with (
        caplog.at_level(logging.WARNING),
        patch.object(fetch_mod.urllib.request, "urlopen", side_effect=err),
    ):
        res = fetch_mod._http_get_result("https://smtrc.jp/detail/1")

    assert res.data is None
    assert res.status_code == 503
    assert res.error == "http_503"
    assert any("503" in rec.message for rec in caplog.records)


def test_user_agent_is_browser_compatible():
    assert "EstateScopeImageFetcher" not in fetch_mod._USER_AGENT
    assert "Mozilla/5.0" in fetch_mod._USER_AGENT


def test_fetch_marks_404_as_delisted_not_completed():
    ev = _FakeEval("https://toushi.homes.co.jp/bukkendetail/index/1/")

    class _EmptySourceQS:
        def first(self):
            return None

    with patch.object(fetch_mod.PropertyImageSource.objects, "filter", return_value=_EmptySourceQS()):
        saved = fetch_mod.fetch_and_store_images_for_evaluation(
            ev,
            image_storage=SimpleNamespace(),
            http_fetcher=lambda _u: fetch_mod.FetchResult(data=None, status_code=404, error="http_404"),
        )

    assert saved == 0
    assert ev.is_published is False
    assert ev.delisted_at is not None
    assert ev.analysis_status == "pending"
    assert ev.visual_extended_attributes["image_fetch_status"] == "delisted"


def test_fetch_marks_503_as_fetch_failed_keeping_pending():
    ev = _FakeEval("https://smtrc.jp/detail/CompareDetails?propertyCode=TEST")

    class _EmptySourceQS:
        def first(self):
            return None

    with patch.object(fetch_mod.PropertyImageSource.objects, "filter", return_value=_EmptySourceQS()):
        saved = fetch_mod.fetch_and_store_images_for_evaluation(
            ev,
            image_storage=SimpleNamespace(),
            http_fetcher=lambda _u: fetch_mod.FetchResult(data=None, status_code=503, error="http_503"),
        )

    assert saved == 0
    assert ev.is_published is True
    assert ev.analysis_status == "pending"
    assert ev.visual_extended_attributes["image_fetch_status"] == "fetch_failed"
    assert ev.visual_extended_attributes["image_fetch_error"] == "http_503"


def test_fetch_marks_200_empty_html_as_no_images_completed():
    ev = _FakeEval("https://example.com/prop/empty")

    class _EmptySourceQS:
        def first(self):
            return None

    with (
        patch.object(fetch_mod.PropertyImageSource.objects, "filter", return_value=_EmptySourceQS()),
        patch.object(fetch_mod, "extract_clean_image_candidates", return_value=[]),
    ):
        saved = fetch_mod.fetch_and_store_images_for_evaluation(
            ev,
            image_storage=SimpleNamespace(),
            http_fetcher=lambda _u: fetch_mod.FetchResult(data=b"<html></html>", status_code=200),
        )

    assert saved == 0
    assert ev.is_published is True
    assert ev.analysis_status == DELIVERABLE_ANALYSIS_STATUS
    assert ev.visual_extended_attributes["image_fetch_status"] == "no_images"
