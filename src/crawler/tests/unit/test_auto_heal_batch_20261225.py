from unittest.mock import MagicMock, patch

import pytest

from package.parser.smtrcParser import SmtrcParser
from package.utils.storage import ObjectStorageManager


class _FakeInvalidResponse(Exception):
    def __init__(self, status_code: int):
        super().__init__(f"('Request failed with status code', {status_code}, 'Expected one of', <HTTPStatus.OK: 200>)")
        self.code = status_code


def _make_gcs_manager():
    mgr = ObjectStorageManager.__new__(ObjectStorageManager)
    mgr.is_gcs = True
    mgr.bucket_name = "test-bucket"
    mgr.gcs_client = MagicMock()
    mgr.gcs_client._credentials = MagicMock()
    mgr.gcs_bucket = MagicMock()
    mgr.s3_client = None
    return mgr


def test_gcs_upload_bytes_retries_on_transient_403():
    mgr = _make_gcs_manager()
    blob = MagicMock()
    blob.upload_from_string.side_effect = [_FakeInvalidResponse(403), None]
    mgr.gcs_bucket.blob.return_value = blob

    with patch("package.utils.storage.time.sleep") as mock_sleep:
        result = mgr.upload_bytes(b'{"ok": true}', "runs/test.json")

    assert result == "gs://test-bucket/runs/test.json"
    assert blob.upload_from_string.call_count == 2
    mock_sleep.assert_called_once_with(0.5)
    mgr.gcs_client._credentials.refresh.assert_called_once()


def test_gcs_upload_bytes_raises_after_max_retries():
    mgr = _make_gcs_manager()
    blob = MagicMock()
    blob.upload_from_string.side_effect = _FakeInvalidResponse(403)
    mgr.gcs_bucket.blob.return_value = blob

    with patch("package.utils.storage.time.sleep") as mock_sleep:
        with pytest.raises(_FakeInvalidResponse):
            mgr.upload_bytes(b"data", "runs/fail.json")

    assert blob.upload_from_string.call_count == 3
    assert mock_sleep.call_count == 2


def test_gcs_upload_image_bytes_does_not_retry_non_retryable_error():
    mgr = _make_gcs_manager()
    blob = MagicMock()
    blob.upload_from_string.side_effect = ValueError("invalid payload")
    mgr.gcs_bucket.blob.return_value = blob

    with patch("package.utils.storage.time.sleep") as mock_sleep:
        with pytest.raises(ValueError, match="invalid payload"):
            mgr.upload_image_bytes(b"img", "img.jpg")

    assert blob.upload_from_string.call_count == 1
    mock_sleep.assert_not_called()


def test_smtrc_proxy_url_resolution(monkeypatch):
    monkeypatch.delenv("SMTRC_PROXY_URL", raising=False)
    monkeypatch.delenv("RESIDENTIAL_PROXY_URL", raising=False)
    assert SmtrcParser._get_smtrc_proxy_url() is None

    monkeypatch.setenv("RESIDENTIAL_PROXY_URL", "http://res-proxy:8080")
    assert SmtrcParser._get_smtrc_proxy_url() == "http://res-proxy:8080"

    monkeypatch.setenv("SMTRC_PROXY_URL", "http://smtrc-proxy:8080")
    assert SmtrcParser._get_smtrc_proxy_url() == "http://smtrc-proxy:8080"


def test_smtrc_curl_cffi_uses_residential_proxy_and_falls_back(monkeypatch):
    monkeypatch.setenv("RESIDENTIAL_PROXY_URL", "http://res-proxy:8080")
    monkeypatch.delenv("SMTRC_PROXY_URL", raising=False)

    ok_resp = MagicMock(status_code=200, content=b"x" * 2000)
    with patch("curl_cffi.requests.get", return_value=ok_resp) as mock_get:
        status, body = SmtrcParser._sync_smtrc_curl_cffi_get("https://smtrc.jp/list/test")

    assert status == 200
    assert len(body) == 2000
    mock_get.assert_called_once_with(
        "https://smtrc.jp/list/test",
        impersonate="chrome124",
        proxies={"http": "http://res-proxy:8080", "https": "http://res-proxy:8080"},
        timeout=20,
    )

    blocked_resp = MagicMock(status_code=403, content=b"blocked")
    direct_resp = MagicMock(status_code=200, content=b"y" * 2000)
    with patch("curl_cffi.requests.get", side_effect=[blocked_resp, direct_resp]) as mock_get2:
        status2, body2 = SmtrcParser._sync_smtrc_curl_cffi_get("https://smtrc.jp/list/test")

    assert status2 == 200
    assert len(body2) == 2000
    assert mock_get2.call_count == 2
