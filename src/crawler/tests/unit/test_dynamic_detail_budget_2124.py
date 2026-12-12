"""Unit tests for Issue #2124: dynamic global detail budget & detail-first company tiers."""
import os
from unittest.mock import patch

from package.utils.resource_limiter import (
    apply_memory_safe_worker_env,
    compute_allocated_detail_concurrency,
    compute_dynamic_global_detail_limit,
    get_resource_aware_concurrency,
)


def test_compute_dynamic_global_detail_limit_tiers():
    assert compute_dynamic_global_detail_limit(avail_mb=800, cpu_count=8) == 4
    assert compute_dynamic_global_detail_limit(avail_mb=1500, cpu_count=8) == 6
    assert compute_dynamic_global_detail_limit(avail_mb=2500, cpu_count=8) == 10
    assert compute_dynamic_global_detail_limit(avail_mb=3500, cpu_count=8) == 12
    assert compute_dynamic_global_detail_limit(avail_mb=5000, cpu_count=8) == 16
    assert compute_dynamic_global_detail_limit(avail_mb=8000, cpu_count=8) == 16
    assert compute_dynamic_global_detail_limit(avail_mb=8000, cpu_count=16) == 20
    assert compute_dynamic_global_detail_limit(avail_mb=5000, cpu_count=8, max_cap=10) == 10
    with patch("package.utils.resource_limiter.detect_available_memory_mb", return_value=None):
        assert compute_dynamic_global_detail_limit(avail_mb=None, cpu_count=8) == 12


def test_compute_allocated_detail_concurrency():
    assert compute_allocated_detail_concurrency(6, 12, active_jobs=1) == 6
    assert compute_allocated_detail_concurrency(6, 12, active_jobs=2) == 6
    assert compute_allocated_detail_concurrency(6, 12, active_jobs=3) == 4
    assert compute_allocated_detail_concurrency(6, 12, active_jobs=4) == 3
    assert compute_allocated_detail_concurrency(6, 12, active_jobs=6) == 2
    assert compute_allocated_detail_concurrency(6, 12, active_jobs=1, is_playwright=True) == 2
    assert compute_allocated_detail_concurrency(6, None, active_jobs=4) == 6


def test_apply_memory_safe_worker_env_dynamic_auto():
    env = {
        "LOCAL_DETAIL_CONCURRENCY": "6",
        "LOCAL_CRAWLER_LOCAL_WORKER_CONCURRENCY": "6",
        "LOCAL_GLOBAL_DETAIL_CONCURRENCY_LIMIT": "auto",
    }
    with patch("os.cpu_count", return_value=8):
        apply_memory_safe_worker_env(env, avail_mb=3500, active_jobs=4, is_playwright=False)
    assert env["EFFECTIVE_GLOBAL_DETAIL_CONCURRENCY_LIMIT"] == "12"
    assert env["LOCAL_DETAIL_CONCURRENCY"] == "3"
    assert env["LOCAL_CRAWLER_LOCAL_WORKER_CONCURRENCY"] == "3"


def test_apply_memory_safe_worker_env_playwright_capped():
    env = {
        "LOCAL_DETAIL_CONCURRENCY": "6",
        "LOCAL_CRAWLER_LOCAL_WORKER_CONCURRENCY": "6",
        "LOCAL_GLOBAL_DETAIL_CONCURRENCY_LIMIT": "auto",
        "ATHOME_DETAIL_CONCURRENCY": "2",
    }
    with patch("os.cpu_count", return_value=8):
        apply_memory_safe_worker_env(env, avail_mb=5000, active_jobs=1, is_playwright=True)
    assert env["LOCAL_DETAIL_CONCURRENCY"] == "2"
    assert env["LOCAL_CRAWLER_LOCAL_WORKER_CONCURRENCY"] == "2"


def test_auto_company_parallel_tiers_detail_first():
    with patch.dict(os.environ, {"LOCAL_CRAWLER_PARALLEL": "auto", "LOCAL_CRAWLER_PLAYWRIGHT_PARALLEL": "1"}, clear=True):
        with patch("os.cpu_count", return_value=8):
            with patch("package.utils.resource_limiter.detect_available_memory_mb", return_value=3500):
                p, pw, _ = get_resource_aware_concurrency()
                assert (p, pw) == (6, 1)
            with patch("package.utils.resource_limiter.detect_available_memory_mb", return_value=1500):
                p, pw, _ = get_resource_aware_concurrency()
                assert (p, pw) == (4, 1)
            with patch("package.utils.resource_limiter.detect_available_memory_mb", return_value=800):
                p, pw, _ = get_resource_aware_concurrency()
                assert (p, pw) == (2, 1)
