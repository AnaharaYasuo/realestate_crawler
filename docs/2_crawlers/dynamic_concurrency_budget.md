# Dynamic Cross-Company Detail Concurrency Budget & Playwright Tuning (Issue #2124)

## 1. Overview
On memory-constrained local production hosts (e.g., 4C/8T, 8 GB RAM), running Playwright (`athome`) concurrently with multiple standard HTTP crawlers requires:
1. Bounding Playwright's internal list-page concurrency (`ATHOME_LIST_CONCURRENCY`, default `2`) and disabling Chromium GPU (`--disable-gpu`) to prevent `0xe0000008` OOM and GPU crashes.
2. Throttling **per-company detail concurrency first** under a dynamic cross-company global budget (`LOCAL_GLOBAL_DETAIL_CONCURRENCY_LIMIT=auto`), and only reducing **cross-company parallel count** (`LOCAL_CRAWLER_PARALLEL=auto`) when available memory drops below 2 GB.

## 2. Dynamic Global Detail Budget (`resource_limiter.py`)
- `compute_dynamic_global_detail_limit(avail_mb, cpu_count, max_cap)`:
  - Computes memory budget from live `detect_available_memory_mb()` (`<1GB: 4`, `<2GB: 6`, `<3GB: 10`, `<4GB: 12`, `<6GB: 16`, `>=6GB: 20`), capped by `max(4, cpu_count * 2)` and optional `max_cap`.
- `compute_allocated_detail_concurrency(per_company_cap, global_limit, active_jobs, is_playwright, playwright_cap)`:
  - Allocates `max(1, min(effective_cap, global_limit // active_jobs))`, keeping Playwright capped at `ATHOME_DETAIL_CONCURRENCY` (default `2`).
- `LOCAL_CRAWLER_PARALLEL=auto`:
  - Preserves legacy defaults when unset; when set to `auto`, keeps 6 companies for 2–8 GB, drops to 4 for `<=2 GB`, and 2 for `<1 GB`.


## Issue #2144: Runtime Dynamic Parent Parallelism, Playwright Detail Cap=1, and TTL Jitter

- **Runtime Dynamic Parent Parallelism (`run_all_crawlers.py`)**: Before launching each queued job, `run_all_crawlers.py` re-evaluates `get_resource_aware_concurrency()` against live available memory and clamps `effective_parallel` / `effective_playwright_parallel` dynamically.
- **Playwright Detail Cap (`resource_limiter.py`)**: `DEFAULT_ATHOME_DETAIL_CONCURRENCY` is capped to `1` (down from `2`) to prevent memory spikes on 8GB hosts.
- **Deterministic TTL Jitter (`differential.py`)**: `_is_ttl_expired()` adds deterministic URL-based jitter (`zlib.crc32(url) % (jitter_days + 1)`, default `jitter_days=7`) so 14-day TTL expirations spread across 14–21 days and avoid thundering-herd refetches.
