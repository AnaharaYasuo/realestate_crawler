"""Unit tests for unified AdaptiveConcurrencyController across all sites and environments (Issue #2901)."""

from unittest.mock import patch

from package.api.adaptive_concurrency import AdaptiveConcurrencyController
from package.api.api import ParseDetailPageAsyncBase


class _DummyDetailApi(ParseDetailPageAsyncBase):
    def __init__(self, company: str):
        self.company = company

    def _generateParser(self):
        return None

    def _getLocalPararellLimit(self):
        return 2

    def _getCloudPararellLimit(self):
        return 2

    def _getTimeOutSecond(self):
        return 60

    def _getApiKey(self):
        return ""


def test_detail_parallel_limit_uses_adaptive_controller_without_is_cloud(monkeypatch):
    monkeypatch.delenv("IS_CLOUD", raising=False)
    monkeypatch.delenv("LOCAL_DETAIL_CONCURRENCY", raising=False)
    monkeypatch.delenv("CLOUD_DETAIL_CONCURRENCY", raising=False)
    monkeypatch.delenv("DETAIL_CONCURRENCY", raising=False)
    monkeypatch.setenv("CONTAINER_ACTIVE_JOBS", "1")

    with patch.object(AdaptiveConcurrencyController, "is_throttled", return_value=False):
        assert _DummyDetailApi("mitsui")._getPararellLimit() == 8
        assert _DummyDetailApi("sumifu")._getPararellLimit() == 8
        assert _DummyDetailApi("tokyu")._getPararellLimit() == 4
        assert _DummyDetailApi("kenbiya")._getPararellLimit() == 1
        assert _DummyDetailApi("seibu")._getPararellLimit() == 15


def test_detail_parallel_limit_respects_local_env_override_and_cap(monkeypatch):
    monkeypatch.delenv("IS_CLOUD", raising=False)
    monkeypatch.setenv("LOCAL_DETAIL_CONCURRENCY", "10")

    with patch.object(AdaptiveConcurrencyController, "is_throttled", return_value=False):
        # mitsui capped at 8 even when env override requests 10
        assert _DummyDetailApi("mitsui")._getPararellLimit() == 8
        # uncapped site gets env override 10
        assert _DummyDetailApi("seibu")._getPararellLimit() == 10


def test_detail_parallel_limit_throttles_under_db_overload(monkeypatch):
    monkeypatch.delenv("IS_CLOUD", raising=False)
    with patch.object(AdaptiveConcurrencyController, "is_throttled", return_value=True):
        assert _DummyDetailApi("mitsui")._getPararellLimit() == 2
        assert _DummyDetailApi("kenbiya")._getPararellLimit() == 1
