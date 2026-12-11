from unittest.mock import patch

from package.utils import resource_limiter


def test_apply_memory_safe_worker_env_sets_defaults_on_low_memory():
    env: dict[str, str] = {}
    result = resource_limiter.apply_memory_safe_worker_env(env, avail_mb=4096)
    assert result["LOCAL_DETAIL_CONCURRENCY"] == "2"
    assert result["LOCAL_CRAWLER_LOCAL_WORKER_CONCURRENCY"] == "2"


def test_apply_memory_safe_worker_env_preserves_explicit_values():
    env = {
        "LOCAL_DETAIL_CONCURRENCY": "4",
        "LOCAL_CRAWLER_LOCAL_WORKER_CONCURRENCY": "3",
    }
    result = resource_limiter.apply_memory_safe_worker_env(env, avail_mb=4096)
    assert result["LOCAL_DETAIL_CONCURRENCY"] == "4"
    assert result["LOCAL_CRAWLER_LOCAL_WORKER_CONCURRENCY"] == "3"


def test_apply_memory_safe_worker_env_skips_high_memory_host():
    env: dict[str, str] = {}
    result = resource_limiter.apply_memory_safe_worker_env(env, avail_mb=16384)
    assert "LOCAL_DETAIL_CONCURRENCY" not in result
    assert "LOCAL_CRAWLER_LOCAL_WORKER_CONCURRENCY" not in result


def test_detect_available_memory_mb_falls_back_to_windows_mem():
    with (
        patch.object(resource_limiter, "_read_cgroup_limit_mb", return_value=None),
        patch.object(resource_limiter, "_read_proc_meminfo_mb", return_value=None),
        patch.object(resource_limiter, "_read_windows_mem_mb", return_value=4500),
    ):
        assert resource_limiter.detect_available_memory_mb() == 4500
