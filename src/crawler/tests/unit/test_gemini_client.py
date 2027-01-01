from unittest.mock import MagicMock

import pytest

from package.utils.gemini_client import (
    call_with_gemini_key_fallback,
    get_gemini_api_key_candidates,
    is_gemini_rate_limit_error,
)


def test_get_candidates_orders_free_tier_first(monkeypatch):
    monkeypatch.setenv("GEMINI_FREE_TIER_API_KEY", "free-key")
    monkeypatch.setenv("GEMINI_API_KEY", "paid-key")
    assert get_gemini_api_key_candidates() == [
        ("free_tier", "free-key"),
        ("paid", "paid-key"),
    ]


def test_get_candidates_deduplicates_identical_keys(monkeypatch):
    monkeypatch.setenv("GEMINI_FREE_TIER_API_KEY", "same-key")
    monkeypatch.setenv("GEMINI_API_KEY", "same-key")
    assert get_gemini_api_key_candidates() == [("free_tier", "same-key")]


def test_is_rate_limit_error():
    assert is_gemini_rate_limit_error(Exception("429 RESOURCE_EXHAUSTED"))
    assert is_gemini_rate_limit_error(Exception("Quota exceeded for quota metric"))
    assert not is_gemini_rate_limit_error(ValueError("invalid argument"))


def test_free_tier_retries_with_backoff_before_fallback(monkeypatch):
    monkeypatch.setenv("GEMINI_FREE_TIER_API_KEY", "free-key")
    monkeypatch.setenv("GEMINI_API_KEY", "paid-key")
    sleeps = []
    calls = []

    def fn(api_key):
        calls.append(api_key)
        if len(calls) <= 2:
            raise RuntimeError("429 RESOURCE_EXHAUSTED")
        return f"ok:{api_key}"

    result = call_with_gemini_key_fallback(
        fn,
        max_retries_per_key=2,
        base_delay_sec=1.0,
        sleep_fn=sleeps.append,
    )
    assert result == "ok:free-key"
    assert calls == ["free-key", "free-key", "free-key"]
    assert sleeps == [1.0, 2.0]


def test_fallback_to_paid_after_free_tier_exhausts_retries(monkeypatch):
    monkeypatch.setenv("GEMINI_FREE_TIER_API_KEY", "free-key")
    monkeypatch.setenv("GEMINI_API_KEY", "paid-key")
    sleeps = []
    calls = []

    def fn(api_key):
        calls.append(api_key)
        if api_key == "free-key":
            raise RuntimeError("429 Too Many Requests")
        return f"ok:{api_key}"

    result = call_with_gemini_key_fallback(
        fn,
        max_retries_per_key=2,
        base_delay_sec=0.5,
        sleep_fn=sleeps.append,
    )
    assert result == "ok:paid-key"
    assert calls == ["free-key", "free-key", "free-key", "paid-key"]
    assert sleeps == [0.5, 1.0]


def test_non_rate_limit_error_raises_immediately(monkeypatch):
    monkeypatch.setenv("GEMINI_FREE_TIER_API_KEY", "free-key")
    monkeypatch.setenv("GEMINI_API_KEY", "paid-key")
    sleep_mock = MagicMock()
    calls = []

    def fn(api_key):
        calls.append(api_key)
        raise ValueError("bad request")

    with pytest.raises(ValueError, match="bad request"):
        call_with_gemini_key_fallback(fn, max_retries_per_key=3, sleep_fn=sleep_mock)

    assert calls == ["free-key"]
    sleep_mock.assert_not_called()


def test_execute_gemini_report_call_prefers_free_tier_key(monkeypatch):
    from package.ml import report_generator

    monkeypatch.setenv("GEMINI_FREE_TIER_API_KEY", "free-key")
    monkeypatch.setenv("GEMINI_API_KEY", "paid-key")

    called_keys = []
    limiter = MagicMock()
    monkeypatch.setattr("package.utils.gemini_rate_limiter.get_gemini_flash_limiter", lambda: limiter)
    monkeypatch.setattr(
        report_generator,
        "_call_gemini_api",
        lambda model, api_key, prompt: called_keys.append(api_key) or {"ok": True},
    )

    res = report_generator._execute_gemini_report_call("prompt", "paid-key", "gemini-2.5-flash")
    assert res == {"ok": True}
    assert called_keys == ["free-key"]


def test_execute_gemini_report_call_falls_back_to_paid_key(monkeypatch):
    from package.ml import report_generator

    monkeypatch.setenv("GEMINI_FREE_TIER_API_KEY", "free-key")
    monkeypatch.setenv("GEMINI_API_KEY", "paid-key")

    called_keys = []
    limiter = MagicMock()
    monkeypatch.setattr("package.utils.gemini_rate_limiter.get_gemini_flash_limiter", lambda: limiter)

    def fake_call(model, api_key, prompt):
        called_keys.append(api_key)
        return {"ok": True, "key": api_key} if api_key == "paid-key" else None

    monkeypatch.setattr(report_generator, "_call_gemini_api", fake_call)

    res = report_generator._execute_gemini_report_call("prompt", "paid-key", "gemini-2.5-flash")
    assert res == {"ok": True, "key": "paid-key"}
    assert "free-key" in called_keys
    assert "paid-key" in called_keys
