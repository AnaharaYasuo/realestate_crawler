"""Shared Gemini API key selection, exponential backoff retry, and fallback helper.

Tries ``GEMINI_FREE_TIER_API_KEY`` first with exponential backoff retries on
rate-limit errors (HTTP 429 / ``RESOURCE_EXHAUSTED`` / quota errors). Only
after all retries on the free-tier key are exhausted does it fall back to
``GEMINI_API_KEY``.
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable
from typing import TypeVar

logger = logging.getLogger(__name__)

T = TypeVar("T")

_RATE_LIMIT_MARKERS = (
    "429",
    "RESOURCE_EXHAUSTED",
    "rate limit",
    "ratelimit",
    "quota exceeded",
    "too many requests",
)


def is_gemini_rate_limit_error(exc: BaseException) -> bool:
    """Return True if *exc* looks like a Gemini rate-limit / quota error."""
    status_code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if status_code == 429:
        return True
    msg = str(exc).lower()
    return any(marker.lower() in msg for marker in _RATE_LIMIT_MARKERS)


def get_gemini_api_key_candidates() -> list[tuple[str, str]]:
    """Return ordered ``(label, api_key)`` candidates: free tier first, paid second.

    Duplicate or empty keys are omitted.
    """
    candidates: list[tuple[str, str]] = []
    seen: set[str] = set()
    for label, env_name in (
        ("free_tier", "GEMINI_FREE_TIER_API_KEY"),
        ("paid", "GEMINI_API_KEY"),
    ):
        val = (os.getenv(env_name) or "").strip()
        if val and val not in seen:
            candidates.append((label, val))
            seen.add(val)
    return candidates


def _execute_with_backoff(
    fn: Callable[[str], T],
    api_key: str,
    *,
    is_free_tier: bool,
    max_retries: int,
    base_delay_sec: float,
    max_delay_sec: float,
    sleep_fn: Callable[[float], None],
) -> T:
    """Invoke *fn* for a single key with exponential backoff on rate limits."""
    tier_name = "free_tier" if is_free_tier else "paid"
    for attempt in range(max_retries + 1):
        try:
            return fn(api_key)
        except Exception as exc:  # noqa: BLE001
            if not is_gemini_rate_limit_error(exc):
                raise
            if attempt >= max_retries:
                raise
            delay = min(base_delay_sec * (2 ** attempt), max_delay_sec)
            logger.warning(
                "Gemini rate limit on %s tier (attempt %d/%d). Retrying in %.2fs.",
                tier_name,
                attempt + 1,
                max_retries,
                delay,
            )
            sleep_fn(delay)
    raise RuntimeError("Gemini call exited retry loop unexpectedly.")


def call_with_gemini_key_fallback(
    fn: Callable[[str], T],
    *,
    max_retries_per_key: int = 3,
    base_delay_sec: float = 1.0,
    max_delay_sec: float = 16.0,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> T:
    """Execute ``fn(api_key)`` trying free-tier first with exponential backoff.

    On rate-limit errors (429 / ``RESOURCE_EXHAUSTED``), retries the current key
    up to *max_retries_per_key* times with exponential backoff before falling
    back to the next key (``GEMINI_API_KEY``). Non-rate-limit errors are raised
    immediately.
    """
    candidates = get_gemini_api_key_candidates()
    if not candidates:
        raise RuntimeError("Neither GEMINI_FREE_TIER_API_KEY nor GEMINI_API_KEY is configured.")

    last_exc: BaseException | None = None
    for key_idx, (label, api_key) in enumerate(candidates):
        is_free_tier = label == "free_tier"
        has_fallback = key_idx < len(candidates) - 1
        try:
            return _execute_with_backoff(
                fn,
                api_key,
                is_free_tier=is_free_tier,
                max_retries=max_retries_per_key,
                base_delay_sec=base_delay_sec,
                max_delay_sec=max_delay_sec,
                sleep_fn=sleep_fn,
            )
        except Exception as exc:  # noqa: BLE001
            if not is_gemini_rate_limit_error(exc) or not has_fallback:
                raise
            last_exc = exc
            logger.warning(
                "Gemini %s tier exhausted %d rate-limit retries. Falling back to next tier.",
                "free_tier" if is_free_tier else "paid",
                max_retries_per_key,
            )

    if last_exc is not None:
        raise last_exc
    raise RuntimeError("Gemini call failed without raising an exception.")
