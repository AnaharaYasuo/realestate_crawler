import asyncio
import pytest

from package.parser.athomeParser import AthomeParser


def test_athome_default_pw_concurrency_is_one(monkeypatch):
    """Issue #2389: AtHome defaults to Playwright concurrency 1 even if LOCAL_DETAIL_CONCURRENCY is higher."""
    monkeypatch.delenv("ATHOME_PLAYWRIGHT_CONCURRENCY", raising=False)
    monkeypatch.setenv("LOCAL_DETAIL_CONCURRENCY", "4")
    assert AthomeParser._athome_get_pw_concurrency() == 1

    monkeypatch.setenv("ATHOME_PLAYWRIGHT_CONCURRENCY", "3")
    assert AthomeParser._athome_get_pw_concurrency() == 3


def test_athome_compute_dynamic_concurrency_throttles_and_relaxes(monkeypatch):
    """Issue #2389: Dynamic concurrency lowers on tight memory and relaxes back up when resolved."""
    monkeypatch.setenv("ATHOME_MEM_CRITICAL_MB", "768")
    monkeypatch.setenv("ATHOME_MEM_SEVERE_MB", "1536")

    # Critical -> 0 (pause)
    assert AthomeParser._athome_compute_dynamic_concurrency(3, avail_mb=500.0) == 0
    # Severe -> 1
    assert AthomeParser._athome_compute_dynamic_concurrency(3, avail_mb=1024.0) == 1
    # Normal -> relaxed back to cap (3)
    assert AthomeParser._athome_compute_dynamic_concurrency(3, avail_mb=2500.0) == 3
    # Unknown memory -> fallback to cap
    assert AthomeParser._athome_compute_dynamic_concurrency(3, avail_mb=None) == 3


@pytest.mark.asyncio
async def test_dynamic_memory_gate_pauses_then_relaxes_on_recovery(monkeypatch):
    """Issue #2389: Gate pauses under critical memory and automatically resumes & relaxes on recovery."""
    monkeypatch.setenv("ATHOME_MEM_CRITICAL_MB", "768")
    monkeypatch.setenv("ATHOME_MEM_SEVERE_MB", "1536")

    mem_state = {"avail_mb": 400.0}
    monkeypatch.setattr(
        AthomeParser,
        "_athome_get_available_memory_mb",
        classmethod(lambda cls: mem_state["avail_mb"]),
    )

    gate = AthomeParser._DynamicMemoryConcurrencyGate(
        AthomeParser,
        max_concurrency=2,
        poll_interval_sec=0.02,
        pause_max_wait_sec=5.0,
    )

    entered = []
    max_concurrent = 0
    current = 0

    async def worker(idx: int):
        nonlocal current, max_concurrent
        async with gate:
            entered.append(idx)
            current += 1
            max_concurrent = max(max_concurrent, current)
            await asyncio.sleep(0.08)
            current -= 1

    t1 = asyncio.create_task(worker(1))
    t2 = asyncio.create_task(worker(2))

    # While memory is critical (400MB), neither worker should enter
    await asyncio.sleep(0.06)
    assert entered == []

    # Memory recovers to normal (2500MB) -> both workers can now run concurrently (cap=2)
    mem_state["avail_mb"] = 2500.0
    await asyncio.gather(t1, t2)

    assert sorted(entered) == [1, 2]
    assert max_concurrent == 2
