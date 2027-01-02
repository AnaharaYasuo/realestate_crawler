"""
Issue #2868: athome / homes / smtrc の PropertyImageSource キャッシュ優先方針の単体テスト。
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

from package.utils.crawl_jobs import (
    CACHE_ONLY_IMAGE_FETCH_COMPANIES,
    is_cache_only_image_fetch_company,
)
from scripts.ops import fetch_stage2_property_images as fetch_mod


class _FakeEval:
    def __init__(self, company: str, prop_url: str) -> None:
        self.id = 1
        self.company = company
        self.property_type = "investment"
        self.property_url = prop_url
        self.is_published = True
        self.delisted_at = None
        self.analysis_status = "pending"
        self.visual_extended_attributes = {}
        self.saved_fields = None

    def save(self, update_fields=None) -> None:
        self.saved_fields = update_fields


def test_cache_only_ssot_companies():
    assert {"athome", "homes", "smtrc"} == CACHE_ONLY_IMAGE_FETCH_COMPANIES
    for co in ("athome", "homes", "smtrc"):
        assert is_cache_only_image_fetch_company(co) is True
    for co in ("kenbiya", "reguide", "mitsui"):
        assert is_cache_only_image_fetch_company(co) is False


def test_cache_only_company_without_cache_skips_http_and_keeps_pending():
    called = False

    def _fail_if_called(_url: str):
        nonlocal called
        called = True
        return fetch_mod.FetchResult(data=b"<html></html>", status_code=200)

    class _EmptySourceQS:
        def first(self):
            return None

    for co in ("athome", "homes", "smtrc"):
        ev = _FakeEval(co, f"https://example.com/{co}/1")
        with patch.object(fetch_mod.PropertyImageSource.objects, "filter", return_value=_EmptySourceQS()):
            saved = fetch_mod.fetch_and_store_images_for_evaluation(
                ev,
                image_storage=SimpleNamespace(),
                http_fetcher=_fail_if_called,
            )
        assert saved == 0
        assert called is False
        assert ev.analysis_status == "pending"
        assert ev.is_published is True
        assert ev.visual_extended_attributes["image_fetch_status"] == "awaiting_cache"


def test_cache_only_company_uses_cached_urls_when_present():
    cached_obj = SimpleNamespace(image_urls=[{"url": "https://img.example.com/1.jpg", "category": "exterior"}])

    class _CachedSourceQS:
        def first(self):
            return cached_obj

    ev = _FakeEval("homes", "https://toushi.homes.co.jp/bukkendetail/index/1/")
    with patch.object(fetch_mod.PropertyImageSource.objects, "filter", return_value=_CachedSourceQS()):
        cands, status, _err = fetch_mod._resolve_image_candidates_with_status(ev, max_images=10)
    assert status == "ok"
    assert cands == [{"url": "https://img.example.com/1.jpg", "category": "exterior"}]


def test_cache_only_company_uses_playwright_fallback_when_enabled():
    class _EmptySourceQS:
        def first(self):
            return None

    ev = _FakeEval("homes", "https://toushi.homes.co.jp/bukkendetail/index/99/")
    fake_html = fetch_mod.FetchResult(data=b"<html></html>", status_code=200)
    fake_cands = [{"url": "https://img.example.com/p1.jpg", "category": "exterior"}]

    with (
        patch.object(fetch_mod.PropertyImageSource.objects, "filter", return_value=_EmptySourceQS()),
        patch.object(fetch_mod, "_fetch_html_with_playwright", return_value=fake_html) as mock_pw,
        patch.object(fetch_mod, "extract_clean_image_candidates", return_value=fake_cands),
        patch.object(fetch_mod, "save_property_image_source") as mock_save,
    ):
        cands, status, _err = fetch_mod._resolve_image_candidates_with_status(
            ev,
            max_images=10,
            allow_playwright_fallback=True,
        )

    mock_pw.assert_called_once_with("https://toushi.homes.co.jp/bukkendetail/index/99/")
    mock_save.assert_called_once()
    assert status == "ok"
    assert cands == fake_cands
