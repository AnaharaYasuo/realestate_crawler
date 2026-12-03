"""Regression tests for #2003: pageUrl bulk_update exclusion and IncompatiblePropertyTypeException CB exclusion."""

from types import SimpleNamespace
from unittest.mock import patch

from package.api import api as api_mod
from package.api.api import ParseDetailPageAsyncBase
from package.parser.baseParser import (
    IncompatiblePropertyTypeException,
    SkipPropertyException,
)
from scripts.ops.run_ttl_expired_recrawl import _updatable_model_field_names


def test_updatable_model_field_names_excludes_pk_and_page_url():
    fake_meta = SimpleNamespace(
        concrete_fields=[
            SimpleNamespace(name="id", primary_key=True),
            SimpleNamespace(name="pageUrl", primary_key=False),
            SimpleNamespace(name="price", primary_key=False),
            SimpleNamespace(name="updateDateTime", primary_key=False),
        ]
    )
    fake_model = SimpleNamespace(_meta=fake_meta)
    fields = _updatable_model_field_names(fake_model)
    assert "id" not in fields
    assert "pageUrl" not in fields
    assert fields == ["price", "updateDateTime"]


class _DummyProc(ParseDetailPageAsyncBase):
    def _generateParser(self):
        return None

    def _getApiKey(self):
        return ""

    def _getCloudPararellLimit(self):
        return 1

    def _getLocalPararellLimit(self):
        return 1

    def _getTimeOutSecond(self):
        return 10


def test_incompatible_property_type_does_not_trip_circuit_breaker():
    proc = object.__new__(_DummyProc)
    proc.url = "https://re-guide.jp/investment/420162/"
    proc._get_cooldown_config = lambda: None

    with patch.object(api_mod._detail_circuit_breaker, "record_skip") as mock_record_skip:
        item, should_retry, exc = proc._classify_fetch_exception(
            IncompatiblePropertyTypeException("mansion detected in apartment parser")
        )
        assert (item, should_retry, exc) == (None, False, None)
        mock_record_skip.assert_not_called()


def test_regular_skip_property_still_records_circuit_breaker():
    proc = object.__new__(_DummyProc)
    proc.url = "https://example.com/detail/1/"
    proc._get_cooldown_config = lambda: None

    with patch.object(api_mod._detail_circuit_breaker, "record_skip") as mock_record_skip:
        item, should_retry, exc = proc._classify_fetch_exception(
            SkipPropertyException("transient 503")
        )
        assert (item, should_retry, exc) == (None, False, None)
        mock_record_skip.assert_called_once_with("example.com")
