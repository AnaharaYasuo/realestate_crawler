# List Crawl Checkpoint & Resume Specification (#2555)

## Purpose
Prevent long-running paginated list crawls (such as Kenbiya) from restarting from page 1 after OOM, server restart, or transient crashes by persisting list pagination progress and unsearched detail URLs to a local checkpoint file.

## Design
- **Module**: `src/crawler/package/utils/list_checkpoint.py` (`ListCrawlCheckpoint`)
- **Integration**: `ParseMiddlePageAsyncBase._crawl_start_urls` and `_crawl_pages` in `src/crawler/package/api/api.py`
- **File Path**: `logs/checkpoints/list_checkpoint_<ClassName>.json` (configurable via `CRAWL_LIST_CHECKPOINT_DIR`)
- **TTL**: Default 20 hours (`CRAWL_LIST_CHECKPOINT_TTL_SEC`, covers overnight runs while expiring cleanly before the next daily run)
- **Feature Toggle**: `CRAWL_LIST_CHECKPOINT_ENABLED` (default `true`)

## Persisted Fields
- `completed_start_urls`: List of fully crawled prefecture/area start URLs (skipped on resume)
- `current_start_url` / `next_page_url` / `pages_done`: Exact list page to resume from if interrupted mid-area
- `collected_detail_urls` / `completed_detail_urls` / `pending_detail_urls`: Tracks all collected detail URLs vs. completed ones so only unsearched (`pending_detail_urls`) are re-dispatched on resume
- `updated_ts`: Unix timestamp for TTL validation

## Lifecycle
1. Atomic write (`tmp` + `os.replace`) after each list page, each completed area, and every 10 completed detail URLs.
2. Automatically cleared (`checkpoint.clear()`) when all `start_urls` complete cleanly.
