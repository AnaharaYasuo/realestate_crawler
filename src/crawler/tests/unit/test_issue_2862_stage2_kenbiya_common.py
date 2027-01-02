"""
Issue #2862: 健美家取得のクローラー共通化 (KenbiyaParserBase._getContent) と
ボット認証画面 (athome 等) 誤完了防止の単体テスト。
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

from package.parser.baseParser import (
    ListingEndedException,
    RateLimitedException,
    ServerBusyException,
)
from scripts.ops import fetch_stage2_property_images as fetch_mod


class _FakeEval:
    def __init__(self, company: str, prop_url: str) -> None:
        self.id = 1
        self.company = company
        self.property_type = "tochi"
        self.property_url = prop_url
        self.is_published = True
        self.delisted_at = None
        self.analysis_status = "pending"
        self.visual_extended_attributes = {}

    def save(self, update_fields=None) -> None:
        pass


def test_bot_challenge_html_detected_and_kept_pending():
    html = "<html><title>【アットホーム】認証中</title><body>Click to verify</body></html>".encode()
    assert fetch_mod.is_bot_challenge_html(html) is True
    assert fetch_mod.is_bot_challenge_html(b"<html><title>normal property</title></html>") is False

    ev = _FakeEval("athome", "https://www.athome.co.jp/tochi/123/")

    class _EmptySourceQS:
        def first(self):
            return None

    with patch.object(fetch_mod.PropertyImageSource.objects, "filter", return_value=_EmptySourceQS()):
        saved = fetch_mod.fetch_and_store_images_for_evaluation(
            ev,
            image_storage=SimpleNamespace(),
            http_fetcher=lambda _u: fetch_mod.FetchResult(data=html, status_code=200),
        )

    assert saved == 0
    assert ev.analysis_status == "pending"
    assert ev.is_published is True
    assert ev.visual_extended_attributes["image_fetch_status"] == "fetch_failed"
    assert ev.visual_extended_attributes["image_fetch_error"] == "bot_challenge_detected"


def test_kenbiya_url_routes_to_shared_parser_fetcher():
    assert fetch_mod._is_kenbiya_url("https://www.kenbiya.com/pp2/s/tokyo/re_1/") is True
    assert fetch_mod._is_kenbiya_url("https://evil.example/?next=kenbiya.com") is False
    assert fetch_mod._is_kenbiya_url("https://www.athome.co.jp/tochi/1/") is False

    fake_res = fetch_mod.FetchResult(data=b"<html>ok</html>", status_code=200)
    with patch.object(fetch_mod, "_fetch_kenbiya_html_via_parser", return_value=fake_res) as mock_kenbiya:
        res = fetch_mod._call_html_fetcher(
            fetch_mod._http_get_bytes,
            "https://www.kenbiya.com/pp2/s/tokyo/re_1/",
        )
    mock_kenbiya.assert_called_once_with("https://www.kenbiya.com/pp2/s/tokyo/re_1/")
    assert res == fake_res


def test_fetch_kenbiya_maps_crawler_exceptions_to_http_statuses():
    with patch.object(fetch_mod.asyncio, "run", side_effect=ListingEndedException("gone")):
        res = fetch_mod._fetch_kenbiya_html_via_parser("https://www.kenbiya.com/pp2/re_1/")
        assert res.status_code == 404
        assert res.error == "http_404"

    with patch.object(fetch_mod.asyncio, "run", side_effect=RateLimitedException("429")):
        res = fetch_mod._fetch_kenbiya_html_via_parser("https://www.kenbiya.com/pp2/re_1/")
        assert res.status_code == 429
        assert res.error == "http_429"

    with patch.object(fetch_mod.asyncio, "run", side_effect=ServerBusyException("503")):
        res = fetch_mod._fetch_kenbiya_html_via_parser("https://www.kenbiya.com/pp2/re_1/")
        assert res.status_code == 503
        assert res.error == "http_503"
