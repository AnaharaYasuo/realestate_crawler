"""Unit tests verifying TTL and anomaly recrawl scripts share AdaptiveConcurrencyController SSOT (Issue #2906)."""

from unittest.mock import patch

from package.api.adaptive_concurrency import AdaptiveConcurrencyController
from scripts.ops import run_ttl_expired_recrawl as ttl_recrawl


def test_ietan_registered_in_site_concurrency_caps():
    assert AdaptiveConcurrencyController.SITE_CONCURRENCY_CAPS.get("ietan") == 1


def test_ttl_recrawl_uses_site_concurrency_caps_and_throttling():
    with patch.object(AdaptiveConcurrencyController, "is_throttled", return_value=False):
        assert ttl_recrawl.resolve_company_domain_concurrency("mitsui") == 8
        assert ttl_recrawl.resolve_company_domain_concurrency("nomura") == 8
        assert ttl_recrawl.resolve_company_domain_concurrency("sumifu") == 8
        assert ttl_recrawl.resolve_company_domain_concurrency("century21") == 8
        assert ttl_recrawl.resolve_company_domain_concurrency("mec") == 6
        assert ttl_recrawl.resolve_company_domain_concurrency("daikyo") == 6
        assert ttl_recrawl.resolve_company_domain_concurrency("tokyu") == 4
        assert ttl_recrawl.resolve_company_domain_concurrency("fukuya") == 4
        assert ttl_recrawl.resolve_company_domain_concurrency("totate") == 4
        assert ttl_recrawl.resolve_company_domain_concurrency("smtrc") == 2
        assert ttl_recrawl.resolve_company_domain_concurrency("kenbiya") == 1
        assert ttl_recrawl.resolve_company_domain_concurrency("ietan") == 1

    with patch.object(AdaptiveConcurrencyController, "is_throttled", return_value=True):
        assert ttl_recrawl.resolve_company_domain_concurrency("mitsui") == 2
        assert ttl_recrawl.resolve_company_domain_concurrency("tokyu") == 2
        assert ttl_recrawl.resolve_company_domain_concurrency("kenbiya") == 1
        assert ttl_recrawl.resolve_company_domain_concurrency("ietan") == 1
