import asyncio
import json
import time
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from package.api.api import ParseMiddlePageAsyncBase
from package.utils.list_checkpoint import ListCrawlCheckpoint


def test_list_checkpoint_save_load_clear(tmp_path: Path) -> None:
    cp = ListCrawlCheckpoint("KenbiyaMansionMiddlePageApi", checkpoint_dir=tmp_path, ttl_sec=3600)
    assert cp.load() is None

    cp.save(
        completed_start_urls=["https://example.com/tokyo/"],
        current_start_url="https://example.com/kanagawa/",
        next_page_url="https://example.com/kanagawa/n-12/",
        pages_done=11,
        collected_detail_urls=["https://example.com/detail/1", "https://example.com/detail/2"],
        completed_detail_urls=["https://example.com/detail/1"],
    )
    loaded = cp.load()
    assert loaded is not None
    assert loaded["completed_start_urls"] == ["https://example.com/tokyo/"]
    assert loaded["current_start_url"] == "https://example.com/kanagawa/"
    assert loaded["next_page_url"] == "https://example.com/kanagawa/n-12/"
    assert loaded["pages_done"] == 11
    assert loaded["collected_detail_urls"] == ["https://example.com/detail/1", "https://example.com/detail/2"]
    assert loaded["completed_detail_urls"] == ["https://example.com/detail/1"]
    assert loaded["pending_detail_urls"] == ["https://example.com/detail/2"]

    cp.clear()
    assert cp.load() is None


def test_list_checkpoint_ignores_stale_file(tmp_path: Path) -> None:
    cp = ListCrawlCheckpoint("KenbiyaKodateMiddlePageApi", checkpoint_dir=tmp_path, ttl_sec=60)
    cp.path.parent.mkdir(parents=True, exist_ok=True)
    cp.path.write_text(
        json.dumps(
            {
                "class_name": "KenbiyaKodateMiddlePageApi",
                "completed_start_urls": ["https://example.com/tokyo/"],
                "current_start_url": None,
                "next_page_url": None,
                "pages_done": 0,
                "updated_ts": time.time() - 120,
            }
        ),
        encoding="utf-8",
    )
    assert cp.load() is None


class _DummyMiddlePageApi(ParseMiddlePageAsyncBase):
    def __init__(
        self,
        pages: dict[str, str | None],
        fail_on: str | None = None,
        complete_details: set[str] | None = None,
    ) -> None:
        self.pages = pages
        self.fail_on = fail_on
        self.complete_details = complete_details or set()
        self.visited: list[str] = []
        self.dispatched: list[str] = []
        self._extra_start_urls = ()

    def _generateParser(self):
        return None

    def _getApiKey(self):
        return "dummy"

    def _getCloudPararellLimit(self):
        return 1

    def _getLocalPararellLimit(self):
        return 1

    def _getParserFunc(self):
        return None

    def _getTimeOutSecond(self):
        return 10

    def _defer_detail_dispatch_until_list_complete(self) -> bool:
        return False

    def _touch_watchdog_progress(self) -> None:
        pass

    async def _callApi(self, chunk_buffer):
        self.dispatched.extend(chunk_buffer)
        for u in chunk_buffer:
            if u in self.complete_details:
                self._mark_checkpoint_detail_completed(u)
        return []

    async def _fetch_page_or_stop(self, session, current_url, start_url, all_results):
        if current_url == self.fail_on:
            raise RuntimeError("simulated crash")
        self.visited.append(current_url)
        return f"<html>{current_url}</html>"

    async def _process_middle_page_stream(self, response, current_url, all_results):
        all_results.append(current_url)
        await self._flush_middle_page_chunk([f"{current_url}detail-1"], all_results)
        return self.pages.get(current_url)


def test_base_middle_page_api_resumes_list_and_only_unsearched_details(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CRAWL_LIST_CHECKPOINT_ENABLED", "true")
    monkeypatch.setenv("CRAWL_LIST_CHECKPOINT_DIR", str(tmp_path))

    pages = {
        "https://example.com/tokyo/": "https://example.com/tokyo/n-2/",
        "https://example.com/tokyo/n-2/": None,
        "https://example.com/kanagawa/": "https://example.com/kanagawa/n-2/",
        "https://example.com/kanagawa/n-2/": "https://example.com/kanagawa/n-3/",
        "https://example.com/kanagawa/n-3/": None,
    }
    start_urls = ["https://example.com/tokyo/", "https://example.com/kanagawa/"]

    # First run completes tokyo details, leaves kanagawa/detail-1 unsearched, and crashes on kanagawa/n-2/
    api1 = _DummyMiddlePageApi(
        pages,
        fail_on="https://example.com/kanagawa/n-2/",
        complete_details={
            "https://example.com/tokyo/detail-1",
            "https://example.com/tokyo/n-2/detail-1",
        },
    )
    with pytest.raises(RuntimeError, match="simulated crash"):
        asyncio.run(api1._crawl_start_urls(AsyncMock(), start_urls, []))

    assert api1.visited == [
        "https://example.com/tokyo/",
        "https://example.com/tokyo/n-2/",
        "https://example.com/kanagawa/",
    ]

    # Second run resumes directly from kanagawa/n-2/, skips completed tokyo details,
    # and re-dispatches ONLY the unsearched kanagawa/detail-1 plus newly discovered pages
    api2 = _DummyMiddlePageApi(pages)
    results: list[str] = []
    asyncio.run(api2._crawl_start_urls(AsyncMock(), start_urls, results))

    assert api2.visited == [
        "https://example.com/kanagawa/n-2/",
        "https://example.com/kanagawa/n-3/",
    ]
    assert api2.dispatched == [
        "https://example.com/kanagawa/detail-1",
        "https://example.com/kanagawa/n-2/detail-1",
        "https://example.com/kanagawa/n-3/detail-1",
    ]
    # Checkpoint is cleared after successful completion
    cp = ListCrawlCheckpoint("_DummyMiddlePageApi", checkpoint_dir=tmp_path)
    assert cp.load() is None
