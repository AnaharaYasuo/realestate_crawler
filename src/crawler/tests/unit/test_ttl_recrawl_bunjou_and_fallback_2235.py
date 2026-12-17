"""Unit tests for Issue #2235: livable /kounyu/bunjou/ exclusion and GCE fallback chain."""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest

from package.utils.gcp_iap_tunnel import ZoneResourcePoolExhaustedError
from scripts.ops import run_ttl_expired_recrawl as recrawl


def test_livable_bunjou_classified_as_business_excluded_in_batch_and_single():
    target = recrawl.TtlTarget(
        property_url="https://www.livable.co.jp/kounyu/bunjou/D14269005/",
        company="tokyu",
        property_type="kodate",
    )

    batch_outcome = asyncio.run(
        recrawl._fetch_and_enqueue_batch_target(
            target=target,
            timeout_sec=10,
            shared_session=MagicMock(),
            db_runner=MagicMock(),
            domain_concurrency=1,
            db_batch_buffer=MagicMock(),
        )
    )
    assert batch_outcome == "business_excluded"

    single_outcome = asyncio.run(
        recrawl.crawl_single_ttl_target(
            target=target,
            timeout_sec=10,
            session=MagicMock(),
            db_runner=MagicMock(),
            domain_concurrency=1,
        )
    )
    assert single_outcome == "business_excluded"


def test_start_proxysql_python_iterates_fallback_machine_types():
    ctx = recrawl.LocalProdInfraContext(infra_backend="python")
    mock_client = MagicMock()
    # Initial start fails, e2-small fails, e2-medium fails, n2-standard-2 succeeds.
    mock_client.start_instance.side_effect = [
        ZoneResourcePoolExhaustedError("t2d-standard-1 exhausted"),
        ZoneResourcePoolExhaustedError("e2-small exhausted"),
        ZoneResourcePoolExhaustedError("e2-medium exhausted"),
        None,
    ]
    ctx._gce_rest_client = mock_client

    ctx._start_proxysql_python()

    tried_types = [
        call.kwargs["machine_type"]
        for call in mock_client.set_machine_type.call_args_list
    ]
    assert tried_types == list(recrawl._PROXYSQL_FALLBACK_MACHINE_TYPES[:3])
    assert mock_client.start_instance.call_count == 4


def test_start_proxysql_python_reraises_when_all_fallbacks_exhausted():
    ctx = recrawl.LocalProdInfraContext(infra_backend="python")
    mock_client = MagicMock()
    mock_client.start_instance.side_effect = ZoneResourcePoolExhaustedError("all exhausted")
    ctx._gce_rest_client = mock_client

    with pytest.raises(ZoneResourcePoolExhaustedError):
        ctx._start_proxysql_python()

    assert mock_client.set_machine_type.call_count == len(recrawl._PROXYSQL_FALLBACK_MACHINE_TYPES)
