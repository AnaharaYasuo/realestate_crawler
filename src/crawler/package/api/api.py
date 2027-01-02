import asyncio
import concurrent.futures
import datetime
import gc
import hashlib
import json
import logging
import os
import re
import ssl
import threading
import time
import uuid
from abc import ABCMeta, abstractmethod
from builtins import Exception
from decimal import Decimal
from pathlib import Path
from typing import Any, ClassVar
from urllib.parse import urlparse

import aiohttp
import requests
from asgiref.sync import sync_to_async
from django.core.exceptions import ValidationError
from django.db import DatabaseError, OperationalError, close_old_connections

from package.api.adaptive_concurrency import AdaptiveConcurrencyController
from package.api.differential import ListItem, filter_differential_items
from package.api.middleware import CrawlerMiddleware, LoggingMiddleware
from package.api.registry import ApiRegistry
from package.models.evaluation import PropertyEvaluation, PropertyPriceHistory
from package.parser.baseParser import (
    IncompatiblePropertyTypeException,
    ListingEndedException,
    LoadPropertyPageException,
    ParserBase,
    ParserFailureException,
    ReadPropertyNameException,
    ServerBusyException,
    SkipPropertyException,
    check_site_maintenance,
)
from package.utils.converter import parse_chidai
from package.utils.crawler_diagnostics import (
    clear_thread_activity,
    record_thread_activity,
    save_hang_diagnostic_snapshot,
)
from package.utils.crawler_watchdog import touch_crawler_progress
from package.utils.data_validator import tag_property_integrity
from package.utils.failure_reporter import FailureReporter
from package.utils.property_type_detector import PropertyTypeDetector
from package.utils.report import CrawlerReporter
from package.utils.storage import get_storage_manager
from package.utils.url_matcher import UrlMatcher

logger = logging.getLogger(__name__)

header = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'}
GLOBAL_SAVE_COUNT = 0

ERROR_PAGES_DIR = Path("src/crawler/tests/error_pages")
CAMEL_TO_SNAKE_PATTERN = re.compile(r'(?<!^)(?=[A-Z])')
DETAIL_ID_PATTERN = re.compile(r'detail_([^/]+)')
BKDETAIL_ID_PATTERN = re.compile(r'bkdetail/([^/]+)')
_MODEL_NAME_PREFIXES = ("Parse",)
_MODEL_NAME_SUFFIXES = ("StartAsync", "ListAsync", "DetailAsync", "Start", "Async", "API")
_KNOWN_PROPERTY_TYPES = frozenset({"mansion", "kodate", "tochi", "invest", "investment"})
MIDDLE_PAGE_PARSE_FAILURE_PREFIX = "Middle Page Parse Failure:"
STOP_FLAG_FILE = "stop.flag"

_crawl_run_state = threading.local()
_dispatched_detail_lock = threading.Lock()
_RETRYABLE_DISPATCH_STATUSES = frozenset({408, 429})


def _positive_stage2_price_or_none(val: Any) -> Any:
    if val is None or isinstance(val, bool):
        return None
    try:
        return val if float(val) > 0.0 else None
    except (TypeError, ValueError):
        return None


def _has_valid_stage2_prediction(ev: Any) -> bool:
    if ev is None:
        return False
    return _positive_stage2_price_or_none(getattr(ev, "second_stage_predicted_price", None)) is not None


def _predict_inline_stage1_with_p10(item: Any, predict_first_stage: Any) -> tuple[float, float | None]:
    from package.ml.predict import bulk_predict_first_stage_with_p10
    from package.ml.predict import predict_first_stage as default_predict_first_stage

    if predict_first_stage is default_predict_first_stage:
        pts, p10s = bulk_predict_first_stage_with_p10([item])
        return (pts[0] if pts else 0), (p10s[0] if p10s else None)
    return predict_first_stage(item), None


def _get_default_dispatch_queue_size() -> int:
    try:
        val = int(os.getenv("CRAWLER_DISPATCH_QUEUE_SIZE", "5000"))
        return val if val > 0 else 5000
    except (ValueError, TypeError):
        return 5000


DEFAULT_DISPATCH_QUEUE_SIZE = _get_default_dispatch_queue_size()
_active_fire_and_forget_threads: set[threading.Thread] = set()
_active_fire_and_forget_futures: set[concurrent.futures.Future] = set()
_failed_fire_and_forget_dispatches: list[tuple[str, str, BaseException]] = []
_active_threads_lock = threading.Lock()
_local_worker_semaphore: threading.Semaphore | None = None
_local_worker_semaphore_lock = threading.Lock()
_local_worker_executor: concurrent.futures.ThreadPoolExecutor | None = None
_local_worker_executor_lock = threading.Lock()


def _get_local_worker_concurrency() -> int:
    from package.utils.crawl_jobs import is_cloud_environment

    if is_cloud_environment():
        env_val = os.getenv("CLOUD_CRAWLER_LOCAL_WORKER_CONCURRENCY") or os.getenv("CRAWLER_LOCAL_WORKER_CONCURRENCY", "8")
    else:
        env_val = os.getenv("LOCAL_CRAWLER_LOCAL_WORKER_CONCURRENCY") or os.getenv("CRAWLER_LOCAL_WORKER_CONCURRENCY", "8")

    try:
        val = int(env_val or "8")
        return val if val > 0 else 8
    except (ValueError, TypeError):
        return 8


def _get_local_worker_semaphore() -> threading.Semaphore:
    global _local_worker_semaphore
    with _local_worker_semaphore_lock:
        if _local_worker_semaphore is None:
            limit = _get_local_worker_concurrency()
            _local_worker_semaphore = threading.Semaphore(limit)
        return _local_worker_semaphore


def _get_local_worker_executor() -> concurrent.futures.ThreadPoolExecutor:
    """Issue #1046: スレッド無制限生成を防ぎ、固定ワーカー数で使い回すThreadPoolExecutorを取得"""
    global _local_worker_executor
    with _local_worker_executor_lock:
        if _local_worker_executor is None:
            limit = _get_local_worker_concurrency()
            _local_worker_executor = concurrent.futures.ThreadPoolExecutor(
                max_workers=limit,
                thread_name_prefix="crawler-worker"
            )
        return _local_worker_executor


def _track_fire_and_forget_thread(t: threading.Thread) -> None:
    with _active_threads_lock:
        _active_fire_and_forget_threads.add(t)


def _untrack_fire_and_forget_thread(t: threading.Thread) -> None:
    with _active_threads_lock:
        _active_fire_and_forget_threads.discard(t)


def _track_fire_and_forget_future(fut: concurrent.futures.Future) -> None:
    with _active_threads_lock:
        _active_fire_and_forget_futures.add(fut)
    fut.add_done_callback(_untrack_fire_and_forget_future)


def _untrack_fire_and_forget_future(fut: concurrent.futures.Future) -> None:
    with _active_threads_lock:
        _active_fire_and_forget_futures.discard(fut)


def _record_fire_and_forget_failure(path: str, url: str, exc: BaseException) -> None:
    with _active_threads_lock:
        _failed_fire_and_forget_dispatches.append((path, url, exc))


def _get_fire_and_forget_wait_timeout() -> float:
    from package.utils.kenbiya_config import DEFAULT_FIRE_AND_FORGET_WAIT_TIMEOUT_SEC, env_float  # noqa: PLC0415

    val = env_float("CRAWLER_FIRE_AND_FORGET_WAIT_TIMEOUT", DEFAULT_FIRE_AND_FORGET_WAIT_TIMEOUT_SEC)
    return val if val >= 0 else DEFAULT_FIRE_AND_FORGET_WAIT_TIMEOUT_SEC


_last_fire_and_forget_progress_ts: float = 0.0


def _mark_fire_and_forget_progress() -> None:
    global _last_fire_and_forget_progress_ts
    _last_fire_and_forget_progress_ts = time.monotonic()


def _get_fire_and_forget_drain_timeout() -> float:
    from package.utils.kenbiya_config import DEFAULT_FIRE_AND_FORGET_DRAIN_TIMEOUT_SEC, env_float  # noqa: PLC0415

    val = env_float("CRAWLER_FIRE_AND_FORGET_DRAIN_TIMEOUT", DEFAULT_FIRE_AND_FORGET_DRAIN_TIMEOUT_SEC)
    return val if val >= 0 else DEFAULT_FIRE_AND_FORGET_DRAIN_TIMEOUT_SEC


def _poll_active_threads(curr: threading.Thread) -> list[Any]:
    with _active_threads_lock:
        alive_threads = [t for t in _active_fire_and_forget_threads if t.is_alive() and t is not curr]
        _active_fire_and_forget_threads.intersection_update(set(alive_threads) | ({curr} if curr in _active_fire_and_forget_threads else set()))
        alive_futures = [f for f in _active_fire_and_forget_futures if not f.done()]
        _active_fire_and_forget_futures.intersection_update(set(alive_futures))
        return alive_threads + alive_futures


def _check_wait_results(timeout: float, curr: threading.Thread) -> None:
    with _active_threads_lock:
        remaining_threads = [t for t in _active_fire_and_forget_threads if t.is_alive() and t is not curr]
        remaining_futures = [f for f in _active_fire_and_forget_futures if not f.done()]
        remaining = remaining_threads + remaining_futures
        failures = list(_failed_fire_and_forget_dispatches)
        _failed_fire_and_forget_dispatches.clear()

    if remaining and not os.path.exists(STOP_FLAG_FILE) and not _server_busy_abort_event.is_set():
        env_comp = os.getenv("CRAWLER_JOB_COMPANY", "unknown")
        env_type = os.getenv("CRAWLER_JOB_TYPE", "unknown")
        try:
            save_hang_diagnostic_snapshot(env_comp, env_type, in_process=True, reason="FireAndForgetWaitTimeout")
        except Exception:
            pass
        logger.error(
            "Timeout (%.1fs) waiting for %d fire-and-forget background threads to finish: %s",
            timeout,
            len(remaining),
            remaining,
        )
        raise TimeoutError(f"Timed out waiting for {len(remaining)} fire-and-forget threads to finish")

    if failures:
        logger.warning(
            "Fire-and-forget execution completed with %d child failures (e.g. %s -> %s: %r)",
            len(failures),
            failures[0][0],
            failures[0][1],
            failures[0][2],
        )
    else:
        logger.info("All fire-and-forget background threads finished successfully")


def _shutdown_local_worker_executor_nonblocking() -> None:
    global _local_worker_executor
    if _local_worker_executor is None:
        return
    try:
        _local_worker_executor.shutdown(wait=False, cancel_futures=True)
        import concurrent.futures.thread as _cft
        tq: Any = getattr(_cft, "_threads_queues", None)
        for t in getattr(_local_worker_executor, "_threads", ()):
            if hasattr(tq, "pop"):
                tq.pop(t, None)
    except Exception:
        pass
    _local_worker_executor = None


_server_busy_abort_event = threading.Event()


def _cancel_unstarted_futures_on_stop(timeout_expired: bool = True) -> None:
    if not (os.path.exists(STOP_FLAG_FILE) or timeout_expired):
        return
    if timeout_expired and not os.path.exists(STOP_FLAG_FILE):
        try:
            logger.warning("Fire-and-forget wait timeout expired; shutting down local worker executor")
        except Exception:
            pass
    with _active_threads_lock:
        pending_futures = [fut for fut in _active_fire_and_forget_futures if not fut.done()]
    cancelled_count = sum(1 for fut in pending_futures if fut.cancel())
    if cancelled_count > 0:
        logger.info("Cancelled %d unstarted fire-and-forget background tasks on stop/timeout", cancelled_count)
    _shutdown_local_worker_executor_nonblocking()


def _touch_active_progress_files() -> None:
    """Update progress touch files to signal watchdog that worker threads are active."""
    try:
        env_comp = os.getenv("CRAWLER_JOB_COMPANY")
        env_type = os.getenv("CRAWLER_JOB_TYPE")
        if env_comp and env_type:
            touch_crawler_progress(env_comp.lower(), env_type.lower())
            return
        prog_dir = Path("logs/progress")
        if prog_dir.exists():
            for touch_file in prog_dir.glob("progress_*.touch"):
                touch_file.touch(exist_ok=True)
    except Exception:
        pass


def _is_kenbiya_pppoe_rotation_active() -> bool:
    """Return True if a Kenbiya list or detail PPPoE rotation is currently in progress."""
    try:
        from package.parser.kenbiyaParser import KenbiyaParserBase  # noqa: PLC0415

        return (
            KenbiyaParserBase.get_active_rotation_remaining_seconds("") > 0.0
            or KenbiyaParserBase.get_active_rotation_remaining_seconds("/re_") > 0.0
        )
    except Exception:
        return False


def _is_wait_timeout_exceeded(elapsed: float, idle_elapsed: float, timeout: float, drain_timeout: float) -> bool:
    if timeout > 0 and elapsed >= timeout:
        return True
    if drain_timeout > 0 and idle_elapsed >= drain_timeout:
        if _is_kenbiya_pppoe_rotation_active():
            return False
        logger.warning(
            "Fire-and-forget drain timeout (%.1fs without progress) reached; proceeding to cancel and clean up remaining background tasks.",
            drain_timeout,
        )
        return True
    return False


def _check_and_log_wait_progress(
    now: float,
    start: float,
    last_log_time: float,
    curr: threading.Thread,
    consecutive_idle: int,
    prev_alive_ids: tuple[int, ...] | None = None,
) -> tuple[bool, float, int, tuple[int, ...], bool]:
    elapsed = now - start
    alive = _poll_active_threads(curr)
    alive_ids = tuple(sorted(id(t) for t in alive))
    has_progress = prev_alive_ids is None or alive_ids != prev_alive_ids
    new_idle = (consecutive_idle + 1) if not alive else 0
    if new_idle >= 3:
        return True, last_log_time, new_idle, alive_ids, has_progress

    new_log_time = last_log_time
    if now - last_log_time >= 15.0 and alive:
        logger.info("Waiting for %d fire-and-forget background threads to finish (elapsed: %.1fs)...", len(alive), elapsed)
        new_log_time = now
    return False, new_log_time, new_idle, alive_ids, has_progress


def _is_pppoe_rotation_active() -> bool:
    """健美家等の共有PPPoEローテーション待機中かどうかを返す（一覧・詳細の両方を対象）"""
    return _is_kenbiya_pppoe_rotation_active()


def _unregister_kenbiya_list_active_safely() -> None:
    try:
        from package.utils.kenbiya_config import unregister_list_crawl_active  # noqa: PLC0415

        unregister_list_crawl_active()
    except Exception:
        pass


def _wait_for_active_fire_and_forget_threads(timeout: float | None = None) -> None:
    """ルート main() 終了時に未完了の fire-and-forget スレッドの正常終了を待機"""
    _unregister_kenbiya_list_active_safely()
    if timeout is None:
        timeout = _get_fire_and_forget_wait_timeout()

    drain_timeout = _get_fire_and_forget_drain_timeout()
    start = time.monotonic()
    last_progress_time = start
    prev_tick = start
    curr = threading.current_thread()
    last_log_time = start
    consecutive_idle = 0
    prev_alive_ids: tuple[int, ...] | None = None
    prev_progress_ts = _last_fire_and_forget_progress_ts

    while not os.path.exists(STOP_FLAG_FILE) and not _server_busy_abort_event.is_set():
        now = time.monotonic()
        if _is_pppoe_rotation_active():
            start += now - prev_tick
            last_progress_time = now
        prev_tick = now
        if _is_wait_timeout_exceeded(now - start, now - last_progress_time, timeout, drain_timeout):
            break

        is_done, last_log_time, consecutive_idle, prev_alive_ids, has_progress = _check_and_log_wait_progress(
            now, start, last_log_time, curr, consecutive_idle, prev_alive_ids
        )
        curr_progress_ts = _last_fire_and_forget_progress_ts
        if has_progress or curr_progress_ts != prev_progress_ts:
            last_progress_time = now
            prev_progress_ts = curr_progress_ts
        if is_done:
            break

        time.sleep(0.5)

    elapsed_final = time.monotonic() - start
    idle_final = time.monotonic() - last_progress_time
    timeout_expired = (
        _server_busy_abort_event.is_set()
        or (timeout > 0 and elapsed_final >= timeout)
        or (drain_timeout > 0 and idle_final >= drain_timeout)
    )
    _cancel_unstarted_futures_on_stop(timeout_expired)
    _check_wait_results(timeout, curr)


def _current_dispatch_keys() -> set[tuple[str, str]] | None:
    return getattr(_crawl_run_state, "keys", None)


def _enter_crawl_run() -> bool:
    """独立した main() には新しいディスパッチ済みキー集合を割り当て、ネスト実行は親の集合を共有する"""
    if _current_dispatch_keys() is not None:
        return False
    _crawl_run_state.keys = set()
    return True


def _exit_crawl_run(owns_run: bool) -> None:
    if owns_run:
        _crawl_run_state.keys = None


def _claim_detail_dispatch(keys: set[tuple[str, str]], api_url: str, detail_url: str) -> bool:
    """(詳細 API, 詳細 URL) が未ディスパッチなら登録して True を返す"""
    key = (api_url, detail_url)
    with _dispatched_detail_lock:
        if key in keys:
            return False
        keys.add(key)
        return True


def _release_detail_dispatch(keys: set[tuple[str, str]], api_url: str, detail_url: str) -> None:
    with _dispatched_detail_lock:
        keys.discard((api_url, detail_url))


def _is_retryable_dispatch_result(result: Any) -> bool:
    if not isinstance(result, tuple) or len(result) < 2:
        return False
    status = result[1]
    return isinstance(status, int) and (status >= 500 or status in _RETRYABLE_DISPATCH_STATUSES)


# aiohttp の TraceConfig シグナルはコールバックを await するためコルーチン関数である必要がある
async def _mark_request_sent(_session, trace_config_ctx, _params) -> None:  # NOSONAR
    trace_config_ctx.trace_request_ctx["sent"] = True


def _request_sent_trace_config() -> aiohttp.TraceConfig:
    """リクエスト本文の送信完了を trace_request_ctx["sent"] に記録する (Fire-and-Forget 判定用)"""
    trace_config = aiohttp.TraceConfig()
    trace_config.on_request_chunk_sent.append(_mark_request_sent)
    return trace_config


def _extract_company_and_ptype(model_name: str) -> tuple[str, str]:
    """Derive company / property_type from entity or Parse* class names."""
    name = model_name or ""
    for prefix in _MODEL_NAME_PREFIXES:
        if name.startswith(prefix):
            name = name[len(prefix):]
            break
    for suffix in _MODEL_NAME_SUFFIXES:
        if name.endswith(suffix):
            name = name[: -len(suffix)]
            break
    snake = CAMEL_TO_SNAKE_PATTERN.sub("_", name).lower().strip("_")
    parts = [p for p in snake.split("_") if p]
    if not parts:
        return "unknown", "unknown"
    if len(parts) >= 2 and parts[-1] in _KNOWN_PROPERTY_TYPES:
        return parts[0], parts[-1]
    if len(parts) >= 2:
        return parts[0], "_".join(parts[1:])
    return parts[0], "unknown"


def _sync_save_error_html_by_url(
    url: str,
    model_name: str,
    reason: str = "Unknown Error",
    raw_html: bytes | str | None = None
) -> None:
    """Save HTML of failed property/page synchronously in worker thread."""
    ERROR_PAGES_DIR.mkdir(parents=True, exist_ok=True)
    company_type = CAMEL_TO_SNAKE_PATTERN.sub('_', model_name).lower()
    company_dir = ERROR_PAGES_DIR / company_type
    company_dir.mkdir(parents=True, exist_ok=True)

    match = DETAIL_ID_PATTERN.search(url) or BKDETAIL_ID_PATTERN.search(url)
    p_id = match.group(1) if match else hashlib.sha256(url.encode('utf-8')).hexdigest()[:16]

    html_file = company_dir / f"{p_id}.html"

    html_bytes: bytes | None = None
    http_status: int | None = None
    if raw_html is not None:
        html_bytes = raw_html.encode("utf-8") if isinstance(raw_html, str) else raw_html
    else:
        try:
            response = requests.get(url, headers=header, timeout=30)
            http_status = response.status_code
            if response.status_code == 200:
                html_bytes = response.content
            else:
                logger.warning("Fallback GET for error HTML returned status %s for URL: %s", response.status_code, url)
        except Exception as req_err:  # noqa: BLE001
            logger.warning("Failed to fetch fallback error HTML for %s: %s", url, req_err)

    if html_bytes is not None:
        with open(html_file, 'wb') as f:
            f.write(html_bytes)
        meta_file = company_dir / f"{p_id}_meta.txt"
        with open(meta_file, 'w', encoding='utf-8') as f:
            f.write(f"URL: {url}\nModel/Class: {model_name}\nTimestamp: {datetime.datetime.now()}\nReason: {reason}\n")
        logger.info("Saved error HTML to %s", html_file)

    # GCS障害テレメトリへも即時保存
    try:
        comp, ptype = _extract_company_and_ptype(model_name)
        FailureReporter.record_job_failure(
            company=comp,
            property_type=ptype,
            error_type="FetchOrParseError",
            error_message=reason,
            target_url=url,
            exit_code=1,
            raw_html=html_bytes,
            http_status=http_status,
        )
    except Exception as fe:  # noqa: BLE001
        logger.warning("Failed to record failure in _sync_save_error_html_by_url: %s", fe)


TCP_CONNECTOR_LIMIT = 100


class DetailFetchCircuitBreaker:
    """Thread-safe circuit breaker to abort remaining detail fetches on consecutive SkipPropertyException (e.g. HTTP 503)."""

    def __init__(self, threshold: int = 10) -> None:
        self._threshold = threshold
        self._lock = threading.Lock()
        self._consecutive_skips: dict[str, int] = {}
        self._opened_hosts: set[str] = set()

    def is_open(self, host: str) -> bool:
        with self._lock:
            return host in self._opened_hosts

    def record_success(self, host: str) -> None:
        with self._lock:
            self._consecutive_skips[host] = 0

    def record_skip(self, host: str) -> bool:
        """Record a skip (e.g. 503). Returns True if the circuit just opened."""
        with self._lock:
            if host in self._opened_hosts:
                return False
            count = self._consecutive_skips.get(host, 0) + 1
            self._consecutive_skips[host] = count
            if count >= self._threshold:
                self._opened_hosts.add(host)
                logging.error(
                    f"[CIRCUIT_BREAKER_OPEN] {host}: {count} consecutive SkipPropertyException(s) detected; "
                    "aborting remaining detail fetches."
                )
                return True
            return False


_detail_circuit_breaker = DetailFetchCircuitBreaker(
    threshold=int(os.getenv("DETAIL_CIRCUIT_BREAKER_THRESHOLD", "10"))
)


class CrawlCooldownController:
    """Thread-safe controller that pauses detail fetches for rest_seconds after work_seconds or 429/503."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._window_start: dict[str, float] = {}
        self._cooldown_until: dict[str, float] = {}
        self._pause_executed: set[str] = set()
        self._resume_executed: set[str] = set()
        self._cookies: dict[str, str] = {}

    def get_cookie_header(self, host: str) -> str:
        with self._lock:
            return self._cookies.get(host, "")

    def set_cookie_header(self, host: str, cookie_header: str) -> None:
        with self._lock:
            self._cookies[host] = cookie_header

    def trigger_cooldown(
        self,
        host: str,
        rest_seconds: float,
        reason: str = "429/503",
        now: float | None = None,
    ) -> bool:
        """Trigger immediate cooldown for host. Returns True if newly triggered."""
        if rest_seconds <= 0:
            return False
        current = time.monotonic() if now is None else now
        with self._lock:
            if current < self._cooldown_until.get(host, 0.0):
                return False
            self._cooldown_until[host] = current + rest_seconds
            self._pause_executed.discard(host)
            self._resume_executed.discard(host)
            logging.warning(
                f"[CRAWL_COOLDOWN_TRIGGERED] {host}: {reason} detected; "
                f"pausing for {rest_seconds:.0f}s."
            )
            return True

    def get_wait_seconds(
        self,
        host: str,
        work_seconds: float,
        rest_seconds: float,
        now: float | None = None,
        shared_window_start: float | None = None,
    ) -> float:
        if work_seconds <= 0 or rest_seconds <= 0:
            return 0.0
        current = time.monotonic() if now is None else now
        with self._lock:
            cooldown_end = self._cooldown_until.get(host, 0.0)
            if current < cooldown_end:
                return cooldown_end - current
            if cooldown_end > 0.0 and current >= cooldown_end:
                # Cooldown finished; reset window
                self._cooldown_until.pop(host, None)
                self._pause_executed.discard(host)
                self._window_start[host] = current
                return 0.0
            if shared_window_start and shared_window_start > 0.0:
                elapsed_since_shared = time.time() - shared_window_start
                if 0.0 <= elapsed_since_shared < work_seconds:
                    synced_start = current - elapsed_since_shared
                    if synced_start > self._window_start.get(host, 0.0):
                        self._window_start[host] = synced_start
            start = self._window_start.get(host)
            if start is None:
                self._window_start[host] = current
                return 0.0
            if current - start >= work_seconds:
                self._cooldown_until[host] = current + rest_seconds
                self._pause_executed.discard(host)
                self._resume_executed.discard(host)
                logging.info(
                    f"[CRAWL_COOLDOWN] {host}: {work_seconds:.0f}s work window reached; "
                    f"pausing for {rest_seconds:.0f}s."
                )
                return rest_seconds
            return 0.0

    def claim_pause_hook(self, host: str) -> bool:
        with self._lock:
            if host in self._pause_executed:
                return False
            self._pause_executed.add(host)
            return True

    def claim_resume_hook(self, host: str) -> bool:
        with self._lock:
            if host in self._resume_executed:
                return False
            self._resume_executed.add(host)
            return True

    async def wait_if_needed(
        self,
        host: str,
        work_seconds: float,
        rest_seconds: float,
        on_pause: Any = None,
        on_resume: Any = None,
    ) -> None:
        was_paused = False
        while True:
            shared_start: float | None = None
            if "kenbiya" in host:
                try:
                    from package.parser.kenbiyaParser import KenbiyaParserBase

                    shared_start = KenbiyaParserBase.get_shared_cooldown_window_start()
                except Exception:
                    shared_start = None
            wait_sec = self.get_wait_seconds(
                host, work_seconds, rest_seconds, shared_window_start=shared_start
            )
            if wait_sec <= 0.0:
                if was_paused and on_resume is not None and self.claim_resume_hook(host):
                    await asyncio.to_thread(on_resume, host)
                return
            was_paused = True
            if on_pause is not None and self.claim_pause_hook(host):
                await asyncio.to_thread(on_pause, host)
            await asyncio.sleep(min(wait_sec, 30.0))


_crawl_cooldown_controller = CrawlCooldownController()
SUMIFU_MANSION_START_ENDPOINT = '/sumifu_mansion_start'
API_KEY_MANSION_ALL_START = '/api/all/mansion/start'
API_KEY_TOCHI_ALL_START = '/api/all/tochi/start'

API_KEY_MITSUI_MANSION_START = '/api/mitsui/mansion/start'
API_KEY_MITSUI_MANSION_START_GCP = SUMIFU_MANSION_START_ENDPOINT
API_KEY_MITSUI_MANSION_AREA = '/api/mitsui/mansion/area'
API_KEY_MITSUI_MANSION_AREA_GCP = '/mitsui_mansion_area'
API_KEY_MITSUI_MANSION_LIST = '/api/mitsui/mansion/list'
API_KEY_MITSUI_MANSION_LIST_GCP = '/mitsui_mansion_list'
API_KEY_MITSUI_MANSION_DETAIL = '/api/mitsui/mansion/detail'
API_KEY_MITSUI_MANSION_DETAIL_GCP = '/mitsui_mansion_detail'
API_KEY_MITSUI_MANSION_DETAIL_TEST = '/api/mitsui/mansion/detail/test'

API_KEY_MITSUI_TOCHI_START = '/api/mitsui/tochi/start'
API_KEY_MITSUI_TOCHI_START_GCP = '/sumifu_tochi_start'
API_KEY_MITSUI_TOCHI_AREA = '/api/mitsui/tochi/area'
API_KEY_MITSUI_TOCHI_AREA_GCP = '/mitsui_tochi_area'
API_KEY_MITSUI_TOCHI_LIST = '/api/mitsui/tochi/list'
API_KEY_MITSUI_TOCHI_LIST_GCP = '/mitsui_tochi_list'
API_KEY_MITSUI_TOCHI_DETAIL = '/api/mitsui/tochi/detail'
API_KEY_MITSUI_TOCHI_DETAIL_GCP = '/mitsui_tochi_detail'
API_KEY_MITSUI_TOCHI_DETAIL_TEST = '/api/mitsui/tochi/detail/test'

API_KEY_MITSUI_KODATE_START = '/api/mitsui/kodate/start'
API_KEY_MITSUI_KODATE_START_GCP = '/sumifu_kodate_start'
API_KEY_MITSUI_KODATE_AREA = '/api/mitsui/kodate/area'
API_KEY_MITSUI_KODATE_AREA_GCP = '/mitsui_kodate_area'
API_KEY_MITSUI_KODATE_LIST = '/api/mitsui/kodate/list'
API_KEY_MITSUI_KODATE_LIST_GCP = '/mitsui_kodate_list'
API_KEY_MITSUI_KODATE_DETAIL = '/api/mitsui/kodate/detail'
API_KEY_MITSUI_KODATE_DETAIL_GCP = '/mitsui_kodate_detail'
API_KEY_MITSUI_KODATE_DETAIL_TEST = '/api/mitsui/kodate/detail/test'

API_KEY_SUMIFU_MANSION_START = '/api/sumifu/mansion/start'
API_KEY_SUMIFU_MANSION_START_GCP = SUMIFU_MANSION_START_ENDPOINT
API_KEY_SUMIFU_MANSION_REGION = '/api/sumifu/mansion/region'
API_KEY_SUMIFU_MANSION_REGION_GCP = '/sumifu_mansion_region'
API_KEY_SUMIFU_MANSION_AREA = '/api/sumifu/mansion/area'
API_KEY_SUMIFU_MANSION_AREA_GCP = '/sumifu_mansion_area'
API_KEY_SUMIFU_MANSION_LIST = '/api/sumifu/mansion/list'
API_KEY_SUMIFU_MANSION_LIST_GCP = '/sumifu_mansion_list'
API_KEY_SUMIFU_MANSION_DETAIL = '/api/sumifu/mansion/detail'
API_KEY_SUMIFU_MANSION_DETAIL_GCP = '/sumifu_mansion_detail'
API_KEY_SUMIFU_MANSION_LIST_DETAIL = '/api/sumifu/mansion/listdetail'
API_KEY_SUMIFU_MANSION_LIST_DETAIL_GCP = '/sumifu_mansion_listdetail'
API_KEY_SUMIFU_MANSION_DETAIL_TEST = '/api/sumifu/mansion/detail/test'

API_KEY_SUMIFU_TOCHI_START = '/api/sumifu/tochi/start'
API_KEY_SUMIFU_TOCHI_START_GCP = '/sumifu_tochi_start'
API_KEY_SUMIFU_TOCHI_REGION = '/api/sumifu/tochi/region'
API_KEY_SUMIFU_TOCHI_REGION_GCP = '/sumifu_tochi_region'
API_KEY_SUMIFU_TOCHI_AREA = '/api/sumifu/tochi/area'
API_KEY_SUMIFU_TOCHI_AREA_GCP = '/sumifu_tochi_area'
API_KEY_SUMIFU_TOCHI_LIST = '/api/sumifu/tochi/list'
API_KEY_SUMIFU_TOCHI_LIST_GCP = '/sumifu_tochi_list'
API_KEY_SUMIFU_TOCHI_DETAIL = '/api/sumifu/tochi/detail'
API_KEY_SUMIFU_TOCHI_DETAIL_GCP = '/sumifu_tochi_detail'
API_KEY_SUMIFU_TOCHI_LIST_DETAIL = '/api/sumifu/tochi/listdetail'
API_KEY_SUMIFU_TOCHI_LIST_DETAIL_GCP = '/sumifu_tochi_listdetail'
API_KEY_SUMIFU_TOCHI_DETAIL_TEST = '/api/sumifu/tochi/detail/test'

API_KEY_SUMIFU_KODATE_START = '/api/sumifu/kodate/start'
API_KEY_SUMIFU_KODATE_START_GCP = '/sumifu_kodate_start'
API_KEY_SUMIFU_KODATE_REGION = '/api/sumifu/kodate/region'
API_KEY_SUMIFU_KODATE_REGION_GCP = '/sumifu_kodate_region'
API_KEY_SUMIFU_KODATE_AREA = '/api/sumifu/kodate/area'
API_KEY_SUMIFU_KODATE_AREA_GCP = '/sumifu_kodate_area'
API_KEY_SUMIFU_KODATE_LIST = '/api/sumifu/kodate/list'
API_KEY_SUMIFU_KODATE_LIST_GCP = '/sumifu_kodate_list'
API_KEY_SUMIFU_KODATE_DETAIL = '/api/sumifu/kodate/detail'
API_KEY_SUMIFU_KODATE_DETAIL_GCP = '/sumifu_kodate_detail'
API_KEY_SUMIFU_KODATE_LIST_DETAIL = '/api/sumifu/kodate/listdetail'
API_KEY_SUMIFU_KODATE_LIST_DETAIL_GCP = '/sumifu_kodate_listdetail'
API_KEY_SUMIFU_KODATE_DETAIL_TEST = '/api/sumifu/kodate/detail/test'

API_KEY_SUMIFU_INVEST_START = '/api/sumifu/investment/start'
API_KEY_SUMIFU_INVEST_START_GCP = '/sumifu_investment_start'
API_KEY_SUMIFU_INVEST_REGION = '/api/sumifu/investment/region'
API_KEY_SUMIFU_INVEST_REGION_GCP = '/sumifu_investment_region'
API_KEY_SUMIFU_INVEST_AREA = '/api/sumifu/investment/area'
API_KEY_SUMIFU_INVEST_AREA_GCP = '/sumifu_investment_area'
API_KEY_SUMIFU_INVEST_LIST = '/api/sumifu/investment/list'
API_KEY_SUMIFU_INVEST_LIST_GCP = '/sumifu_investment_list'
API_KEY_SUMIFU_INVEST_DETAIL = '/api/sumifu/investment/detail'
API_KEY_SUMIFU_INVEST_DETAIL_GCP = '/sumifu_investment_detail'

# Sumifu Investment Kodate (戸建て賃貸)
API_KEY_SUMIFU_INVEST_KODATE_START = '/api/sumifu/investment/kodate/start'
API_KEY_SUMIFU_INVEST_KODATE_START_GCP = '/sumifu_investment_kodate_start'
API_KEY_SUMIFU_INVEST_KODATE_LIST = '/api/sumifu/investment/kodate/list'
API_KEY_SUMIFU_INVEST_KODATE_LIST_GCP = '/sumifu_investment_kodate_list'
API_KEY_SUMIFU_INVEST_KODATE_DETAIL = '/api/sumifu/investment/kodate/detail'
API_KEY_SUMIFU_INVEST_KODATE_DETAIL_GCP = '/sumifu_investment_kodate_detail'

# Sumifu Investment Apartment (アパート)
API_KEY_SUMIFU_INVEST_APARTMENT_START = '/api/sumifu/investment/apartment/start'
API_KEY_SUMIFU_INVEST_APARTMENT_START_GCP = '/sumifu_investment_apartment_start'
API_KEY_SUMIFU_INVEST_APARTMENT_LIST = '/api/sumifu/investment/apartment/list'
API_KEY_SUMIFU_INVEST_APARTMENT_LIST_GCP = '/sumifu_investment_apartment_list'
API_KEY_SUMIFU_INVEST_APARTMENT_DETAIL = '/api/sumifu/investment/apartment/detail'
API_KEY_SUMIFU_INVEST_APARTMENT_DETAIL_GCP = '/sumifu_investment_apartment_detail'

# Mitsui Investment Kodate (戸建て賃貸)
API_KEY_MITSUI_INVEST_KODATE_START = '/api/mitsui/investment/kodate/start'
API_KEY_MITSUI_INVEST_KODATE_START_GCP = '/mitsui_investment_kodate_start'
API_KEY_MITSUI_INVEST_KODATE_AREA = '/api/mitsui/investment/kodate/area'
API_KEY_MITSUI_INVEST_KODATE_AREA_GCP = '/mitsui_investment_kodate_area'
API_KEY_MITSUI_INVEST_KODATE_LIST = '/api/mitsui/investment/kodate/list'
API_KEY_MITSUI_INVEST_KODATE_LIST_GCP = '/mitsui_investment_kodate_list'
API_KEY_MITSUI_INVEST_KODATE_DETAIL = '/api/mitsui/investment/kodate/detail'
API_KEY_MITSUI_INVEST_KODATE_DETAIL_GCP = '/mitsui_investment_kodate_detail'

# Mitsui Investment Apartment (アパート)
API_KEY_MITSUI_INVEST_APARTMENT_START = '/api/mitsui/investment/apartment/start'
API_KEY_MITSUI_INVEST_APARTMENT_START_GCP = '/mitsui_investment_apartment_start'
API_KEY_MITSUI_INVEST_APARTMENT_AREA = '/api/mitsui/investment/apartment/area'
API_KEY_MITSUI_INVEST_APARTMENT_AREA_GCP = '/mitsui_investment_apartment_area'
API_KEY_MITSUI_INVEST_APARTMENT_LIST = '/api/mitsui/investment/apartment/list'
API_KEY_MITSUI_INVEST_APARTMENT_LIST_GCP = '/mitsui_investment_apartment_list'
API_KEY_MITSUI_INVEST_APARTMENT_DETAIL = '/api/mitsui/investment/apartment/detail'
API_KEY_MITSUI_INVEST_APARTMENT_DETAIL_GCP = '/mitsui_investment_apartment_detail'

# Tokyu Investment Kodate (戸建て賃貸)
API_KEY_TOKYU_INVEST_KODATE_START = '/api/tokyu/investment/kodate/start'
API_KEY_TOKYU_INVEST_KODATE_START_GCP = '/tokyu_investment_kodate_start'
API_KEY_TOKYU_INVEST_KODATE_LIST = '/api/tokyu/investment/kodate/list'
API_KEY_TOKYU_INVEST_KODATE_LIST_GCP = '/tokyu_investment_kodate_list'
API_KEY_TOKYU_INVEST_KODATE_DETAIL = '/api/tokyu/investment/kodate/detail'
API_KEY_TOKYU_INVEST_KODATE_DETAIL_GCP = '/tokyu_investment_kodate_detail'

# Tokyu Investment Apartment (アパート)
API_KEY_TOKYU_INVEST_APARTMENT_START = '/api/tokyu/investment/apartment/start'
API_KEY_TOKYU_INVEST_APARTMENT_START_GCP = '/tokyu_investment_apartment_start'
API_KEY_TOKYU_INVEST_APARTMENT_LIST = '/api/tokyu/investment/apartment/list'
API_KEY_TOKYU_INVEST_APARTMENT_LIST_GCP = '/tokyu_investment_apartment_list'
API_KEY_TOKYU_INVEST_APARTMENT_DETAIL = '/api/tokyu/investment/apartment/detail'
API_KEY_TOKYU_INVEST_APARTMENT_DETAIL_GCP = '/tokyu_investment_apartment_detail'

# Nomura Investment Kodate (戸建て賃貸)
API_KEY_NOMURA_INVEST_KODATE_START = '/api/nomura/investment/kodate/start'
API_KEY_NOMURA_INVEST_KODATE_START_GCP = '/nomura_investment_kodate_start'
API_KEY_NOMURA_INVEST_KODATE_AREA = '/api/nomura/investment/kodate/area'
API_KEY_NOMURA_INVEST_KODATE_AREA_GCP = '/nomura_investment_kodate_area'
API_KEY_NOMURA_INVEST_KODATE_LIST = '/api/nomura/investment/kodate/list'
API_KEY_NOMURA_INVEST_KODATE_LIST_GCP = '/nomura_investment_kodate_list'
API_KEY_NOMURA_INVEST_KODATE_DETAIL = '/api/nomura/investment/kodate/detail'
API_KEY_NOMURA_INVEST_KODATE_DETAIL_GCP = '/nomura_investment_kodate_detail'

# Nomura Investment Apartment (アパート)
API_KEY_NOMURA_INVEST_APARTMENT_START = '/api/nomura/investment/apartment/start'
API_KEY_NOMURA_INVEST_APARTMENT_START_GCP = '/nomura_investment_apartment_start'
API_KEY_NOMURA_INVEST_APARTMENT_AREA = '/api/nomura/investment/apartment/area'
API_KEY_NOMURA_INVEST_APARTMENT_AREA_GCP = '/nomura_investment_apartment_area'
API_KEY_NOMURA_INVEST_APARTMENT_LIST = '/api/nomura/investment/apartment/list'
API_KEY_NOMURA_INVEST_APARTMENT_LIST_GCP = '/nomura_investment_apartment_list'
API_KEY_NOMURA_INVEST_APARTMENT_DETAIL = '/api/nomura/investment/apartment/detail'
API_KEY_NOMURA_INVEST_APARTMENT_DETAIL_GCP = '/nomura_investment_apartment_detail'

# Misawa Investment Kodate (戸建て賃貸)
API_KEY_MISAWA_INVEST_KODATE_START = '/api/misawa/investment/kodate/start'
API_KEY_MISAWA_INVEST_KODATE_START_GCP = '/misawa_investment_kodate_start'
API_KEY_MISAWA_INVEST_KODATE_LIST = '/api/misawa/investment/kodate/list'
API_KEY_MISAWA_INVEST_KODATE_LIST_GCP = '/misawa_investment_kodate_list'
API_KEY_MISAWA_INVEST_KODATE_DETAIL = '/api/misawa/investment/kodate/detail'
API_KEY_MISAWA_INVEST_KODATE_DETAIL_GCP = '/misawa_investment_kodate_detail'

# Misawa Investment Apartment (アパート)
API_KEY_MISAWA_INVEST_APARTMENT_START = '/api/misawa/investment/apartment/start'
API_KEY_MISAWA_INVEST_APARTMENT_START_GCP = '/misawa_investment_apartment_start'
API_KEY_MISAWA_INVEST_APARTMENT_LIST = '/api/misawa/investment/apartment/list'
API_KEY_MISAWA_INVEST_APARTMENT_LIST_GCP = '/misawa_investment_apartment_list'
API_KEY_MISAWA_INVEST_APARTMENT_DETAIL = '/api/misawa/investment/apartment/detail'
API_KEY_MISAWA_INVEST_APARTMENT_DETAIL_GCP = '/misawa_investment_apartment_detail'

API_KEY_TOKYU_MANSION_START = '/api/tokyu/mansion/start'
API_KEY_TOKYU_MANSION_START_GCP = SUMIFU_MANSION_START_ENDPOINT
API_KEY_TOKYU_MANSION_AREA = '/api/tokyu/mansion/area'
API_KEY_TOKYU_MANSION_AREA_GCP = '/tokyu_mansion_area'
API_KEY_TOKYU_MANSION_LIST = '/api/tokyu/mansion/list'
API_KEY_TOKYU_MANSION_LIST_GCP = '/tokyu_mansion_list'
API_KEY_TOKYU_MANSION_DETAIL = '/api/tokyu/mansion/detail'
API_KEY_TOKYU_MANSION_DETAIL_GCP = '/tokyu_mansion_detail'
API_KEY_TOKYU_MANSION_DETAIL_TEST = '/api/tokyu/mansion/detail/test'


API_KEY_TOKYU_TOCHI_START = '/api/tokyu/tochi/start'
API_KEY_TOKYU_TOCHI_START_GCP = '/tokyu_tochi_start'
API_KEY_TOKYU_TOCHI_AREA = '/api/tokyu/tochi/area'
API_KEY_TOKYU_TOCHI_AREA_GCP = '/tokyu_tochi_area'
API_KEY_TOKYU_TOCHI_LIST = '/api/tokyu/tochi/list'
API_KEY_TOKYU_TOCHI_LIST_GCP = '/tokyu_tochi_list'
API_KEY_TOKYU_TOCHI_DETAIL = '/api/tokyu/tochi/detail'
API_KEY_TOKYU_TOCHI_DETAIL_GCP = '/tokyu_tochi_detail'
API_KEY_TOKYU_TOCHI_DETAIL_TEST = '/api/tokyu/tochi/detail/test'

API_KEY_TOKYU_KODATE_START = '/api/tokyu/kodate/start'
API_KEY_TOKYU_KODATE_START_GCP = '/tokyu_kodate_start'
API_KEY_TOKYU_KODATE_AREA = '/api/tokyu/kodate/area'
API_KEY_TOKYU_KODATE_AREA_GCP = '/tokyu_kodate_area'
API_KEY_TOKYU_KODATE_LIST = '/api/tokyu/kodate/list'
API_KEY_TOKYU_KODATE_LIST_GCP = '/tokyu_kodate_list'
API_KEY_TOKYU_KODATE_DETAIL = '/api/tokyu/kodate/detail'
API_KEY_TOKYU_KODATE_DETAIL_GCP = '/tokyu_kodate_detail'
API_KEY_TOKYU_KODATE_DETAIL_TEST = '/api/tokyu/kodate/detail/test'


# Nomura Mansion
API_KEY_NOMURA_MANSION_START = '/api/nomura/mansion/start'
API_KEY_NOMURA_MANSION_START_GCP = '/nomura_mansion_start'
API_KEY_NOMURA_MANSION_REGION = '/api/nomura/mansion/region'
API_KEY_NOMURA_MANSION_REGION_GCP = '/nomura_mansion_region'
API_KEY_NOMURA_MANSION_AREA = '/api/nomura/mansion/area'
API_KEY_NOMURA_MANSION_AREA_GCP = '/nomura_mansion_area'
API_KEY_NOMURA_MANSION_LIST = '/api/nomura/mansion/list'
API_KEY_NOMURA_MANSION_LIST_GCP = '/nomura_mansion_list'
API_KEY_NOMURA_MANSION_DETAIL = '/api/nomura/mansion/detail'
API_KEY_NOMURA_MANSION_DETAIL_GCP = '/nomura_mansion_detail'

# Nomura Kodate
API_KEY_NOMURA_KODATE_START = '/api/nomura/kodate/start'
API_KEY_NOMURA_KODATE_START_GCP = '/nomura_kodate_start'
API_KEY_NOMURA_KODATE_REGION = '/api/nomura/kodate/region'
API_KEY_NOMURA_KODATE_REGION_GCP = '/nomura_kodate_region'
API_KEY_NOMURA_KODATE_AREA = '/api/nomura/kodate/area'
API_KEY_NOMURA_KODATE_AREA_GCP = '/nomura_kodate_area'
API_KEY_NOMURA_KODATE_LIST = '/api/nomura/kodate/list'
API_KEY_NOMURA_KODATE_LIST_GCP = '/nomura_kodate_list'
API_KEY_NOMURA_KODATE_DETAIL = '/api/nomura/kodate/detail'
API_KEY_NOMURA_KODATE_DETAIL_GCP = '/nomura_kodate_detail'

# Nomura Tochi
API_KEY_NOMURA_TOCHI_START = '/api/nomura/tochi/start'
API_KEY_NOMURA_TOCHI_START_GCP = '/nomura_tochi_start'
API_KEY_NOMURA_TOCHI_REGION = '/api/nomura/tochi/region'
API_KEY_NOMURA_TOCHI_REGION_GCP = '/nomura_tochi_region'
API_KEY_NOMURA_TOCHI_AREA = '/api/nomura/tochi/area'
API_KEY_NOMURA_TOCHI_AREA_GCP = '/nomura_tochi_area'
API_KEY_NOMURA_TOCHI_LIST = '/api/nomura/tochi/list'
API_KEY_NOMURA_TOCHI_LIST_GCP = '/nomura_tochi_list'
API_KEY_NOMURA_TOCHI_DETAIL = '/api/nomura/tochi/detail'
API_KEY_NOMURA_TOCHI_DETAIL_GCP = '/nomura_tochi_detail'

API_KEY_TOKYU_INVEST_START = '/api/tokyu/investment/start'
API_KEY_TOKYU_INVEST_START_GCP = '/tokyu_investment_start'
API_KEY_TOKYU_INVEST_LIST = '/api/tokyu/investment/list'
API_KEY_TOKYU_INVEST_LIST_GCP = '/tokyu_investment_list'
API_KEY_TOKYU_INVEST_DETAIL = '/api/tokyu/investment/detail'
API_KEY_TOKYU_INVEST_DETAIL_GCP = '/tokyu_investment_detail'

API_KEY_SUMIFU_INVEST_START = '/api/sumifu/investment/start'
API_KEY_SUMIFU_INVEST_START_GCP = '/sumifu_investment_start'
API_KEY_SUMIFU_INVEST_LIST = '/api/sumifu/investment/list'
API_KEY_SUMIFU_INVEST_LIST_GCP = '/sumifu_investment_list'
API_KEY_SUMIFU_INVEST_DETAIL = '/api/sumifu/investment/detail'
API_KEY_SUMIFU_INVEST_DETAIL_GCP = '/sumifu_investment_detail'

API_KEY_MISAWA_MANSION_START = '/api/misawa/mansion/start'
API_KEY_MISAWA_MANSION_LIST = '/api/misawa/mansion/list'
API_KEY_MISAWA_MANSION_DETAIL = '/api/misawa/mansion/detail'

API_KEY_MISAWA_KODATE_START = '/api/misawa/kodate/start'
API_KEY_MISAWA_KODATE_LIST = '/api/misawa/kodate/list'
API_KEY_MISAWA_KODATE_DETAIL = '/api/misawa/kodate/detail'

API_KEY_MISAWA_TOCHI_START = '/api/misawa/tochi/start'
API_KEY_MISAWA_TOCHI_LIST = '/api/misawa/tochi/list'
API_KEY_MISAWA_TOCHI_DETAIL = '/api/misawa/tochi/detail'
API_KEY_MISAWA_INVEST_START = '/api/misawa/investment/start'

API_KEY_KILL = '/api/kill'

# Athome
API_KEY_ATHOME_INVEST_APARTMENT_START = '/api/athome/investment/apartment/start'
API_KEY_ATHOME_INVEST_APARTMENT_DETAIL = '/api/athome/investment/apartment/detail'
API_KEY_ATHOME_MANSION_START = '/api/athome/mansion/start'
API_KEY_ATHOME_MANSION_DETAIL = '/api/athome/mansion/detail'
API_KEY_ATHOME_KODATE_START = '/api/athome/kodate/start'
API_KEY_ATHOME_KODATE_DETAIL = '/api/athome/kodate/detail'
API_KEY_ATHOME_TOCHI_START = '/api/athome/tochi/start'
API_KEY_ATHOME_TOCHI_DETAIL = '/api/athome/tochi/detail'

# Homes
API_KEY_HOMES_INVEST_APARTMENT_START = '/api/homes/investment/apartment/start'
API_KEY_HOMES_INVEST_APARTMENT_DETAIL = '/api/homes/investment/apartment/detail'
API_KEY_HOMES_MANSION_START = '/api/homes/mansion/start'
API_KEY_HOMES_MANSION_DETAIL = '/api/homes/mansion/detail'
API_KEY_HOMES_KODATE_START = '/api/homes/kodate/start'
API_KEY_HOMES_KODATE_DETAIL = '/api/homes/kodate/detail'
API_KEY_HOMES_TOCHI_START = '/api/homes/tochi/start'
API_KEY_HOMES_TOCHI_DETAIL = '/api/homes/tochi/detail'

# Smtrc
API_KEY_SMTRC_MANSION_START = '/api/smtrc/mansion/start'
API_KEY_SMTRC_MANSION_DETAIL = '/api/smtrc/mansion/detail'
API_KEY_SMTRC_KODATE_START = '/api/smtrc/kodate/start'
API_KEY_SMTRC_KODATE_DETAIL = '/api/smtrc/kodate/detail'
API_KEY_SMTRC_TOCHI_START = '/api/smtrc/tochi/start'
API_KEY_SMTRC_TOCHI_DETAIL = '/api/smtrc/tochi/detail'

# Sumai1
API_KEY_SUMAI1_MANSION_START = '/api/sumai1/mansion/start'
API_KEY_SUMAI1_MANSION_DETAIL = '/api/sumai1/mansion/detail'
API_KEY_SUMAI1_KODATE_START = '/api/sumai1/kodate/start'
API_KEY_SUMAI1_KODATE_DETAIL = '/api/sumai1/kodate/detail'
API_KEY_SUMAI1_TOCHI_START = '/api/sumai1/tochi/start'
API_KEY_SUMAI1_TOCHI_DETAIL = '/api/sumai1/tochi/detail'

# Sekisui
API_KEY_SEKISUI_MANSION_START = '/api/sekisui/mansion/start'
API_KEY_SEKISUI_MANSION_DETAIL = '/api/sekisui/mansion/detail'
API_KEY_SEKISUI_KODATE_START = '/api/sekisui/kodate/start'
API_KEY_SEKISUI_KODATE_DETAIL = '/api/sekisui/kodate/detail'
API_KEY_SEKISUI_TOCHI_START = '/api/sekisui/tochi/start'
API_KEY_SEKISUI_TOCHI_DETAIL = '/api/sekisui/tochi/detail'

# Asahi Kasei (afr)
API_KEY_AFR_MANSION_START = '/api/afr/mansion/start'
API_KEY_AFR_MANSION_DETAIL = '/api/afr/mansion/detail'
API_KEY_AFR_KODATE_START = '/api/afr/kodate/start'
API_KEY_AFR_KODATE_DETAIL = '/api/afr/kodate/detail'
API_KEY_AFR_TOCHI_START = '/api/afr/tochi/start'
API_KEY_AFR_TOCHI_DETAIL = '/api/afr/tochi/detail'

# Mizuho (mizuho)
API_KEY_MIZUHO_MANSION_START = '/api/mizuho/mansion/start'
API_KEY_MIZUHO_MANSION_DETAIL = '/api/mizuho/mansion/detail'
API_KEY_MIZUHO_KODATE_START = '/api/mizuho/kodate/start'
API_KEY_MIZUHO_KODATE_DETAIL = '/api/mizuho/kodate/detail'
API_KEY_MIZUHO_TOCHI_START = '/api/mizuho/tochi/start'
API_KEY_MIZUHO_TOCHI_DETAIL = '/api/mizuho/tochi/detail'

# Odakyu (odakyu)
API_KEY_ODAKYU_MANSION_START = '/api/odakyu/mansion/start'
API_KEY_ODAKYU_MANSION_DETAIL = '/api/odakyu/mansion/detail'
API_KEY_ODAKYU_KODATE_START = '/api/odakyu/kodate/start'
API_KEY_ODAKYU_KODATE_DETAIL = '/api/odakyu/kodate/detail'
API_KEY_ODAKYU_TOCHI_START = '/api/odakyu/tochi/start'
API_KEY_ODAKYU_TOCHI_DETAIL = '/api/odakyu/tochi/detail'

# Tokyo Tatemono (totate)
API_KEY_TOTATE_MANSION_START = '/api/totate/mansion/start'
API_KEY_TOTATE_MANSION_DETAIL = '/api/totate/mansion/detail'
API_KEY_TOTATE_KODATE_START = '/api/totate/kodate/start'
API_KEY_TOTATE_KODATE_DETAIL = '/api/totate/kodate/detail'
API_KEY_TOTATE_TOCHI_START = '/api/totate/tochi/start'
API_KEY_TOTATE_TOCHI_DETAIL = '/api/totate/tochi/detail'

# Daiwa House (daiwa)
API_KEY_DAIWA_MANSION_START = '/api/daiwa/mansion/start'
API_KEY_DAIWA_MANSION_DETAIL = '/api/daiwa/mansion/detail'
API_KEY_DAIWA_KODATE_START = '/api/daiwa/kodate/start'
API_KEY_DAIWA_KODATE_DETAIL = '/api/daiwa/kodate/detail'
API_KEY_DAIWA_TOCHI_START = '/api/daiwa/tochi/start'
API_KEY_DAIWA_TOCHI_DETAIL = '/api/daiwa/tochi/detail'

# Sumitomo Forestry Home Service (sumirin)
API_KEY_SUMIRIN_MANSION_START = '/api/sumirin/mansion/start'
API_KEY_SUMIRIN_MANSION_DETAIL = '/api/sumirin/mansion/detail'
API_KEY_SUMIRIN_KODATE_START = '/api/sumirin/kodate/start'
API_KEY_SUMIRIN_KODATE_DETAIL = '/api/sumirin/kodate/detail'
API_KEY_SUMIRIN_TOCHI_START = '/api/sumirin/tochi/start'
API_KEY_SUMIRIN_TOCHI_DETAIL = '/api/sumirin/tochi/detail'
API_KEY_SUMIRIN_INVESTMENT_START = '/api/sumirin/investment/start'
API_KEY_SUMIRIN_INVESTMENT_DETAIL = '/api/sumirin/investment/detail'

# Sekisui Heim (heim)
API_KEY_HEIM_MANSION_START = '/api/heim/mansion/start'
API_KEY_HEIM_MANSION_DETAIL = '/api/heim/mansion/detail'
API_KEY_HEIM_KODATE_START = '/api/heim/kodate/start'
API_KEY_HEIM_KODATE_DETAIL = '/api/heim/kodate/detail'
API_KEY_HEIM_TOCHI_START = '/api/heim/tochi/start'
API_KEY_HEIM_TOCHI_DETAIL = '/api/heim/tochi/detail'

# Panasonic Homes (rearie)
API_KEY_REARIE_MANSION_START = '/api/rearie/mansion/start'
API_KEY_REARIE_MANSION_DETAIL = '/api/rearie/mansion/detail'
API_KEY_REARIE_KODATE_START = '/api/rearie/kodate/start'
API_KEY_REARIE_KODATE_DETAIL = '/api/rearie/kodate/detail'
API_KEY_REARIE_TOCHI_START = '/api/rearie/tochi/start'
API_KEY_REARIE_TOCHI_DETAIL = '/api/rearie/tochi/detail'

# Keio Real Estate (keio)
API_KEY_KEIO_MANSION_START = '/api/keio/mansion/start'
API_KEY_KEIO_MANSION_DETAIL = '/api/keio/mansion/detail'
API_KEY_KEIO_KODATE_START = '/api/keio/kodate/start'
API_KEY_KEIO_KODATE_DETAIL = '/api/keio/kodate/detail'
API_KEY_KEIO_TOCHI_START = '/api/keio/tochi/start'
API_KEY_KEIO_TOCHI_DETAIL = '/api/keio/tochi/detail'

# Seibu (seibu)
API_KEY_SEIBU_MANSION_START = '/api/seibu/mansion/start'
API_KEY_SEIBU_MANSION_DETAIL = '/api/seibu/mansion/detail'
API_KEY_SEIBU_KODATE_START = '/api/seibu/kodate/start'
API_KEY_SEIBU_KODATE_DETAIL = '/api/seibu/kodate/detail'
API_KEY_SEIBU_TOCHI_START = '/api/seibu/tochi/start'
API_KEY_SEIBU_TOCHI_DETAIL = '/api/seibu/tochi/detail'

# Keikyu (keikyu)
API_KEY_KEIKYU_MANSION_START = '/api/keikyu/mansion/start'
API_KEY_KEIKYU_MANSION_DETAIL = '/api/keikyu/mansion/detail'
API_KEY_KEIKYU_KODATE_START = '/api/keikyu/kodate/start'
API_KEY_KEIKYU_KODATE_DETAIL = '/api/keikyu/kodate/detail'
API_KEY_KEIKYU_TOCHI_START = '/api/keikyu/tochi/start'
API_KEY_KEIKYU_TOCHI_DETAIL = '/api/keikyu/tochi/detail'

# Sotetsu (sotetsu)
API_KEY_SOTETSU_MANSION_START = '/api/sotetsu/mansion/start'
API_KEY_SOTETSU_MANSION_DETAIL = '/api/sotetsu/mansion/detail'
API_KEY_SOTETSU_KODATE_START = '/api/sotetsu/kodate/start'
API_KEY_SOTETSU_KODATE_DETAIL = '/api/sotetsu/kodate/detail'
API_KEY_SOTETSU_TOCHI_START = '/api/sotetsu/tochi/start'
API_KEY_SOTETSU_TOCHI_DETAIL = '/api/sotetsu/tochi/detail'

# Keisei (keisei)
API_KEY_KEISEI_MANSION_START = '/api/keisei/mansion/start'
API_KEY_KEISEI_MANSION_DETAIL = '/api/keisei/mansion/detail'
API_KEY_KEISEI_KODATE_START = '/api/keisei/kodate/start'
API_KEY_KEISEI_KODATE_DETAIL = '/api/keisei/kodate/detail'
API_KEY_KEISEI_TOCHI_START = '/api/keisei/tochi/start'
API_KEY_KEISEI_TOCHI_DETAIL = '/api/keisei/tochi/detail'

# Daikyo (daikyo)
API_KEY_DAIKYO_MANSION_START = '/api/daikyo/mansion/start'
API_KEY_DAIKYO_MANSION_DETAIL = '/api/daikyo/mansion/detail'
API_KEY_DAIKYO_KODATE_START = '/api/daikyo/kodate/start'
API_KEY_DAIKYO_KODATE_DETAIL = '/api/daikyo/kodate/detail'
API_KEY_DAIKYO_TOCHI_START = '/api/daikyo/tochi/start'
API_KEY_DAIKYO_TOCHI_DETAIL = '/api/daikyo/tochi/detail'

# Smtrc, Sumai1, Mizuho, Odakyu Investment
API_KEY_SMTRC_INVESTMENT_START = '/api/smtrc/investment/start'
API_KEY_SMTRC_INVESTMENT_DETAIL = '/api/smtrc/investment/detail'
API_KEY_SUMAI1_INVESTMENT_START = '/api/sumai1/investment/start'
API_KEY_SUMAI1_INVESTMENT_DETAIL = '/api/sumai1/investment/detail'
API_KEY_MIZUHO_INVESTMENT_START = '/api/mizuho/investment/start'
API_KEY_MIZUHO_INVESTMENT_DETAIL = '/api/mizuho/investment/detail'
API_KEY_ODAKYU_INVESTMENT_START = '/api/odakyu/investment/start'
API_KEY_ODAKYU_INVESTMENT_DETAIL = '/api/odakyu/investment/detail'

# Mid-tier Brokers (Issue #653)
API_KEY_IETAN_MANSION_START = '/api/ietan/mansion/start'
API_KEY_IETAN_MANSION_DETAIL = '/api/ietan/mansion/detail'
API_KEY_IETAN_KODATE_START = '/api/ietan/kodate/start'
API_KEY_IETAN_KODATE_DETAIL = '/api/ietan/kodate/detail'
API_KEY_IETAN_TOCHI_START = '/api/ietan/tochi/start'
API_KEY_IETAN_TOCHI_DETAIL = '/api/ietan/tochi/detail'

API_KEY_HASEKO_MANSION_START = '/api/haseko/mansion/start'
API_KEY_HASEKO_MANSION_DETAIL = '/api/haseko/mansion/detail'

API_KEY_ADCAST_KODATE_START = '/api/adcast/kodate/start'
API_KEY_ADCAST_KODATE_DETAIL = '/api/adcast/kodate/detail'
API_KEY_ADCAST_TOCHI_START = '/api/adcast/tochi/start'
API_KEY_ADCAST_TOCHI_DETAIL = '/api/adcast/tochi/detail'

API_KEY_TOHO_MANSION_START = '/api/toho/mansion/start'
API_KEY_TOHO_MANSION_DETAIL = '/api/toho/mansion/detail'
API_KEY_TOHO_KODATE_START = '/api/toho/kodate/start'
API_KEY_TOHO_KODATE_DETAIL = '/api/toho/kodate/detail'
API_KEY_TOHO_TOCHI_START = '/api/toho/tochi/start'
API_KEY_TOHO_TOCHI_DETAIL = '/api/toho/tochi/detail'

# Kenbiya (健美家)
API_KEY_KENBIYA_MANSION_START = '/api/kenbiya/mansion/start'
API_KEY_KENBIYA_MANSION_DETAIL = '/api/kenbiya/mansion/detail'
API_KEY_KENBIYA_KODATE_START = '/api/kenbiya/kodate/start'
API_KEY_KENBIYA_KODATE_DETAIL = '/api/kenbiya/kodate/detail'
API_KEY_KENBIYA_TOCHI_START = '/api/kenbiya/tochi/start'
API_KEY_KENBIYA_TOCHI_DETAIL = '/api/kenbiya/tochi/detail'
API_KEY_KENBIYA_INVEST_APARTMENT_START = '/api/kenbiya/invest_apartment/start'
API_KEY_KENBIYA_INVEST_APARTMENT_DETAIL = '/api/kenbiya/invest_apartment/detail'
API_KEY_KENBIYA_INVEST_BUILDING_START = '/api/kenbiya/invest_building/start'
API_KEY_KENBIYA_INVEST_BUILDING_DETAIL = '/api/kenbiya/invest_building/detail'

# Okuraya Jutaku (オークラヤ住宅 / Issue #2677)
API_KEY_OHKURAYA_MANSION_START = '/api/ohkuraya/mansion/start'
API_KEY_OHKURAYA_MANSION_DETAIL = '/api/ohkuraya/mansion/detail'

# Mitsubishi Estate House Net (三菱地所ハウスネット / Issue #2675)
API_KEY_MEC_MANSION_START = '/api/mec/mansion/start'
API_KEY_MEC_MANSION_DETAIL = '/api/mec/mansion/detail'
API_KEY_MEC_KODATE_START = '/api/mec/kodate/start'
API_KEY_MEC_KODATE_DETAIL = '/api/mec/kodate/detail'
API_KEY_MEC_TOCHI_START = '/api/mec/tochi/start'
API_KEY_MEC_TOCHI_DETAIL = '/api/mec/tochi/detail'
API_KEY_MEC_INVESTMENT_START = '/api/mec/investment/start'
API_KEY_MEC_INVESTMENT_DETAIL = '/api/mec/investment/detail'

# Polus (ポラス・ポラスネット中古 / Issue #2678)
API_KEY_POLUS_MANSION_START = '/api/polus/mansion/start'
API_KEY_POLUS_MANSION_DETAIL = '/api/polus/mansion/detail'
API_KEY_POLUS_KODATE_START = '/api/polus/kodate/start'
API_KEY_POLUS_KODATE_DETAIL = '/api/polus/kodate/detail'
API_KEY_POLUS_TOCHI_START = '/api/polus/tochi/start'
API_KEY_POLUS_TOCHI_DETAIL = '/api/polus/tochi/detail'

# Century 21 (センチュリー21 / Issue #2682)
API_KEY_CENTURY21_MANSION_START = '/api/century21/mansion/start'
API_KEY_CENTURY21_MANSION_LIST = '/api/century21/mansion/list'
API_KEY_CENTURY21_MANSION_DETAIL = '/api/century21/mansion/detail'
API_KEY_CENTURY21_KODATE_START = '/api/century21/kodate/start'
API_KEY_CENTURY21_KODATE_LIST = '/api/century21/kodate/list'
API_KEY_CENTURY21_KODATE_DETAIL = '/api/century21/kodate/detail'
API_KEY_CENTURY21_TOCHI_START = '/api/century21/tochi/start'
API_KEY_CENTURY21_TOCHI_LIST = '/api/century21/tochi/list'
API_KEY_CENTURY21_TOCHI_DETAIL = '/api/century21/tochi/detail'

# Fukuya Real Estate (福屋不動産販売 / Issue #2680)
API_KEY_FUKUYA_MANSION_START = '/api/fukuya/mansion/start'
API_KEY_FUKUYA_MANSION_AREA = '/api/fukuya/mansion/area'
API_KEY_FUKUYA_MANSION_LIST = '/api/fukuya/mansion/list'
API_KEY_FUKUYA_MANSION_DETAIL = '/api/fukuya/mansion/detail'
API_KEY_FUKUYA_KODATE_START = '/api/fukuya/kodate/start'
API_KEY_FUKUYA_KODATE_AREA = '/api/fukuya/kodate/area'
API_KEY_FUKUYA_KODATE_LIST = '/api/fukuya/kodate/list'
API_KEY_FUKUYA_KODATE_DETAIL = '/api/fukuya/kodate/detail'
API_KEY_FUKUYA_TOCHI_START = '/api/fukuya/tochi/start'
API_KEY_FUKUYA_TOCHI_AREA = '/api/fukuya/tochi/area'
API_KEY_FUKUYA_TOCHI_LIST = '/api/fukuya/tochi/list'
API_KEY_FUKUYA_TOCHI_DETAIL = '/api/fukuya/tochi/detail'

# RE-Guide (リガイド)
API_KEY_REGUIDE_INVESTMENT_START = '/api/reguide/investment/start'
API_KEY_REGUIDE_INVESTMENT_DETAIL = '/api/reguide/investment/detail'


# ------------------------------------------------------------------
# 偏差値（T-score）ベースの上位1%お宝物件判定ヘルパー
# ------------------------------------------------------------------
# 上位1%に相当する偏差値閾値（正規分布: μ+2.326σ → T≒73.3）
T_SCORE_THRESHOLD = 73.3


def get_score_statistics(is_investment: bool) -> tuple[float, float, int]:
    """
    PropertyEvaluationから投資用 / 実需用それぞれのスコア分布の
    平均値(mean)と標準偏差(stddev)、および母集団サイズを返す。

    Returns:
        (mean, stddev, count)
    """
    from django.db.models import Avg, Count, StdDev

    from package.models.evaluation import PropertyEvaluation

    if is_investment:
        qs = PropertyEvaluation.objects.filter(
            total_investment_score__isnull=False,
            duplicate_of__isnull=True,   # 名寄せ重複は除外
            analysis_status="completed"
        )
        agg = qs.aggregate(
            mean=Avg("total_investment_score"),
            stddev=StdDev("total_investment_score"),
            cnt=Count("id")
        )
    else:
        qs = PropertyEvaluation.objects.filter(
            investment_score__isnull=False,
            duplicate_of__isnull=True,
            analysis_status="completed"
        )
        agg = qs.aggregate(
            mean=Avg("investment_score"),
            stddev=StdDev("investment_score"),
            cnt=Count("id")
        )

    mean = agg["mean"] if agg["mean"] is not None else 55.0
    stddev = agg["stddev"] if agg["stddev"] is not None and agg["stddev"] > 0 else 12.0
    count = agg["cnt"] or 0

    # データが極端に少ない場合は安全なデフォルト値を使用
    if count < 10:
        mean = 55.0
        stddev = 12.0

    return float(mean), float(stddev), count


def calculate_t_score(raw_score: float, mean: float, stddev: float) -> float:
    """
    偏差値 T = 50 + 10 × (Score - μ) / σ を算出する。
    """
    if stddev <= 0:
        stddev = 12.0
    return 50.0 + 10.0 * (raw_score - mean) / stddev


def require_eval_record(eval_record, page_url: str):
    """ML評価レコード必須チェック。except Exception 内で assert を使わない (S5779)。"""
    if eval_record is None:
        raise RuntimeError(
            f"ML: eval_record is missing after stage-1 handling for {page_url}"
        )
    return eval_record


class DynamicSemaphore:
    """動的リサイズ可能な asyncio.Semaphore ラッパー"""

    def __init__(self, value: int = 1, sem: Any = None):
        if sem is not None:
            self._sem = sem
            self._capacity = getattr(sem, "_value", value)
        else:
            self._capacity = value
            self._sem = asyncio.Semaphore(value=value)
        self._pending_shrink = 0

    @property
    def capacity(self) -> int:
        return self._capacity

    @property
    def value(self) -> int:
        return max(0, self._sem._value - self._pending_shrink)

    def resize(self, new_capacity: int) -> None:
        if new_capacity == self._capacity:
            return
        diff = new_capacity - self._capacity
        self._capacity = new_capacity
        if diff > 0:
            if self._pending_shrink > 0:
                reclaimed = min(diff, self._pending_shrink)
                self._pending_shrink -= reclaimed
                diff -= reclaimed
            for _ in range(diff):
                self._sem.release()
        elif diff < 0:
            shrink_needed = abs(diff)
            # 現在利用可能なトークンから直接回収
            while shrink_needed > 0 and self._sem._value > 0:
                self._sem._value -= 1
                shrink_needed -= 1
            # 貸出中で回収できなかった分は保留にし、release時に消費
            if shrink_needed > 0:
                self._pending_shrink += shrink_needed

    async def acquire(self) -> None:
        await self._sem.acquire()

    def release(self) -> None:
        if self._pending_shrink > 0:
            self._pending_shrink -= 1
            return
        self._sem.release()


class SiteCrawlAbortedException(Exception):
    """Raised when crawling for a target site is aborted due to unrecoverable 429/503."""


class ApiAsyncProcBase(metaclass=ABCMeta):
    _ABORTED_SITES: ClassVar[set[str]] = set()
    _ABORTED_SITES_LOCK: ClassVar[threading.Lock] = threading.Lock()

    @classmethod
    def is_site_aborted(cls, site_key: str) -> bool:
        if not site_key:
            return False
        with cls._ABORTED_SITES_LOCK:
            return site_key in cls._ABORTED_SITES

    @classmethod
    def mark_site_aborted(cls, site_key: str, reason: str = "") -> None:
        if not site_key:
            return
        with cls._ABORTED_SITES_LOCK:
            cls._ABORTED_SITES.add(site_key)
        logger.error("Aborting crawl for site '%s' due to unrecoverable error: %s", site_key, reason)

    @classmethod
    def clear_aborted_sites(cls) -> None:
        with cls._ABORTED_SITES_LOCK:
            cls._ABORTED_SITES.clear()

    def _resolve_site_abort_key(self) -> str:
        comp = self._resolve_target_company()
        if comp:
            return str(comp).lower()
        return self.__class__.__name__.lower()

    def _check_site_aborted(self) -> str:
        site_key = self._resolve_site_abort_key()
        if self.is_site_aborted(site_key):
            raise SiteCrawlAbortedException(f"Crawl already aborted for site: {site_key}")
        return site_key
    def _touch_watchdog_progress(self, item=None):
        _mark_fire_and_forget_progress()
        try:
            env_comp = os.getenv("CRAWLER_JOB_COMPANY")
            env_type = os.getenv("CRAWLER_JOB_TYPE")
            if env_comp and env_type:
                touch_crawler_progress(env_comp.lower(), env_type.lower())
                return
            comp = self._detect_company_name(item) if item else self._resolve_target_company()
            ptype = PropertyTypeDetector.detect_from_object(item) if item else getattr(getattr(self, 'parser', None), 'property_type', None)
            if comp and ptype:
                ptype_norm = str(ptype).lower()
                ptype_map = {
                    "investmentapartment": "invest_apartment",
                    "investment_apartment": "invest_apartment",
                    "investmentkodate": "invest_kodate",
                    "investment_kodate": "invest_kodate",
                    "investmentbuilding": "invest_building",
                    "investment_building": "invest_building",
                }
                touch_crawler_progress(str(comp).lower(), ptype_map.get(ptype_norm, ptype_norm))
        except Exception:
            pass

    USER_AGENT = header['User-Agent']
    headersJson = {
        'Content-Type': 'application/json',
        'User-Agent': USER_AGENT,
    }
    _loop: asyncio.AbstractEventLoop | None = None
    middlewares: list[CrawlerMiddleware] = [LoggingMiddleware()]
    _semaphore: DynamicSemaphore | None = None
    _semaphore_limit: int | None = None
    _last_limit_check_time: float = 0.0

    def __init__(self):
        self.parser:ParserBase = self._generateParser()
        self._semaphore = None
        self._semaphore_limit = None
        self._last_limit_check_time = 0.0

    @property
    def semaphore(self) -> DynamicSemaphore:
        now = time.time()
        last_check = getattr(self, "_last_limit_check_time", 0.0)
        sem = getattr(self, "_semaphore", None)
        # 1秒以内の同一プロセス内アクセスはキャッシュしてファイルIOとロック取得を回避
        if sem is None or (now - last_check) >= 1.0:
            current_limit = self._getPararellLimit()
            self._last_limit_check_time = now
            if sem is None:
                self._semaphore_limit = current_limit
                self._semaphore = DynamicSemaphore(value=current_limit)
            elif getattr(self, "_semaphore_limit", None) != current_limit:
                if self._semaphore is not None and hasattr(self._semaphore, "resize"):
                    self._semaphore.resize(current_limit)
                self._semaphore_limit = current_limit
        assert self._semaphore is not None
        return self._semaphore

    @semaphore.setter
    def semaphore(self, value):
        if value is not None and not isinstance(value, DynamicSemaphore) and hasattr(value, "acquire"):
            # 既存テストコード等で asyncio.Semaphore(n) が直接代入された場合も透過的に受容
            self._semaphore = DynamicSemaphore(sem=value)
        else:
            self._semaphore = value

    def _getActiveEventLoop(self):
        try:
            loop = asyncio.get_running_loop()
            self._loop = loop
            return loop
        except RuntimeError:
            if (self._loop is None or self._loop.is_closed()):
                self._loop = asyncio.new_event_loop()
                asyncio.set_event_loop(self._loop)
                # インタプリタ終了処理時のデフォルトエグゼキュータ閉鎖によるクラッシュを防止
                executor = concurrent.futures.ThreadPoolExecutor(
                    max_workers=int(os.getenv("LOCAL_EXECUTION_WORKERS_PER_LOOP", "10")),
                    thread_name_prefix="crawler-worker"
                )
                self._loop.set_default_executor(executor)
                self._loop._custom_executor = executor  # type: ignore[attr-defined]
            return self._loop

    def _generateConnector(self, _loop):
        """Create a bounded aiohttp connector using the default TLS checks."""
        # SSL Context with secure defaults and compatible ciphers
        ctx = ssl.create_default_context()
        ctx.options |= ssl.OP_NO_TICKET
        try:
            ctx.set_ciphers("HIGH:!aNULL:!eNULL:!EXPORT:!DES:!MD5:!PSK:!RC4")
        except Exception:
            pass
        return aiohttp.TCPConnector(loop=_loop, limit=TCP_CONNECTOR_LIMIT, ssl=ctx)

    def _generateTimeout(self):
        _total = self._getTimeOutSecond()
        return aiohttp.ClientTimeout(total=_total)

    def _getUrl(self):
        return os.getenv("API_BASE_URL") or "http://127.0.0.1:8000"

    def get_seed_urls(self) -> list:
        """Return crawl seed URLs for smoke/guarantee tests (urlList or SEED_URL)."""
        url_list = getattr(self, "urlList", None)
        if url_list:
            return list(url_list)
        seed = getattr(type(self), "SEED_URL", None)
        if isinstance(seed, str) and seed:
            return [seed]
        if isinstance(seed, (list, tuple)):
            return list(seed)
        return []

    def _getApiUrl(self):
        api_url = self._getUrl() + (self._getApiKey() or '')
        return api_url

    async def _fetchWithEachSession(self, detail_url, api_url, loop):
        await self.semaphore.acquire()
        try:
            shared = getattr(self, "_shared_session", None)
            if shared is not None and not getattr(shared, "closed", True):
                return await self._fetch(shared, detail_url, api_url, loop, retry_times=0)
            async with aiohttp.ClientSession(
                headers=header,
                connector=self._generateConnector(self._getActiveEventLoop()),
                timeout=self._generateTimeout(),
                trace_configs=[_request_sent_trace_config()],
            ) as _session:
                try:
                    return await self._fetch(_session, detail_url, api_url, loop, retry_times=0)
                finally:
                    if _session is not None:
                        await _session.close()
        finally:
            self.semaphore.release()

    async def _apply_middlewares_request(self, request_context: dict[str, Any]) -> Any | None:
        for mw in self.middlewares:
            result = await mw.process_request(request_context)
            if result is not None:
                return result
        return None

    async def _apply_middlewares_response(self, response_context: dict[str, Any]) -> dict[str, Any]:
        for mw in reversed(self.middlewares):
            response_context = await mw.process_response(response_context)
        return response_context

    def _wait_for_local_execution(self, thread: threading.Thread, max_timeout: float, detail_url: str):
        start_time = time.monotonic()
        while thread.is_alive():
            thread.join(0.5)
            if os.path.exists(STOP_FLAG_FILE):
                logger.info("stop.flag found, forcing exit...")
                from django.db import close_old_connections
                close_old_connections()
                os._exit(0)
            if time.monotonic() - start_time > max_timeout:
                logger.error("Local execution timed out after %.1fs for %s", max_timeout, detail_url)
                try:
                    from django.db import close_old_connections, connections
                    close_old_connections()
                    connections.close_all()
                except Exception as db_exc:  # noqa: BLE001
                    logger.debug("Failed to close DB connections on timeout: %s", db_exc)
                return detail_url, 504, "LocalTimeout"
        return None

    def _execute_local_target_in_new_loop(self, target_class, path, detail_url, parent_keys, child_errors):
        if os.path.exists(STOP_FLAG_FILE):
            logger.info("Skip local task because STOP_FLAG_FILE exists: %s", detail_url)
            return
        new_loop = asyncio.new_event_loop()
        asyncio.set_event_loop(new_loop)
        _crawl_run_state.keys = parent_keys
        record_thread_activity("local_worker_dispatch", current_url=str(detail_url), parent_list_url=str(getattr(self, "url", "")))
        try:
            target_class().main(detail_url)
        except SiteCrawlAbortedException as exc:
            logger.info("Skipping local background dispatch for %s (%s): %s", path, detail_url, exc)
        except Exception as exc:
            child_errors.append(exc)
            _record_fire_and_forget_failure(path, detail_url, exc)
            logger.error("Local background dispatch failed for %s (%s): %s", path, detail_url, exc, exc_info=exc)
        finally:
            clear_thread_activity("idle")
            self._touch_watchdog_progress()
            _crawl_run_state.keys = None
            try:
                from django.db import close_old_connections, connections
                close_old_connections()
                connections.close_all()
            except Exception as db_exc:  # noqa: BLE001
                logger.debug("Failed to close DB connections in run_in_new_loop: %s", db_exc)
            self._close_loop(new_loop)

    def _handle_local_execution(self, api_url, detail_url):
        parsed = urlparse(api_url)
        path = parsed.path
        target_class = ApiRegistry.get(path)
        
        if not target_class:
            logger.warning("No registry found for local route, falling back to HTTP")
            return None

        logger.debug("Local routing to %s", getattr(target_class, "__name__", str(target_class)))
        parent_keys = _current_dispatch_keys()

        child_errors: list[BaseException] = []

        def run_in_new_loop():
            self._execute_local_target_in_new_loop(target_class, path, detail_url, parent_keys, child_errors)

        max_timeout = float(os.getenv("LOCAL_EXECUTION_TIMEOUT_SEC", "120.0"))
        fire_and_forget = os.getenv("CRAWLER_FIRE_AND_FORGET", "true").lower() in ("true", "1")

        if fire_and_forget:
            if os.path.exists(STOP_FLAG_FILE):
                logger.info("Stop flag active; skipping dispatch for %s -> %s", path, detail_url)
                return detail_url, 499, "Stopped"
            try:
                executor = _get_local_worker_executor()
                fut = executor.submit(run_in_new_loop)
                _track_fire_and_forget_future(fut)
                logger.info("Fire and forget (local dispatch accepted via worker pool): %s -> %s", path, detail_url)
                return detail_url, 202, "FireAndForgetLocal"
            except RuntimeError as re_err:
                logger.warning("Worker executor unavailable (%s); skipping fire-and-forget dispatch for %s", re_err, detail_url)
                return detail_url, 503, "ExecutorShutdown"

        t = threading.Thread(target=run_in_new_loop, daemon=True)
        _track_fire_and_forget_thread(t)
        t.start()
        timeout_res = self._wait_for_local_execution(t, max_timeout, detail_url)
        if timeout_res is not None:
            return timeout_res

        if child_errors:
            logger.error("Local execution failed for %s: %r", detail_url, child_errors[0])
            return detail_url, 500, "LocalError"
        return detail_url, 200, "LocalSync"

    async def _fetch(self, session: aiohttp.ClientSession, detail_url, api_url, loop, retry_times: int):
        if os.path.exists(STOP_FLAG_FILE):
            logging.info("stop.flag found at start of _fetch, aborting: " + detail_url)
            return detail_url, 200, "Aborted"

        # Middleware request hook
        request_context = {
            'method': 'POST',
            'url': api_url,
            'detailUrl': detail_url,
            'retryTimes': retry_times
        }
        mw_result = await self._apply_middlewares_request(request_context)
        if mw_result is not None:
            return mw_result

        _timeout = aiohttp.ClientTimeout(total=3.0, connect=2.0, sock_connect=2.0)
        send_state = {"sent": False}

        local_result = self._handle_local_execution(api_url, detail_url)
        if local_result is not None:
            return local_result

        post_json_data = json.dumps(
            '{"url":"' + detail_url + '"}').encode("utf-8")
        try:
            response: aiohttp.ClientResponse = await session.post(
                api_url, headers=self.headersJson, data=post_json_data, timeout=_timeout, trace_request_ctx=send_state
            )
        except aiohttp.client_exceptions.ClientConnectorError:
            if retry_times > 0:
                await asyncio.sleep(10)
                return await self._fetch(session, detail_url, api_url, loop, retry_times + 1)
            logging.exception("ClientConnectorError: %s", detail_url)
            raise
        except aiohttp.client_exceptions.ServerDisconnectedError:
            if retry_times > 0:
                await asyncio.sleep(10)
                return await self._fetch(session, detail_url, api_url, loop, retry_times + 1)
            logging.exception("ServerDisconnectedError: %s", detail_url)
            raise
        except aiohttp.ConnectionTimeoutError:
            logger.warning("Connect timeout before request was sent: %s", detail_url)
            return detail_url, 504, "ConnectTimeout"
        except TimeoutError:
            if not send_state["sent"]:
                logger.warning("Timeout before request body was sent: %s", detail_url)
                return detail_url, 504, "Timeout"
            logger.info("Fire and forget - Timeout after request was sent (assumed success): %s", detail_url)
            return detail_url, 200, "FireAndForget"
        except Exception:
            logging.exception("fetch error: %s", detail_url)
            raise
        return await self._proc_response(detail_url, response)

    async def _proc_response(self, url, response:aiohttp.ClientResponse):
        response_context = {
            'url': url,
            'status': response.status,
            'text': await response.text(),
            'response': response
        }
        # Middleware response hook
        response_context = await self._apply_middlewares_response(response_context)
        
        if response_context.get('should_retry'):
            # Note: This simple implementation might need session management refinement
            # but follows the proposed structure.
            pass

        return url, response_context['status'], response_context['text']

    async def _run(self, _url):
        _loop = self._getActiveEventLoop()
        
        _timeout: aiohttp.ClientTimeout = self._generateTimeout()
        _connector: aiohttp.TCPConnector = self._generateConnector(_loop)
        url_list = []
        try:
            async with aiohttp.ClientSession(headers=header, connector=_connector, timeout=_timeout) as session:
                try:
                    url_list = await self._treatPage(session, self._getTreatPageArg())
                except Exception as e:
                    logging.exception(f"Error in _run/_treatPage for {_url}: {e}")
                    raise e
                finally:
                    if session is not None:
                        await session.close()
        finally:
            if _connector is not None:
                await _connector.close()

        return await self._callApi(url_list)

    def _afterRunProc(self, run_result):
        # Optional lifecycle hook invoked after execution in subclasses
        pass

    def _close_loop(self, loop: asyncio.AbstractEventLoop | None) -> None:
        if not loop:
            return
        if loop.is_running():
            loop.stop()
        if not loop.is_closed():
            custom_executor = getattr(loop, "_custom_executor", None)
            if custom_executor is not None:
                try:
                    custom_executor.shutdown(wait=False, cancel_futures=True)
                except Exception as ce:  # noqa: BLE001
                    logger.debug("Error shutting down custom executor: %s", ce)
            loop.close()

    def main(self, url):
        self.url = url
        loop: asyncio.AbstractEventLoop | None = None
        run_result = None
        owns_run = _enter_crawl_run()
        try:
            try:
                loop = self._getActiveEventLoop()
                task = loop.create_task(self._run(url))
                res = loop.run_until_complete(task)
                run_result = res if isinstance(res, list) else [res]
            except asyncio.exceptions.TimeoutError:
                if loop and loop.is_running():
                    loop.stop()
                if loop:
                    task = loop.create_task(self._run(url))
                    res = loop.run_until_complete(task)
                    run_result = res if isinstance(res, list) else [res]
        finally:
            if owns_run:
                _wait_for_active_fire_and_forget_threads()
            _exit_crawl_run(owns_run)
            self._close_loop(loop)
        self._afterRunProc(run_result)
        return "finish", 200

    async def _save_error_html_by_url(self, url, model_name, reason="Unknown Error", raw_html=None):
        """Save HTML of failed property/page for debugging"""
        try:
            await asyncio.to_thread(_sync_save_error_html_by_url, url, model_name, reason, raw_html)
        except RuntimeError:
            # Event loop / default executor is shut down; dispatch via dedicated background thread
            threading.Thread(
                target=_sync_save_error_html_by_url,
                args=(url, model_name, reason, raw_html),
                daemon=True,
            ).start()
        except Exception:
            logger.exception("Failed to save error HTML for %s", url)

    def _resolve_target_company(self) -> str | None:
        """APIインスタンスまたはパーサーから対象企業名を特定"""
        comp = getattr(self, "company", None)
        if comp:
            return str(comp).lower()
        if hasattr(self, "parser") and self.parser:
            p_comp = getattr(self.parser, "company", None)
            if p_comp:
                return str(p_comp).lower()
        cls_name = self.__class__.__name__.lower()
        for c in ["mitsui", "sumifu", "tokyu", "nomura", "misawa", "smtrc", "sumai1", "mizuho", "odakyu", "afr", "sekisui", "daiwa", "totate", "athome", "homes", "seibu", "keikyu", "sotetsu", "keisei", "daikyo", "rearie", "heim", "sumirin", "keio", "kenbiya", "ietan", "haseko", "adcast", "toho", "reguide", "ohkuraya", "mec", "polus", "century21", "fukuya"]:
            if c in cls_name:
                return c
        return None

    def _getPararellLimit(self):
        pararell_limit = self._getLocalPararellLimit()
        company = self._resolve_target_company()

        # 中間ページ（エリア・リスト探索）は静的設定並行度（MIDDLE_PARARELL_LIMIT等）を尊重
        if not isinstance(self, ParseDetailPageAsyncBase):
            return pararell_limit

        # 詳細ページは全環境（Cloud / リモート VM / ローカルホスト）・全サイト共通で
        # AdaptiveConcurrencyController を適用する (Issue #2901)。
        # 環境変数オーバーライド (CLOUD_DETAIL_CONCURRENCY / LOCAL_DETAIL_CONCURRENCY / DETAIL_CONCURRENCY)
        # およびサイト別上限 (SITE_CONCURRENCY_CAPS) は Controller 内で一元解決される。
        return AdaptiveConcurrencyController.get_effective_concurrency(company=company)

    @abstractmethod
    def _generateParser(self)->ParserBase:
        pass

    @abstractmethod
    def _getLocalPararellLimit(self)->int:
        pass

    @abstractmethod
    def _getCloudPararellLimit(self)->int:
        pass

    @abstractmethod
    def _getTimeOutSecond(self)->int:
        pass

    @abstractmethod
    def _getApiKey(self):
        pass

    @abstractmethod
    async def _treatPage(self, _session, *arg):
        pass

    @abstractmethod
    def _getTreatPageArg(self):
        pass

    @abstractmethod
    async def _callApi(self, url_list):
        pass


LOG_FAILED_TO_PARSE_MIDDLE_PAGE = "Failed to parse middle page: %s"


# urlを受け取って、そのページから更にドリルダウン先を呼び出す場合の基底クラス
class ParseMiddlePageAsyncBase(ApiAsyncProcBase):

    async def _fetch_middle_page_response(self, session, current_url):
        from package.parser.baseParser import RateLimitedException, ServerBusyException

        site_key = self._check_site_aborted()
        record_thread_activity("middle_page_fetch", current_url=str(current_url), parent_list_url=str(getattr(self, "url", "")))
        self._touch_watchdog_progress()
        try:
            if self._isBsMiddlePage():
                return await self.parser.getResponseBs(session, current_url, self.parser.getCharset())
            return await self.parser.getResponse(session, current_url, self.parser.getCharset())
        except (RateLimitedException, ServerBusyException) as abort_exc:
            self.mark_site_aborted(site_key, str(abort_exc))
            raise SiteCrawlAbortedException(f"Crawl aborted for site '{site_key}': {abort_exc}") from abort_exc
        except SiteCrawlAbortedException:
            raise
        except Exception as e:
            logger.exception("Failed to fetch middle page: %s", current_url)
            await self._save_error_html_by_url(current_url, self.__class__.__name__, f"Middle Page Fetch Failure: {e!s}")
            raise

    @staticmethod
    def _is_explicit_empty_result_page(raw_html: str | None) -> bool:
        if not raw_html:
            return False
        empty_markers = (
            "見つかりませんでした",
            "該当する物件はありません",
            "該当する物件は見つかりませんでした",
            "条件に一致する物件はありません",
            "物件が見つかりません",
        )
        return any(m in raw_html for m in empty_markers)

    async def _handle_zero_middle_page_items(self, response, target_url: str) -> None:
        raw_html_content = str(response) if response is not None else None
        if self._is_explicit_empty_result_page(raw_html_content):
            logger.info("Empty search result page (0 items, skipping error telemetry): %s", target_url)
            return
        logger.warning("Zero items parsed from middle page: %s", target_url)
        await self._save_error_html_by_url(
            target_url,
            self.__class__.__name__,
            f"Zero items parsed from middle page: {target_url}",
            raw_html=raw_html_content,
        )

    async def _extract_middle_page_details(self, response, current_url):
        detail_url_list = []
        try:
            check_site_maintenance(response, site_name=self.__class__.__name__)
            parser_func = self._getParserFunc()
            async for detail_url in self._iter_allowed_detail_urls(parser_func, response):
                detail_url_list.append(detail_url)
            if not detail_url_list:
                await self._handle_zero_middle_page_items(response, self.url)
        except SkipPropertyException:
            # サイトメンテナンス等の予定されたスキップ時はエラーログやエラーHTML保存を行わず再送出する
            raise
        except Exception as e:
            logger.exception(LOG_FAILED_TO_PARSE_MIDDLE_PAGE, current_url)
            raw_html_content = str(response) if response is not None else None
            await self._save_error_html_by_url(
                current_url,
                self.__class__.__name__,
                f"{MIDDLE_PAGE_PARSE_FAILURE_PREFIX} {e!s}",
                raw_html=raw_html_content,
            )
            raise
        return detail_url_list

    async def _extract_next_page_url(self, response, current_url):
        parser_next_func = self._getNextPageParserFunc()
        if parser_next_func is None:
            return ""
        try:
            try:
                return await parser_next_func(response, current_url=current_url)
            except TypeError:
                return await parser_next_func(response)
        except Exception as npe:
            logger.warning("Failed to extract next page URL from %s (stopping pagination safely): %s", current_url, npe)
            raw_html_content = str(response) if response is not None else None
            await self._save_error_html_by_url(
                current_url,
                self.__class__.__name__,
                f"Middle Page Next URL Warning: {npe!s}",
                raw_html=raw_html_content,
            )
            return ""

    def _defer_detail_dispatch_until_list_complete(self) -> bool:
        """一覧ページの全件巡回完了後に詳細ページ取得を一括投入する2フェーズモードを有効にするか。"""
        return False

    def _mark_checkpoint_detail_completed(self, url: str) -> None:
        completed = getattr(self, "_checkpoint_completed_detail_urls", None)
        completed_seen = getattr(self, "_checkpoint_completed_detail_seen", None)
        if completed is None or completed_seen is None or not isinstance(url, str) or not url:
            return
        if url not in completed_seen:
            completed_seen.add(url)
            completed.append(url)
            cp = getattr(self, "_active_list_checkpoint", None)
            if cp is not None and len(completed) % 10 == 0:
                cp.save(
                    completed_start_urls=getattr(self, "_checkpoint_completed_start_urls", []),
                    current_start_url=getattr(self, "_checkpoint_current_start_url", None),
                    next_page_url=getattr(self, "_checkpoint_next_page_url", None),
                    pages_done=getattr(self, "_checkpoint_pages_done", 0),
                    collected_detail_urls=getattr(self, "_checkpoint_collected_detail_urls", []),
                    completed_detail_urls=completed,
                )

    def _record_checkpoint_detail_items(self, items: list[Any]) -> None:
        collected = getattr(self, "_checkpoint_collected_detail_urls", None)
        seen = getattr(self, "_checkpoint_collected_detail_seen", None)
        if collected is None or seen is None:
            return
        for item in items:
            url = self._detailItemUrl(item)
            if isinstance(url, str) and url and url not in seen:
                seen.add(url)
                collected.append(url)

    async def _flush_middle_page_chunk(self, chunk_buffer: list[Any], all_results: list[Any]) -> list[Any]:
        if not chunk_buffer:
            return []
        self._touch_watchdog_progress()
        self._record_checkpoint_detail_items(chunk_buffer)
        if self._defer_detail_dispatch_until_list_complete():
            deferred = getattr(self, "_deferred_detail_items", None)
            if deferred is None:
                deferred = []
                self._deferred_detail_items = deferred
            deferred.extend(chunk_buffer)
            return []
        record_thread_activity("middle_page_chunk_flush", current_url=str(getattr(self, "url", "")))
        page_res = await self._callApi(chunk_buffer)
        if isinstance(page_res, list):
            all_results.extend(page_res)
        elif page_res is not None:
            all_results.append(page_res)
        del page_res
        gc.collect()
        return []

    async def _flush_deferred_detail_items(self, start_url: str, all_results: list[Any]) -> None:
        deferred = getattr(self, "_deferred_detail_items", None)
        if not deferred:
            return
        total = len(deferred)
        logger.info(
            "[TwoPhaseCrawl] List crawl complete for %s: collected %d items; starting detail dispatch phase.",
            start_url,
            total,
        )
        self._deferred_detail_items = []
        chunk_size = 200
        for idx in range(0, total, chunk_size):
            chunk = deferred[idx : idx + chunk_size]
            self._touch_watchdog_progress()
            record_thread_activity("middle_page_chunk_flush", current_url=str(start_url))
            page_res = await self._callApi(chunk)
            if isinstance(page_res, list):
                all_results.extend(page_res)
            elif page_res is not None:
                all_results.append(page_res)
            del page_res
            gc.collect()

    async def _safe_flush_middle_page_chunk(
        self, chunk_buffer: list[Any], all_results: list[Any], current_url: str
    ) -> list[Any]:
        """Issue #2794: チャンクフラッシュ（差分判定DBクエリ・詳細ディスパッチ）を一過性DB例外に対しバックオフ再試行し、
        パーサーHTMLパースエラーから関心事を分離する。
        """
        from django.db import DatabaseError, OperationalError
        from package.api.adaptive_concurrency import AdaptiveConcurrencyController

        max_flush_retries = 3
        flush_retry_delays = (2.0, 5.0, 10.0)

        for attempt in range(1, max_flush_retries + 1):
            try:
                return await self._flush_middle_page_chunk(chunk_buffer, all_results)
            except (OperationalError, DatabaseError) as db_exc:
                err_str = str(db_exc).lower()
                is_retryable_db = (
                    AdaptiveConcurrencyController.is_db_overload_error(db_exc)
                    or any(k in err_str for k in ("2013", "2006", "2002", "10061", "lost connection", "timeout"))
                )
                if is_retryable_db and attempt < max_flush_retries:
                    delay = flush_retry_delays[attempt - 1]
                    logger.warning(
                        "[MiddlePageStream] Transient DB error during chunk flush for %s: %s. Retrying in %.1fs (attempt %d/%d)...",
                        current_url,
                        db_exc,
                        delay,
                        attempt,
                        max_flush_retries,
                    )
                    await asyncio.sleep(delay)
                    continue
                logger.exception(
                    "[MiddlePageStream] Non-recoverable DB error during chunk flush for %s",
                    current_url,
                )
                raise
            except Exception:
                logger.exception(
                    "[MiddlePageStream] Downstream error during chunk flush for %s",
                    current_url,
                )
                raise
        return []

    async def _process_middle_page_stream(self, response, current_url: str, all_results: list[Any]) -> str:
        # Phase 1: Pure HTML Parsing Phase
        # Only exceptions from parser_func are treated as Middle Page Parse Failures.
        collected_items = []
        try:
            check_site_maintenance(response, site_name=self.__class__.__name__)
            parser_func = self._getParserFunc()
            if parser_func:
                async for detail_url in self._iter_allowed_detail_urls(parser_func, response):
                    collected_items.append(detail_url)
        except SkipPropertyException:
            # サイトメンテナンスやアクセスブロック等のスキップ時はエラーログやエラーHTML保存を行わず上位へ伝播
            raise
        except Exception as e:
            logger.exception(LOG_FAILED_TO_PARSE_MIDDLE_PAGE, current_url)
            raw_html_content = str(response) if response is not None else None
            await self._save_error_html_by_url(
                current_url,
                self.__class__.__name__,
                f"{MIDDLE_PAGE_PARSE_FAILURE_PREFIX} {e!s}",
                raw_html=raw_html_content,
            )
            raise

        if not collected_items:
            await self._handle_zero_middle_page_items(response, current_url)

        # Phase 2: Downstream Chunk Flush / Dispatch Phase
        # Sliced in chunks of 200 items. Downstream DB / network errors are isolated from parse failures.
        chunk_size = 200
        for idx in range(0, len(collected_items), chunk_size):
            chunk = collected_items[idx : idx + chunk_size]
            self._touch_watchdog_progress()
            await self._safe_flush_middle_page_chunk(chunk, all_results, current_url)

        self._touch_watchdog_progress()
        return await self._extract_next_page_url(response, current_url)

    async def _detail_worker(self, queue: asyncio.Queue, all_results: list[Any]):
        """キューから詳細URLを取り出し、クラス並行度(semaphore)で順次実行するワーカー"""
        loop = self._getActiveEventLoop()
        api_url = self._getApiUrl()
        while True:
            item = await queue.get()
            if item is None:
                queue.task_done()
                break
            try:
                keys = _current_dispatch_keys()
                if keys is None:
                    keys = set()
                detail_url = self._detailItemUrl(item)
                if not _claim_detail_dispatch(keys, api_url, detail_url):
                    continue
                self._touch_watchdog_progress()
                record_thread_activity("detail_queue_dispatch", current_url=str(detail_url), parent_list_url=str(getattr(self, "url", "")))
                result = await self._fetchDetailOnce(keys, detail_url, api_url, loop)
                self._mark_checkpoint_detail_completed(str(detail_url))
                if isinstance(result, list):
                    all_results.extend(result)
                elif result is not None:
                    all_results.append(result)
            except asyncio.CancelledError:
                queue.task_done()
                raise
            except Exception as e:  # noqa: BLE001
                logger.warning("Error processing detail in worker for %s: %s", getattr(item, "url", item), e)
                fail_url = self._detailItemUrl(item)
                all_results.append((fail_url, 500, f"WorkerError: {e!s}"))
            finally:
                queue.task_done()

    @staticmethod
    def _is_valid_next_page(next_page_url: str | None, current_url: str, visited_urls: set[str]) -> bool:
        return bool(next_page_url and next_page_url != current_url and next_page_url not in visited_urls)

    async def _fetch_page_or_stop(
        self,
        session: aiohttp.ClientSession,
        current_url: str,
        start_url: str,
        all_results: list[Any],
    ):
        try:
            return await self._fetch_middle_page_response(session, current_url)
        except (TimeoutError, LoadPropertyPageException) as fetch_err:
            if current_url != start_url:
                logger.warning(
                    "Failed to fetch middle page %s after retries; stopping pagination gracefully (collected=%d): %s",
                    current_url,
                    len(all_results),
                    fetch_err,
                )
                return None
            raise

    def _build_list_checkpoint(self):
        from package.utils.list_checkpoint import ListCrawlCheckpoint, is_list_checkpoint_enabled

        if not is_list_checkpoint_enabled():
            return None
        return ListCrawlCheckpoint(self.__class__.__name__)

    @staticmethod
    def _extend_unique_str_list(target: list[str], seen: set[str], values: Any) -> None:
        if not isinstance(values, list):
            return
        for value in values:
            if isinstance(value, str) and value and value not in seen:
                seen.add(value)
                target.append(value)

    def _init_list_checkpoint_state(self, checkpoint: Any) -> tuple[list[str], str | None, str | None, int, list[str]]:
        self._active_list_checkpoint = checkpoint
        self._checkpoint_completed_start_urls: list[str] = []
        self._checkpoint_current_start_url: str | None = None
        self._checkpoint_next_page_url: str | None = None
        self._checkpoint_pages_done: int = 0
        self._checkpoint_collected_detail_urls: list[str] = []
        self._checkpoint_collected_detail_seen: set[str] = set()
        self._checkpoint_completed_detail_urls: list[str] = []
        self._checkpoint_completed_detail_seen: set[str] = set()

        saved = checkpoint.load() if checkpoint is not None else None
        if not saved:
            return self._checkpoint_completed_start_urls, None, None, 0, []

        completed_start_urls = [u for u in saved.get("completed_start_urls", []) if isinstance(u, str)]
        self._checkpoint_completed_start_urls = completed_start_urls
        resume_start_url = saved.get("current_start_url") if isinstance(saved.get("current_start_url"), str) else None
        resume_next_page_url = saved.get("next_page_url") if isinstance(saved.get("next_page_url"), str) else None
        resume_pages_done = int(saved.get("pages_done", 0) or 0)
        self._extend_unique_str_list(
            self._checkpoint_collected_detail_urls,
            self._checkpoint_collected_detail_seen,
            saved.get("collected_detail_urls", []),
        )
        self._extend_unique_str_list(
            self._checkpoint_completed_detail_urls,
            self._checkpoint_completed_detail_seen,
            saved.get("completed_detail_urls", []),
        )
        pending_detail_urls = [
            u for u in self._checkpoint_collected_detail_urls
            if u not in self._checkpoint_completed_detail_seen
        ]
        logger.info(
            "[ListCheckpoint] Loaded checkpoint for %s: completed_areas=%d, resume_area=%s, next_page=%s, pages_done=%d, pending_detail_urls=%d (completed=%d)",
            self.__class__.__name__,
            len(completed_start_urls),
            resume_start_url,
            resume_next_page_url,
            resume_pages_done,
            len(pending_detail_urls),
            len(self._checkpoint_completed_detail_urls),
        )
        return completed_start_urls, resume_start_url, resume_next_page_url, resume_pages_done, pending_detail_urls

    async def _redispatch_pending_checkpoint_details(self, pending_detail_urls: list[str], all_results: list[Any]) -> None:
        if not pending_detail_urls:
            return
        logger.info(
            "[ListCheckpoint] Resuming %d unsearched detail URLs from checkpoint (skipping %d already completed).",
            len(pending_detail_urls),
            len(self._checkpoint_completed_detail_urls),
        )
        chunk_size = 200
        for idx in range(0, len(pending_detail_urls), chunk_size):
            await self._flush_middle_page_chunk(pending_detail_urls[idx : idx + chunk_size], all_results)

    def _record_completed_start_url(self, checkpoint: Any, completed_start_urls: list[str], completed_set: set[str], start_url: str) -> None:
        if start_url not in completed_set:
            completed_start_urls.append(start_url)
            completed_set.add(start_url)
        if checkpoint is None:
            return
        self._checkpoint_current_start_url = None
        self._checkpoint_next_page_url = None
        self._checkpoint_pages_done = 0
        checkpoint.save(
            completed_start_urls=completed_start_urls,
            current_start_url=None,
            next_page_url=None,
            pages_done=0,
            collected_detail_urls=self._checkpoint_collected_detail_urls,
            completed_detail_urls=self._checkpoint_completed_detail_urls,
        )

    async def _crawl_single_start_url(
        self,
        session: aiohttp.ClientSession,
        start_url: str,
        all_results: list[Any],
        *,
        resume_start_url: str | None,
        resume_next_page_url: str | None,
        resume_pages_done: int,
    ) -> None:
        is_resume_area = bool(resume_start_url == start_url and resume_next_page_url)
        self._checkpoint_resume_url = resume_next_page_url if is_resume_area else None
        self._checkpoint_initial_pages_done = resume_pages_done if is_resume_area else 0
        if is_resume_area:
            logger.info(
                "[ListCheckpoint] Resuming %s from %s (skipping %d completed pages)",
                start_url,
                self._checkpoint_resume_url,
                self._checkpoint_initial_pages_done,
            )
        await self._crawl_pages(session, start_url, all_results)
        self._checkpoint_resume_url = None
        self._checkpoint_initial_pages_done = 0

    async def _crawl_start_urls(self, session: aiohttp.ClientSession, primary_url: Any, all_results: list[Any]) -> None:
        extra_urls = getattr(self, "_extra_start_urls", ()) or ()
        start_urls = list(primary_url) if isinstance(primary_url, (list, tuple)) else [primary_url]
        start_urls.extend(extra_urls)

        checkpoint = self._build_list_checkpoint()
        (
            completed_start_urls,
            resume_start_url,
            resume_next_page_url,
            resume_pages_done,
            pending_detail_urls,
        ) = self._init_list_checkpoint_state(checkpoint)
        await self._redispatch_pending_checkpoint_details(pending_detail_urls, all_results)

        completed_set = set(completed_start_urls)
        for start_url in start_urls:
            if start_url in completed_set:
                logger.info("[ListCheckpoint] Skipping already-completed start_url: %s", start_url)
                continue
            await self._crawl_single_start_url(
                session,
                start_url,
                all_results,
                resume_start_url=resume_start_url,
                resume_next_page_url=resume_next_page_url,
                resume_pages_done=resume_pages_done,
            )
            self._record_completed_start_url(checkpoint, completed_start_urls, completed_set, start_url)

        if self._defer_detail_dispatch_until_list_complete():
            label = start_urls[0] if len(start_urls) == 1 else f"{len(start_urls)} areas ({start_urls[0]} ...)"
            await self._flush_deferred_detail_items(label, all_results)

        if checkpoint is not None:
            checkpoint.clear()
            logger.info("[ListCheckpoint] Cleared checkpoint for %s after completing all start_urls.", self.__class__.__name__)

    def main(self, _url, extra_urls=()):
        self._extra_start_urls = tuple(extra_urls) if extra_urls else ()
        return super().main(_url)

    async def _crawl_pages(self, session: aiohttp.ClientSession, start_url: str, all_results: list[Any]):
        checkpoint = getattr(self, "_active_list_checkpoint", None)
        completed_start_urls = getattr(self, "_checkpoint_completed_start_urls", None)
        resume_url = getattr(self, "_checkpoint_resume_url", None)
        initial_pages_done = int(getattr(self, "_checkpoint_initial_pages_done", 0) or 0)
        current_url = resume_url or start_url
        visited_urls: set[str] = set()
        pages_done = initial_pages_done
        while current_url and current_url not in visited_urls:
            visited_urls.add(current_url)
            self.url = current_url

            response = await self._fetch_page_or_stop(session, current_url, start_url, all_results)
            if response is None:
                break
            try:
                next_page_url = await self._process_middle_page_stream(response, current_url, all_results)
            finally:
                del response
                gc.collect()

            pages_done += 1
            if not self._is_valid_next_page(next_page_url, current_url, visited_urls):
                break
            if checkpoint is not None:
                self._checkpoint_current_start_url = start_url
                self._checkpoint_next_page_url = next_page_url
                self._checkpoint_pages_done = pages_done
                checkpoint.save(
                    completed_start_urls=completed_start_urls or [],
                    current_start_url=start_url,
                    next_page_url=next_page_url,
                    pages_done=pages_done,
                    collected_detail_urls=getattr(self, "_checkpoint_collected_detail_urls", []),
                    completed_detail_urls=getattr(self, "_checkpoint_completed_detail_urls", []),
                )
            current_url = next_page_url

    async def _run(self, _url):
        """一覧・中間ページの次ページネーションを同一ループ内で反復処理し、再帰スレッド生成とOOMを防止 (FR-CRW-012)
        詳細パースは非同期キュー (上限 DEFAULT_DISPATCH_QUEUE_SIZE) 経由でワーカープールが非同期処理する。
        """
        _loop = self._getActiveEventLoop()
        _timeout: aiohttp.ClientTimeout = self._generateTimeout()
        _connector: aiohttp.TCPConnector = self._generateConnector(_loop)

        all_results = []
        api_key = self._getApiKey() or ""
        is_detail_dispatch = "detail" in api_key.lower()

        if is_detail_dispatch:
            queue_size = DEFAULT_DISPATCH_QUEUE_SIZE
            self._detail_queue = asyncio.Queue(maxsize=queue_size)
            worker_count = max(1, self._getPararellLimit())
            workers = [
                asyncio.create_task(self._detail_worker(self._detail_queue, all_results))
                for _ in range(worker_count)
            ]
        else:
            self._detail_queue = None
            workers = []

        try:
            async with aiohttp.ClientSession(
                headers=header,
                connector=_connector,
                timeout=_timeout,
                trace_configs=[_request_sent_trace_config()],
            ) as session:
                self._shared_session = session
                try:
                    await self._crawl_start_urls(session, _url, all_results)
                    if self._detail_queue is not None:
                        await self._detail_queue.join()
                        for _ in workers:
                            await self._detail_queue.put(None)
                        await asyncio.gather(*workers, return_exceptions=True)
                finally:
                    self._shared_session = None

        finally:
            if self._detail_queue is not None:
                self._detail_queue = None
            for w in workers:
                if not w.done():
                    w.cancel()
            if workers:
                await asyncio.gather(*workers, return_exceptions=True)
            if _connector is not None:
                await _connector.close()

        return all_results




    async def _treatPage(self, _session, *arg):
        try:
            if self._isBsMiddlePage():
                 response = await self.parser.getResponseBs(_session, self.url, self.parser.getCharset())
            else:
                 response = await self.parser.getResponse(_session, self.url, self.parser.getCharset())
        except Exception as e:
            logging.error(f"Failed to fetch middle page: {self.url}")
            await self._save_error_html_by_url(self.url, self.__class__.__name__, f"Middle Page Fetch Failure: {e!s}")
            raise e

        detail_url_list = []
        try:
            parser_func = self._getParserFunc()
            async for detail_url in self._iter_allowed_detail_urls(parser_func, response):
                detail_url_list.append(detail_url)
        except Exception as e:
            logger.error(LOG_FAILED_TO_PARSE_MIDDLE_PAGE, self.url)
            raw_html_content = str(response) if response is not None else None
            await self._save_error_html_by_url(
                self.url,
                self.__class__.__name__,
                f"{MIDDLE_PAGE_PARSE_FAILURE_PREFIX} {e!s}",
                raw_html=raw_html_content
            )
            raise e
        finally:
            # 次のページを開く (後方互換性: 単体テスト等で直接 _treatPage が呼ばれた場合のみ)
            parser_next_func = self._getNextPageParserFunc()
            if parser_next_func is not None:
                next_page_url = await parser_next_func(response)
                if next_page_url and len(next_page_url) > 0:
                    await self._fetchNextPage(next_page_url)

        return detail_url_list

    async def _fetchNextPage(self, next_page_url):
        async with aiohttp.ClientSession(
            headers=header,
            connector=self._generateConnector(self._getActiveEventLoop()),
            timeout=self._generateTimeout(),
            trace_configs=[_request_sent_trace_config()],
        ) as another_session:
            try:
                await self._fetch(
                    session=another_session,
                    detail_url=next_page_url,
                    api_url=self._getUrl() + (self._getNextPageApiKey() or ''),
                    loop=self._getActiveEventLoop(),
                    retry_times=0,
                )
            except Exception as npe:  # noqa: BLE001
                logger.warning(f"Failed to fetch next page {next_page_url}: {npe}")

    def _getTreatPageArg(self):
        return

    def _differentialModelClass(self):
        if not (hasattr(self, "parser") and self.parser):
            return None
        try:
            entity = self.parser.createEntity()
        except Exception:  # noqa: BLE001
            return None
        return entity.__class__ if entity is not None else None

    @staticmethod
    def _detailItemUrl(detail_item) -> str:
        if isinstance(detail_item, ListItem):
            return detail_item.url
        if isinstance(detail_item, (tuple, list)):
            return detail_item[0]
        return str(detail_item)

    async def _callApi(self, url_list):
        if not url_list:
            return []

        model_class = self._differentialModelClass()
        api_key = self._getApiKey() or ""
        is_detail_dispatch = "detail" in api_key.lower()

        to_fetch = url_list
        if is_detail_dispatch and model_class is not None:
            ttl_days = int(os.getenv("DIFFERENTIAL_TTL_DAYS", "14"))
            force_full = os.getenv("FORCE_FULL_CRAWL", "false").lower() in ("true", "1")
            enabled = os.getenv("ENABLE_DIFFERENTIAL_CRAWL", "true").lower() in ("true", "1")
            to_fetch, _ = await filter_differential_items(
                items=url_list,
                model_class=model_class,
                ttl_days=ttl_days,
                force_full=force_full,
                enabled=enabled,
            )

        queue = getattr(self, "_detail_queue", None)
        if is_detail_dispatch and queue is not None:
            for detail_item in to_fetch:
                await queue.put(detail_item)
            return []

        tasks = []
        loop = self._getActiveEventLoop()
        api_url = self._getApiUrl()
        keys = _current_dispatch_keys()
        if keys is None:
            keys = set()
        for detail_item in to_fetch:
            detail_url = self._detailItemUrl(detail_item)
            if not _claim_detail_dispatch(keys, api_url, detail_url):
                continue
            colo = self._fetchDetailOnce(keys, detail_url, api_url, loop)
            task = asyncio.create_task(colo)
            tasks.append(task)

        try:
            return await asyncio.gather(*tasks)
        except BaseException:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise

    async def _fetchDetailOnce(self, keys, detail_url, api_url, loop):
        try:
            result = await self._fetchWithEachSession(detail_url, api_url, loop)
        except BaseException:
            _release_detail_dispatch(keys, api_url, detail_url)
            raise
        if _is_retryable_dispatch_result(result):
            _release_detail_dispatch(keys, api_url, detail_url)
        return result

    async def _iter_allowed_detail_urls(self, parser_func: Any, response: Any):
        async for detail_url in parser_func(response):
            if self._is_allowed_detail_url(detail_url):
                yield detail_url

    def _is_allowed_detail_url(self, detail_url: Any) -> bool:
        """全サイト共通: パーサーの許可ドメイン外の外部URLをクロール対象から除外する (Issue #2206)"""
        parser = getattr(self, "parser", None)
        validator = getattr(parser, "is_allowed_property_url", None)
        if not callable(validator):
            return True
        url_str = getattr(detail_url, "url", detail_url)
        if not isinstance(url_str, str) or not url_str.startswith(("http://", "https://")):
            return True
        if not validator(url_str):
            logger.debug("[%s] Skipping external-domain URL: %s", self.__class__.__name__, url_str)
            return False
        return True

    @abstractmethod
    def _getParserFunc(self) -> Any:

        pass

    def _getNextPageParserFunc(self):
        return None

    def _getNextPageApiKey(self):
        return None

    def _isBsMiddlePage(self):
        return False


# 物件詳細ページのurlを受け取って、そのページ内の物件情報を取得、保存する場合の基底クラス
class ParseDetailPageAsyncBase(ApiAsyncProcBase):

    async def _run(self, _url):
        """詳細ページURLを受け取り、適切なパーサーでパース・保存を実行"""
        from package.parser.baseParser import RateLimitedException, ServerBusyException

        # Update parser dynamically based on current URL
        try:
            from package.utils.url_router import UrlRouter
            self.parser = UrlRouter.create_parser(_url) or self._generateParser()
        except Exception:
            self.parser = self._generateParser()
        site_key = self._check_site_aborted()
        _loop = self._getActiveEventLoop()
        _timeout:int = self._generateTimeout()
        _connector = self._generateConnector(_loop)
        item = None
        async with aiohttp.ClientSession(headers=header, connector=_connector, timeout=_timeout) as session:
            try:
                item = await self._treatPage(session, self._getTreatPageArg())
            except (RateLimitedException, ServerBusyException) as abort_exc:
                self.mark_site_aborted(site_key, str(abort_exc))
                raise SiteCrawlAbortedException(f"Crawl aborted for site '{site_key}': {abort_exc}") from abort_exc
            except SiteCrawlAbortedException:
                raise
            except Exception as e:
                logging.exception("Error during _treatPage: %s", e)
                item = None
            finally:
                if session is not None:
                    await session.close()
                if _connector is not None:
                    await _connector.close()
                if item is not None and hasattr(item, "_soup"):
                    try:
                        _s = getattr(item, "_soup", None)
                        if _s is not None and hasattr(_s, "decompose"):
                            _s.decompose()
                        delattr(item, "_soup")
                    except Exception:
                        pass
                gc.collect()
        return item

    async def _getContent(self, session, url):
        max_retries = 3
        retry_count = 0
        
        while retry_count <= max_retries:
            try:
                async with session.get(
                    url, timeout=aiohttp.ClientTimeout(total=15, connect=5, sock_read=10)
                ) as response:
                    status_code = response.status
                    logging.info(f"Response status: {status_code} for URL: {url}")
                    if status_code != 200:
                        raise RuntimeError(f"HTTP Error: {status_code} for URL: {url}")
                    return await response.read()
            except (aiohttp.client_exceptions.ClientConnectorError, 
                    aiohttp.client_exceptions.ServerDisconnectedError) as e:
                retry_count += 1
                if retry_count > max_retries:
                    logger.exception("Max retries (%s) exceeded for %s", max_retries, url)
                    raise
                
                # Exponential backoff: 2s, 4s, 8s
                wait_time = 2 ** retry_count
                logger.warning("Connection error for %s, retry %s/%s after %ss", url, retry_count, max_retries, wait_time)
                logger.warning("Exception type: %s, Details: %s", type(e).__name__, e)
                await asyncio.sleep(wait_time)
            except Exception:
                logger.exception("Unexpected error getting content from %s", url)
                raise

    @staticmethod
    def _detect_company_name(item) -> str:
        from package.site_registry import SiteRegistry

        return SiteRegistry.detect_company_from_model(item)

    SITE_DOWNLOAD_DELAYS: ClassVar[dict[str, float]] = {
        "nomura": 0.5,
        "mitsui": 0.5,
        "smtrc": 1.0,
        "sumai1": 0.5,
        "odakyu": 0.5,
        "kenbiya": 2.0,
    }
    _SITE_RATE_LOCK: ClassVar[threading.Lock] = threading.Lock()
    _SITE_NEXT_ALLOWED: ClassVar[dict[str, float]] = {}

    async def _apply_download_delay_if_needed(self):
        """WAF/レートリミット保護対象サイトの場合に並行リクエスト間で適切な間隔（レートリミット）を保証"""
        company = self._resolve_target_company()
        if not company:
            return
        delay = self.SITE_DOWNLOAD_DELAYS.get(company, 0.0)
        if delay <= 0.0:
            return

        with self._SITE_RATE_LOCK:
            now = time.monotonic()
            next_allowed = self._SITE_NEXT_ALLOWED.get(company, now)
            effective_delay = delay / max(1, self._getPararellLimit())
            # 過去に滞留した時刻は now に引き上げ、未来時刻の過剰累積は安全上限(最大30秒)にキャップして時間単位のハングを防止
            base_time = max(now, next_allowed)
            max_future = now + min(30.0, effective_delay * 10)
            scheduled_time = min(base_time, max_future)
            self._SITE_NEXT_ALLOWED[company] = scheduled_time + effective_delay
            wait_sec = scheduled_time - now

        if wait_sec > 0:
            await asyncio.sleep(wait_sec)

    def _classify_fetch_exception(self, exc: Exception, is_retry: bool = False):
        """詳細ページ取得時の例外を分類して (item, is_listing_ended, error) を返す"""
        suffix = " on retry" if is_retry else ""
        if isinstance(exc, ListingEndedException):
            logging.info(f"Skipping property (Listing Ended{suffix}): {type(exc).__name__} for URL: {self.url}")
            return None, True, None
        if isinstance(exc, (ParserFailureException, ValidationError)):
            logging.warning(f"Parsing/Data failure{suffix} for URL: {self.url}: {exc}")
            return None, False, exc
        if isinstance(exc, ServerBusyException):
            logging.warning(f"ServerBusy detected{suffix} ({type(exc).__name__} for URL: {self.url}); aborting remaining detail workers.")
            _server_busy_abort_event.set()
            return None, False, None
        if isinstance(exc, IncompatiblePropertyTypeException):
            logging.info(f"Skipping property{suffix} (IncompatiblePropertyType): {type(exc).__name__} for URL: {self.url}")
            return None, False, None
        if isinstance(exc, SkipPropertyException):
            if getattr(exc, "permanent", False):
                logging.info(f"Skipping property permanently{suffix} (Delisting stale record): {exc} for URL: {self.url}")
                return None, True, None
            host = urlparse(str(self.url)).netloc.lower()
            cooldown_cfg = self._get_cooldown_config()
            if cooldown_cfg is not None:
                _crawl_cooldown_controller.trigger_cooldown(host, cooldown_cfg[1], reason=str(exc))
            else:
                _detail_circuit_breaker.record_skip(host)
            logging.info(f"Skipping property{suffix} (ServerBusy/Blocked/Other): {type(exc).__name__} for URL: {self.url}")
            return None, False, None
        return None, False, exc

    def _get_cooldown_config(self) -> tuple[float, float] | None:
        return None

    def _get_cooldown_hooks(self) -> tuple[Any, Any]:
        return (None, None)

    async def _execute_single_detail_fetch(self):
        """詳細ページ単一回フェッチを実行"""
        if _server_busy_abort_event.is_set():
            raise ServerBusyException(f"Aborted due to prior ServerBusyException: {self.url}")
        host = urlparse(str(self.url)).netloc.lower()
        if _detail_circuit_breaker.is_open(host):
            return None
        cooldown_cfg = self._get_cooldown_config()
        if cooldown_cfg is not None:
            on_pause, on_resume = self._get_cooldown_hooks()
            await _crawl_cooldown_controller.wait_if_needed(
                host, cooldown_cfg[0], cooldown_cfg[1], on_pause=on_pause, on_resume=on_resume
            )
        req_headers = dict(header) if isinstance(header, dict) else {}
        cookie_hdr = _crawl_cooldown_controller.get_cookie_header(host)
        if cookie_hdr:
            req_headers["Cookie"] = cookie_hdr
        item = None
        _connector = self._generateConnector(self._getActiveEventLoop())
        await self.semaphore.acquire()
        try:
            await self._apply_download_delay_if_needed()
            record_thread_activity("detail_page_fetch", current_url=str(self.url))
            self._touch_watchdog_progress()
            async with aiohttp.ClientSession(
                headers=req_headers,
                connector=_connector,
                timeout=self._generateTimeout()
            ) as dtl_session:
                try:
                    item = await self.parser.parsePropertyDetailPage(session=dtl_session, url=self.url)
                except SkipPropertyException:
                    raise
                except Exception as e:
                    logging.exception("exception get item for URL: %s Details: %s", self.url, e)
                    raise
                finally:
                    if dtl_session is not None:
                        await dtl_session.close()
                    if _connector is not None:
                        await _connector.close()
        finally:
            self.semaphore.release()
        return item

    async def _fetch_detail_item(self):
        try:
            item = await self._execute_single_detail_fetch()
            if item is not None:
                _detail_circuit_breaker.record_success(urlparse(str(self.url)).netloc.lower())
            return item, False, None
        except (LoadPropertyPageException, TimeoutError, ReadPropertyNameException):
            logging.debug("get item retry")
            try:
                item = await self._execute_single_detail_fetch()
                return item, False, None
            except (LoadPropertyPageException, TimeoutError, ReadPropertyNameException) as e:
                logging.error(f"get item exception (retry failed) for URL: {self.url}: {e}", exc_info=e)
                await self._save_error_html_by_url(self.url, self.parser.createEntity().__class__.__name__, "Detail Page Retry Failure")
                CrawlerReporter.failure(self.url, self.parser.createEntity().__class__.__name__, f"Retry Failed: {e!s}")
                return None, False, e
            except Exception as e:
                return self._classify_fetch_exception(e, is_retry=True)
        except Exception as e:
            classified = self._classify_fetch_exception(e, is_retry=False)
            if not isinstance(e, (ListingEndedException, ParserFailureException, ValidationError, SkipPropertyException)):
                logging.error(f"get item exception for URL: {self.url}", exc_info=e)
            return classified

    @staticmethod
    def _handle_duplicate_entry_fallback(item, model_class, current_day, current_time):
        """並行実行等で直前に他スレッドが同URLを作成した場合は既存レコードを取得して上書き更新"""
        try:
            latest_existing = UrlMatcher.find_match_in_queryset(
                model_class.objects, "pageUrl", item.pageUrl
            )
            if latest_existing:
                item.id = latest_existing.id
                item._state.adding = False
                item.inputDate = latest_existing.inputDate or current_day
                item.inputDateTime = latest_existing.inputDateTime or current_time
                item.updateDateTime = current_time
                item.save()
                return True
        except (OperationalError, DatabaseError, ValueError) as inner_e:
            if isinstance(inner_e, OperationalError) and AdaptiveConcurrencyController.is_db_overload_error(inner_e):
                AdaptiveConcurrencyController.record_db_overload(f"SingleSaveFallback: {inner_e}")
            logger.warning(f"Failed fallback update on duplicate for {item.pageUrl}: {inner_e}")
        return False

    @classmethod
    def _save_item_record_with_duplicate_fallback(cls, item, model_class, current_day, current_time):
        try:
            item.save()
        except Exception as e:
            if isinstance(e, OperationalError) and AdaptiveConcurrencyController.is_db_overload_error(e):
                AdaptiveConcurrencyController.record_db_overload(f"SingleSave: {e}")

            err_str = str(e).lower()
            if "2006" in err_str or "gone away" in err_str:
                close_old_connections()
                item.save()
            elif "duplicate entry" in err_str or "1062" in err_str:
                if not cls._handle_duplicate_entry_fallback(item, model_class, current_day, current_time):
                    raise
            else:
                raise

    @classmethod
    def _should_preserve_existing_valid_record(cls, existing_record, new_item) -> tuple[bool, list[str]]:
        """Protect an already-valid DB property row from being overwritten by a newly broken parse (Issue #1410)."""
        from django.db import models as dj_models
        from package.utils.data_validator import PropertyDataValidator

        if not isinstance(existing_record, dj_models.Model):
            return False, []
        ptype = PropertyTypeDetector.detect_from_object(new_item)
        if not ptype or ptype == "unknown":
            return False, []
        new_ok, new_reasons = PropertyDataValidator.validate_property(new_item, ptype)
        if new_ok:
            return False, []
        old_ok, _ = PropertyDataValidator.validate_property(existing_record, ptype)
        return old_ok, new_reasons

    async def _save_property_and_price_history(self, item):
        current_time = datetime.datetime.now()
        current_day = datetime.date.today()

        item.pageUrl = UrlMatcher.normalize(item.pageUrl)
        model_class = item.__class__
        try:
            existing_record = await sync_to_async(
                lambda: UrlMatcher.find_match_in_queryset(model_class.objects, "pageUrl", item.pageUrl)
            )()
        except OperationalError as e:
            if AdaptiveConcurrencyController.is_db_overload_error(e):
                AdaptiveConcurrencyController.record_db_overload(f"CheckExisting: {e}")
            logger.exception("Operational error checking existing record for %s, aborting save", item.pageUrl)
            return
        except Exception:
            logger.exception("Failed to check existing record for %s, aborting save", item.pageUrl)
            return

        if existing_record:
            preserve_old, broken_reasons = self._should_preserve_existing_valid_record(existing_record, item)
            if preserve_old:
                item.id = existing_record.id
                logger.warning(
                    "[Overwrite Protection] Preserving existing valid DB record for %s; new parse failed validation: %s",
                    item.pageUrl,
                    "; ".join(broken_reasons),
                )
                self._save_error_html_record(item, broken_reasons)
                await self._validate_and_tag_property_integrity(item)
                return

            item.id = existing_record.id
            item._state.adding = False
            item.inputDate = existing_record.inputDate or current_day
            item.inputDateTime = existing_record.inputDateTime or current_time
            item.updateDateTime = current_time

            old_p = existing_record.price
            new_p = item.price
            if old_p is not None and new_p is not None and old_p != new_p:
                await self._record_price_revision(item, old_p, new_p)
        else:
            item.inputDateTime = current_time
            item.inputDate = current_day
            item.updateDateTime = current_time

        logging.debug(f"Attempting to save item (Single): {item.propertyName} ({item.pageUrl})")
        await sync_to_async(self._save_item_record_with_duplicate_fallback)(item, model_class, current_day, current_time)
        logging.debug(f"Successfully saved item (Single): {item.propertyName} ({item.pageUrl})")

        # 通常クローリング時のリアルタイムデータ不正チェック (Issue #665)
        await self._validate_and_tag_property_integrity(item)

    async def _validate_and_tag_property_integrity(self, item):
        """通常クローリング保存直後にデータ品質を検証し、パーサー修復要否をPropertyEvaluationに記録する"""
        await sync_to_async(self._tag_integrity_sync)(item)

    def _tag_integrity_sync(self, item):
        """単件・バッチ保存共通の保存後整合性チェック (tag_property_integrity)"""
        try:
            company = self._detect_company_name(item)
            property_type = PropertyTypeDetector.detect_from_object(item)
            self._touch_watchdog_progress(item)
            is_valid, reasons = tag_property_integrity(item, property_type, company)
            if not is_valid:
                logger.warning(
                    "[DATA INTEGRITY DETECTED ON CRAWL] %s (%s): %s",
                    item.pageUrl, property_type, "; ".join(reasons)
                )
        except (AttributeError, ValueError, TypeError, KeyError) as e:
            logger.warning("Failed to validate and tag property integrity for %s: %s", item.pageUrl, e)
    async def _record_price_revision(self, item, old_p, new_p):
        company = self._detect_company_name(item)
        property_type = PropertyTypeDetector.detect_from_object(item)
        try:
            def create_price_history():
                hist = PropertyPriceHistory.objects.create(
                    property_url=item.pageUrl,
                    company=company,
                    property_type=property_type,
                    old_price=old_p,
                    new_price=new_p,
                    price_diff=new_p - old_p,
                )
                try:
                    from package.ml.evaluation_ssot import touch_evaluations_price_changed

                    touch_evaluations_price_changed(
                        [(item.pageUrl, new_p, new_p - old_p, getattr(hist, "recorded_at", None))]
                    )
                except Exception as ssot_exc:  # noqa: BLE001
                    logger.debug("SSOT price change touch skipped for %s: %s", item.pageUrl, ssot_exc)
            await sync_to_async(create_price_history)()
            logging.info(f"[Price Revision] {item.pageUrl}: {old_p} -> {new_p} (diff: {new_p - old_p:+d})")
        except Exception as he:
            logging.warning(f"Failed to record price history for {item.pageUrl}: {he}")

    def _check_crawler_limit(self):
        global GLOBAL_SAVE_COUNT
        try:
            GLOBAL_SAVE_COUNT += 1
        except NameError:
            GLOBAL_SAVE_COUNT = 1

        limit = int(os.getenv("CRAWLER_LIMIT", 0))
        if limit > 0:
            logging.info(f"Global Save Count: {GLOBAL_SAVE_COUNT}/{limit}")
            if GLOBAL_SAVE_COUNT >= limit:
                logging.info(f"Hit limit {limit}. Exiting...")
                os._exit(0)

    @staticmethod
    def _compute_inline_dcf_defaults(item, property_type: str, interior_score: float = 3.0, layout_score: float = 3.0) -> dict:
        try:
            from package.ml.dcf_valuation import evaluate_dcf_and_yields

            dcf_res = evaluate_dcf_and_yields(
                item, property_type, interior_score=interior_score, layout_score=layout_score
            )
            return {
                "expected_gross_yield": dcf_res.expected_gross_yield,
                "expected_net_yield": dcf_res.expected_net_yield,
                "estimated_annual_rent": dcf_res.estimated_annual_rent,
                "dcf_theoretical_price": dcf_res.dcf_theoretical_price,
            }
        except Exception as exc:  # noqa: BLE001
            logger.debug("Inline DCF calculation skipped for %s: %s", getattr(item, "pageUrl", ""), exc)
            return {}

    async def _run_stage1_eval(self, item, company, property_type, asking_price, property_eval_cls, predict_first_stage):
        from package.ml.evaluation.record_builder import (
            _check_first_stage_passed,
            _resolve_p10_and_uncertainty,
        )

        price_stage1, p10_stage1 = await sync_to_async(_predict_inline_stage1_with_p10)(item, predict_first_stage)
        p10_dec, unc_ratio = _resolve_p10_and_uncertainty(float(price_stage1 or 0.0), p10_stage1)
        is_passed = _check_first_stage_passed(asking_price, float(price_stage1 or 0.0), p10_dec)

        chidai_val = getattr(item, "chidai", None)
        if chidai_val is None and getattr(item, "chidaiStr", None):
            chidai_val = parse_chidai(item.chidaiStr)
        monthly_rent = int(chidai_val) if chidai_val and int(chidai_val) > 0 else None
        liability = Decimal(int((monthly_rent * 12.0) / 10000.0 / 0.05)) if monthly_rent else None
        dcf_defaults = await sync_to_async(self._compute_inline_dcf_defaults)(item, property_type)

        from package.utils.data_validator import resolve_canonical_eval_property_type

        eval_ptype = resolve_canonical_eval_property_type(item, property_type)
        eval_record, _ = await sync_to_async(property_eval_cls.objects.update_or_create)(
            property_url=item.pageUrl,
            defaults={
                "company": company,
                "property_type": eval_ptype,
                "property_id": item.id,
                "first_stage_predicted_price": price_stage1,
                "first_stage_p10_price": p10_dec,
                "prediction_uncertainty_ratio": unc_ratio,
                "is_first_stage_passed": is_passed,
                "analysis_status": "pending",
                "monthly_land_rent": monthly_rent,
                "land_rent_liability": liability,
                **dcf_defaults,
            }
        )
        try:
            from package.ml.evaluation_ssot import SSOT_MODEL_FIELD_NAMES, populate_evaluation_ssot_fields

            def _sync_ssot_fields():
                populate_evaluation_ssot_fields(eval_record, item)
                if getattr(eval_record, "is_anomaly", False):
                    eval_record.is_first_stage_passed = False
                eval_record.save(update_fields=[*SSOT_MODEL_FIELD_NAMES, "is_first_stage_passed"])

            await sync_to_async(_sync_ssot_fields)()
        except Exception as ssot_exc:  # noqa: BLE001
            logger.debug("Inline SSOT field sync skipped for %s: %s", getattr(item, "pageUrl", ""), ssot_exc)
        return eval_record, price_stage1, bool(eval_record.is_first_stage_passed)

    async def _run_dedup_and_investment(self, item, eval_record, property_type):
        from package.utils.deduplication import find_duplicate_property
        duplicate_parent = await sync_to_async(find_duplicate_property)(eval_record)
        if duplicate_parent:
            eval_record.duplicate_of = duplicate_parent
            eval_record.is_slack_notified = True
            await sync_to_async(eval_record.save)()
            logging.info(f"Deduplication: Property {item.pageUrl} is linked as a duplicate of {duplicate_parent.property_url}. Skipping Slack notification.")

        if PropertyTypeDetector.is_investment(property_type):
            from package.ml.investment_evaluator import evaluate_investment_property
            eval_record = await sync_to_async(evaluate_investment_property)(item, eval_record)
            await sync_to_async(eval_record.save)()

    async def _upload_single_property_image(self, eval_record, property_type, idx, img, property_image_cls):
        try:
            resp = await sync_to_async(requests.get)(img["url"], timeout=10)
            if resp.status_code == 200:
                img_bytes = resp.content
                base_url = img["url"].split('?')[0].lower()
                if base_url.endswith(".png"):
                    ext = ".png"
                elif base_url.endswith(".webp"):
                    ext = ".webp"
                else:
                    ext = ".jpg"
                object_key = f"{property_type}/{eval_record.id}_{idx}_{uuid.uuid4().hex}{ext}"
                content_type = "image/jpeg" if ext == ".jpg" else f"image/{ext[1:]}"
                from package.utils.storage import get_image_storage_manager

                storage_url = get_image_storage_manager().upload_image_bytes(img_bytes, object_key, content_type)
                await sync_to_async(property_image_cls.objects.create)(
                    evaluation=eval_record, image_url=storage_url, local_path=object_key,
                    category=img["category"], is_cleaned=True
                )
            else:
                await sync_to_async(property_image_cls.objects.create)(
                    evaluation=eval_record, image_url=img["url"], local_path=None,
                    category=img["category"], is_cleaned=True
                )
        except Exception as img_err:
            logging.exception(f"Failed to upload image to MinIO for {img['url']}: {img_err}")
            try:
                await sync_to_async(property_image_cls.objects.create)(
                    evaluation=eval_record, image_url=img["url"], local_path=None,
                    category=img["category"], is_cleaned=True
                )
            except Exception:
                pass

    async def _dispatch_slack_top1_alert(self, item, eval_record, company, property_type, asking_price, price_stage2, final_score, t_score, pop_count, is_investment):
        from package.utils.slack import send_slack_message, verify_url_active
        if not await verify_url_active(item.pageUrl):
            logging.warning(f"⚠️ [SLACK SKIPPED] Slack notification skipped for {item.propertyName} due to inactive URL: {item.pageUrl}")
            return

        company_names = {
            "mitsui": "三井のリハウス", "sumifu": "住友不動産販売", "tokyu": "東急リバブル", "nomura": "野村の仲介+",
            "misawa": "ミサワホーム不動産", "athome": "アットホーム", "homes": "LIFULL HOME'S", "smtrc": "三井住友トラスト不動産",
            "sumai1": "三菱UFJ不動産販売", "mizuho": "みずほ不動産販売", "odakyu": "小田急不動産", "afr": "旭化成不動産レジデンス",
            "sekisui": "積水ハウス", "daiwa": "大和ハウス", "totate": "東京建物", "seibu": "西武不動産",
            "keikyu": "京急不動産", "sotetsu": "相鉄不動産販売", "keisei": "京成不動産", "daikyo": "大京穴吹不動産",
            "rearie": "パナソニック ホームズ不動産", "heim": "セキスイハイム不動産", "sumirin": "住友林業ホームサービス", "keio": "京王不動産",
            "ohkuraya": "オークラヤ住宅", "mec": "三菱地所ハウスネット", "polus": "ポラス（ポラスネット）",
            "century21": "センチュリー21", "fukuya": "福屋不動産販売",
        }
        type_names = {"mansion": "中古マンション", "kodate": "戸建て", "tochi": "土地", "investment": "投資用物件"}
        plot_shape_labels = {
            "regular": "整形地 (良好)", "irregular": "不整形地/変形地 (建物の再建築効率低下の懸念あり)",
            "flagpole": "旗竿地/敷延 (再建築・アクセス制限の懸念あり)", "unknown": "判定不能"
        }

        company_name = company_names.get(company, company)
        type_name = type_names.get(property_type, property_type)
        asking_price_man = int(asking_price) if asking_price > 0 else 0
        plot_shape_label = plot_shape_labels.get(eval_record.plot_shape_type, "判定不能")

        if is_investment:
            msg = (
                f"🏆 [TOP 1% ALERT] 上位1%のお宝物件を検出しました！\n"
                f"物件種別: {type_name} ({company_name})\n"
                f"物件名: {item.propertyName}\n"
                f"価格: {asking_price_man}万円 (理論価格: {price_stage2}万円, 積算価格: {eval_record.estimated_sekisan_price}万円)\n"
                f"キャッシュフロー: {eval_record.cash_flow}万円/年, DSCR: {float(eval_record.dscr):.2f}\n"
                f"偏差値: {t_score:.1f} (スコア: {final_score:.1f}, 母集団: {pop_count}件)\n"
                f"土地の形状: {plot_shape_label}\n"
                f"  詳細: {eval_record.plot_shape_description or '画像なし/記述なし'}\n"
                f"建物メンテナンス状態: {eval_record.maintenance_score or 'N/A'} / 5.0\n"
                f"  評価: {eval_record.maintenance_comment or '画像なし/記述なし'}\n"
                f"URL: {item.pageUrl}"
            )
        else:
            msg = (
                f"🏆 [TOP 1% ALERT] 上位1%のお宝物件を検出しました！\n"
                f"物件種別: {type_name} ({company_name})\n"
                f"物件名: {item.propertyName}\n"
                f"価格: {asking_price_man}万円 (理論価格: {price_stage2}万円, 投資スコア: {final_score:.1f})\n"
                f"偏差値: {t_score:.1f} (母集団: {pop_count}件)\n"
                f"土地の形状: {plot_shape_label}\n"
                f"  詳細: {eval_record.plot_shape_description or '画像なし/記述なし'}\n"
                f"建物メンテナンス状態: {eval_record.maintenance_score or 'N/A'} / 5.0\n"
                f"  評価: {eval_record.maintenance_comment or '画像なし/記述なし'}\n"
                f"URL: {item.pageUrl}"
            )

        logging.info(msg)
        alert_channels = {
            "mansion": os.getenv("SLACK_RECOMMEND_MANSION", "C0BJ87V7BM0"),
            "kodate": os.getenv("SLACK_RECOMMEND_KODATE", "C0BJ87VEV0S"),
            "tochi": os.getenv("SLACK_RECOMMEND_TOCHI", "C0BJA5D1GMP"),
            "invest_apartment": os.getenv("SLACK_RECOMMEND_INVEST_APARTMENT", "C0BJBUMSYGL"),
            "apartment": os.getenv("SLACK_RECOMMEND_INVEST_APARTMENT", "C0BJBUMSYGL"),
            "invest_kodate": os.getenv("SLACK_RECOMMEND_INVEST_KODATE", "C0BJ20EMQ67"),
        }
        alert_channel = alert_channels.get(property_type, os.getenv("SLACK_CHANNEL_ID"))
        if alert_channel and await send_slack_message(msg, channel=alert_channel):
            eval_record.is_slack_notified = True
            await sync_to_async(eval_record.save)()
        elif not alert_channel:
            logging.error("Slack alert_channel is not defined.")
        else:
            logging.error(f"❌ [SLACK ERROR] Failed to send Slack alert for {item.propertyName} ({item.pageUrl})")

    async def _resolve_stage2_analysis_inputs(
        self,
        item,
        eval_record,
        property_type: str,
        cleaned_images: list,
        check_api_budget_cap,
        analyze_property_images_with_gemini,
    ) -> dict | None:
        if property_type == "tochi":
            logger.info("ML: Skipping paid Gemini image analysis for land property %s (deterministic Stage 2).", item.propertyName)
            return {
                "interior_score": 3.0,
                "layout_score": 3.0,
                "plot_shape_type": eval_record.plot_shape_type or "unknown",
                "plot_shape_description": eval_record.plot_shape_description or "",
                "maintenance_score": eval_record.maintenance_score,
                "maintenance_comment": eval_record.maintenance_comment or "",
                "_deterministic_skip_image_ai": True,
            }

        if not cleaned_images:
            logger.info("ML: No valid property images found for %s.", item.propertyName)
            return None

        if not await sync_to_async(check_api_budget_cap)():
            eval_record.analysis_status = "skipped_by_budget"
            await sync_to_async(eval_record.save)()
            logger.warning("ML: Skipped Gemini analysis for %s due to daily budget cap.", item.propertyName)
            return None

        logger.info("ML: Executing Gemini image analysis for %s...", item.propertyName)
        eval_record.analysis_status = "processing"
        await sync_to_async(eval_record.save)()
        return await sync_to_async(analyze_property_images_with_gemini)(cleaned_images)

    @staticmethod
    def _apply_inline_stage2_analysis_result(eval_record, analysis_res: dict, timezone_mod) -> None:
        if analysis_res.get("_deterministic_skip_image_ai"):
            if getattr(eval_record, "analysis_status", None) != "completed":
                eval_record.analysis_status = "pending"
            eval_record.analyzed_at = timezone_mod.now()
            return
        eval_record.apply_image_analysis(analysis_res)
        eval_record.interior_score = analysis_res["interior_score"]
        eval_record.layout_score = analysis_res["layout_score"]
        eval_record.analysis_status = "completed"
        eval_record.analyzed_at = timezone_mod.now()

    async def _run_stage2_and_notify(
        self, item, eval_record, company, property_type, asking_price, timezone,
        extract_images_from_soup, clean_images, check_api_budget_cap,
        analyze_property_images_with_gemini, predict_second_stage, property_image_cls
    ):
        soup = getattr(item, "_soup", None)
        raw_images = extract_images_from_soup(soup, item.pageUrl) if soup else []
        cleaned_images = clean_images(raw_images)

        analysis_res = await self._resolve_stage2_analysis_inputs(
            item, eval_record, property_type, cleaned_images,
            check_api_budget_cap, analyze_property_images_with_gemini,
        )
        if analysis_res is None:
            return

        interior_score = analysis_res['interior_score']
        layout_score = analysis_res['layout_score']
        item._image_analysis = analysis_res

        price_stage2 = await sync_to_async(predict_second_stage)(item, interior_score, layout_score)
        ratio = (price_stage2 / asking_price) if asking_price > 0 else 0.0
        investment_score = min(100.0, max(0.0, ratio * 50.0))

        eval_record.second_stage_predicted_price = _positive_stage2_price_or_none(price_stage2)
        eval_record.investment_score = investment_score
        self._apply_inline_stage2_analysis_result(eval_record, analysis_res, timezone)

        dcf_stage2 = await sync_to_async(self._compute_inline_dcf_defaults)(
            item, property_type, float(interior_score or 3.0), float(layout_score or 3.0)
        )
        for field_name, field_val in dcf_stage2.items():
            setattr(eval_record, field_name, field_val)

        if PropertyTypeDetector.is_investment(property_type):
            from package.ml.investment_evaluator import evaluate_investment_property
            eval_record = await sync_to_async(evaluate_investment_property)(item, eval_record)

        await sync_to_async(eval_record.save)()

        final_score = eval_record.total_investment_score if PropertyTypeDetector.is_investment(property_type) else eval_record.investment_score
        logging.info(f"ML: Stage 2 prediction for {item.propertyName}: {price_stage2}万円 (Interior: {interior_score}, Layout: {layout_score}, Score: {final_score or 0.0:.1f})")

        for idx, img in enumerate(cleaned_images):
            await self._upload_single_property_image(eval_record, property_type, idx, img, property_image_cls)

        is_investment = "investment" in property_type
        mean, stddev, pop_count = await sync_to_async(get_score_statistics)(is_investment)
        t_score = calculate_t_score(final_score, mean, stddev) if final_score else 0.0

        logging.info(
            f"T-score: {t_score:.1f} (raw={final_score or 0.0:.1f}, "
            f"μ={mean:.1f}, σ={stddev:.1f}, N={pop_count}, threshold={T_SCORE_THRESHOLD})"
        )

        if t_score >= T_SCORE_THRESHOLD and not eval_record.is_slack_notified:
            await self._dispatch_slack_top1_alert(item, eval_record, company, property_type, asking_price, price_stage2, final_score, t_score, pop_count, is_investment)

    async def _perform_inline_ml_evaluation(self, item):
        try:
            from django.utils import timezone

            from package.ml.predict import predict_first_stage, predict_second_stage
            from package.models.evaluation import PropertyEvaluation, PropertyImage
            from package.utils.image_handler import (
                analyze_property_images_with_gemini,
                check_api_budget_cap,
                clean_images,
                extract_images_from_soup,
            )

            company = self._detect_company_name(item)
            property_type = PropertyTypeDetector.detect_from_object(item)

            def get_existing_eval():
                return UrlMatcher.find_match_in_queryset(
                    PropertyEvaluation.objects.order_by("-id"),
                    "property_url",
                    item.pageUrl,
                )
            existing_eval = await sync_to_async(get_existing_eval)()

            price_stage1 = None
            is_passed = False
            eval_record = None
            asking_price = (float(item.price) / 10000.0) if item.price else 0.0

            if existing_eval and existing_eval.first_stage_predicted_price is not None:
                if _has_valid_stage2_prediction(existing_eval) or not existing_eval.is_first_stage_passed:
                    logging.info(f"ML: Skipping already fully evaluated property: {item.pageUrl}")
                    return item
                price_stage1 = float(existing_eval.first_stage_predicted_price)
                is_passed = existing_eval.is_first_stage_passed
                eval_record = existing_eval
                logging.info(f"ML: Reusing Stage 1 result for incomplete Stage 2: {item.pageUrl} ({price_stage1}万円)")

            if price_stage1 is None:
                eval_record, price_stage1, is_passed = await self._run_stage1_eval(
                    item, company, property_type, asking_price, PropertyEvaluation, predict_first_stage
                )

            eval_record = require_eval_record(eval_record, item.pageUrl)
            await self._run_dedup_and_investment(item, eval_record, property_type)

            logging.info(f"ML: Stage 1 predicted for {item.propertyName} ({item.pageUrl}) = {price_stage1}万円 (Asking: {asking_price}万円, Passed: {is_passed})")

            if is_passed:
                await self._run_stage2_and_notify(
                    item, eval_record, company, property_type, asking_price, timezone,
                    extract_images_from_soup, clean_images, check_api_budget_cap,
                    analyze_property_images_with_gemini, predict_second_stage, PropertyImage
                )
        except Exception:
            logger.exception("ML/Image screening error for %s", item.pageUrl)

    async def _save_with_db_recovery(self, item):
        try:
            await self._save_property_and_price_history(item)
        except OperationalError as db_err:
            from django.db import connection as dj_connection
            from package.api.differential import _recover_db_connection

            if not await sync_to_async(_recover_db_connection)(dj_connection, db_err):
                raise
            await self._save_property_and_price_history(item)

    async def _cache_property_image_urls(self, item):
        """全サイト共通: 詳細 HTML の soup から画像 URL 配列のみを軽量保存する (Issue #2809)。"""
        soup = getattr(item, "_soup", None)
        page_url = getattr(item, "pageUrl", "") or ""
        if soup is None or not page_url:
            return
        try:
            from package.utils.image_source_cache import (
                extract_clean_image_candidates,
                save_property_image_source,
            )

            parser = getattr(self, "parser", None)
            if parser is None:
                try:
                    from package.utils.url_router import UrlRouter

                    parser = UrlRouter.create_parser(page_url)
                except Exception:  # noqa: BLE001
                    parser = None
            candidates = extract_clean_image_candidates(soup, page_url, parser=parser)
            if not candidates:
                return
            company = self._detect_company_name(item)
            property_type = PropertyTypeDetector.detect_from_object(item)
            await sync_to_async(save_property_image_source)(
                page_url=page_url,
                company=company,
                property_type=property_type,
                images=candidates,
            )
        except Exception as cache_err:  # noqa: BLE001
            logger.debug("PropertyImageSource cache skipped for %s: %s", page_url, cache_err)

    async def _handle_saved_property(self, item):
        try:
            await self._save_with_db_recovery(item)
            await self._cache_property_image_urls(item)
            if os.getenv("ENABLE_INLINE_ML_EVALUATION", "false").lower() in ("true", "1"):
                await self._perform_inline_ml_evaluation(item)
            self._check_crawler_limit()
        except OperationalError as e:
            if AdaptiveConcurrencyController.is_db_overload_error(e):
                AdaptiveConcurrencyController.record_db_overload(f"TreatPageSave: {e}")
            logger.exception("Failed to save item (Single) for URL: %s", item.pageUrl)
            return
        except Exception:
            logger.exception("Failed to save item (Single) for URL: %s", item.pageUrl)
            return
        try:
            await asyncio.to_thread(CrawlerReporter.success, self.url, item.__class__.__name__)
        except RuntimeError:
            CrawlerReporter.success(self.url, item.__class__.__name__)

    def _find_existing_evaluation(self):
        normalized_url = UrlMatcher.normalize(self.url)
        return (
            PropertyEvaluation.objects.filter(property_url=self.url).first()
            or PropertyEvaluation.objects.filter(property_url=normalized_url).first()
            or UrlMatcher.find_match_in_queryset(PropertyEvaluation.objects, "property_url", self.url)
        )

    def _resolve_delisted_prop_id(self) -> int | None:
        if not (hasattr(self, "parser") and self.parser):
            return None
        try:
            entity = self.parser.createEntity()
            matched = UrlMatcher.find_match_in_queryset(entity.__class__.objects, "pageUrl", self.url)
            return getattr(matched, "id", None) if matched else None
        except Exception as match_err:  # noqa: BLE001
            logger.debug("Could not link prop_id for delisted property %s: %s", self.url, match_err)
            return None

    def _sync_persist_delisted(self):
        now_utc = datetime.datetime.now(datetime.UTC)
        eval_rec = self._find_existing_evaluation()
        if eval_rec:
            eval_rec.is_published = False
            eval_rec.delisted_at = now_utc
            eval_rec.needs_parser_fix = bool(eval_rec.needs_parser_fix)
            eval_rec.needs_recrawl = False
            update_fields = ["is_published", "delisted_at", "needs_parser_fix", "needs_recrawl"]
            if not eval_rec.needs_parser_fix:
                eval_rec.heal_status = "healthy"
                update_fields.append("heal_status")
            eval_rec.save(update_fields=update_fields)
            logger.info("[Lifecycle] Marked existing PropertyEvaluation as delisted: %s", self.url)
            return

        company = self._resolve_target_company() or "unknown"
        property_type = (
            getattr(self.parser, "property_type", None)
            or PropertyTypeDetector.detect(url=self.url)
            or "unknown"
        )
        prop_id = self._resolve_delisted_prop_id() or 0
        PropertyEvaluation.objects.create(
            property_url=self.url,
            company=company,
            property_type=property_type,
            property_id=prop_id,
            is_published=False,
            delisted_at=now_utc,
            needs_recrawl=False,
            heal_status="healthy",
            analysis_status="skipped_by_budget",
        )
        logger.info("[Lifecycle] Created new PropertyEvaluation as delisted: %s (prop_id=%s)", self.url, prop_id)

    def _sync_persist_parser_failure(self, err_msg: str):
        from package.utils.git_version import get_current_git_sha

        cur_sha = get_current_git_sha()
        eval_rec = self._find_existing_evaluation()
        if eval_rec:
            eval_rec.needs_parser_fix = True
            eval_rec.needs_recrawl = True
            eval_rec.heal_status = "detected"
            eval_rec.failed_git_sha = cur_sha
            eval_rec.data_quality_issue = str(err_msg)[:500]
            eval_rec.first_stage_predicted_price = None
            eval_rec.second_stage_predicted_price = None
            eval_rec.dcf_theoretical_price = None
            eval_rec.is_first_stage_passed = False
            # 既存の公開ステータスを維持（既に掲載終了となっているものを誤って復活させない）
            eval_rec.save(
                update_fields=[
                    "needs_parser_fix",
                    "needs_recrawl",
                    "heal_status",
                    "failed_git_sha",
                    "data_quality_issue",
                    "first_stage_predicted_price",
                    "second_stage_predicted_price",
                    "dcf_theoretical_price",
                    "is_first_stage_passed",
                ]
            )
            logger.info("[Lifecycle] Tagged PropertyEvaluation with needs_parser_fix: %s (is_published=%s)", self.url, eval_rec.is_published)
            return

        company = self._resolve_target_company() or "unknown"
        property_type = (
            getattr(self.parser, "property_type", None)
            or PropertyTypeDetector.detect(url=self.url)
            or "unknown"
        )
        prop_id = self._resolve_delisted_prop_id() or 0
        PropertyEvaluation.objects.create(
            property_url=self.url,
            company=company,
            property_type=property_type,
            property_id=prop_id,
            is_published=True,
            needs_parser_fix=True,
            needs_recrawl=True,
            heal_status="detected",
            failed_git_sha=cur_sha,
            data_quality_issue=str(err_msg)[:500],
            analysis_status="skipped_by_budget",
        )
        logger.info("[Lifecycle] Created new PropertyEvaluation with needs_parser_fix: %s", self.url)

    async def _handle_parser_failure(self, error):
        self._touch_watchdog_progress()
        logger.warning("Handling parser failure for URL %s: %s", self.url, error)
        try:
            await sync_to_async(self._sync_persist_parser_failure)(str(error))
        except Exception as e:
            logger.warning("Failed to persist parser failure for %s: %s", self.url, e)

    async def _handle_skipped_property(self):
        self._touch_watchdog_progress()
        logger.info("Skipped property processing (Listing Ended) for URL: %s", self.url)
        try:
            await sync_to_async(self._sync_persist_delisted)()
        except OperationalError as le_err:
            if AdaptiveConcurrencyController.is_db_overload_error(le_err):
                AdaptiveConcurrencyController.record_db_overload(f"TreatPageDelisted: {le_err}")
            logger.warning("Failed to mark PropertyEvaluation as delisted for %s: %s", self.url, le_err)
        except (DatabaseError, AttributeError, ValueError) as le_err:
            logger.warning("Failed to mark PropertyEvaluation as delisted for %s: %s", self.url, le_err)

    async def _treatPage(self, _session, *arg):
        fetch_res = await self._fetch_detail_item()
        item = fetch_res[0] if len(fetch_res) > 0 else None
        is_delisted = fetch_res[1] if len(fetch_res) > 1 else False
        parser_err = fetch_res[2] if len(fetch_res) > 2 else None

        if item is not None:
            await self._handle_saved_property(item)
        elif is_delisted:
            await self._handle_skipped_property()
        elif parser_err is not None:
            await self._handle_parser_failure(parser_err)
        else:
            try:
                await asyncio.to_thread(CrawlerReporter.failure, self.url, self.parser.createEntity().__class__.__name__, "Item is None")
            except RuntimeError:
                CrawlerReporter.failure(self.url, self.parser.createEntity().__class__.__name__, "Item is None")

        return item


    def _getTreatPageArg(self):
        return

    async def _callApi(self, url_list):
        return

    async def _save_error_html_by_url(self, url, model_name, reason="Live Fetch Failure/Parsing Error", raw_html=None):
        """Save HTML of failed property for debugging when we only have the URL"""
        try:
            await asyncio.to_thread(_sync_save_error_html_by_url, url, model_name, reason, raw_html)
        except RuntimeError:
            # Event loop / default executor is shut down; dispatch via dedicated background thread
            threading.Thread(
                target=_sync_save_error_html_by_url,
                args=(url, model_name, reason, raw_html),
                daemon=True,
            ).start()
        except Exception:
            logger.exception("Failed to save error HTML by URL")

    def _save_error_html_record(self, item, invalid_fields=None):
        """Save HTML of failed property for debugging"""
        try:
            url = getattr(item, 'pageUrl', '')
            if url:
                model_name = item.__class__.__name__
                prop_name = getattr(item, 'propertyName', 'UNKNOWN')
                reason = f"Property Name: {prop_name}"
                if invalid_fields:
                    reason += f" | Invalid fields: {', '.join(invalid_fields)}"
                _sync_save_error_html_by_url(url, model_name, reason)
        except Exception:
            logging.exception("Failed to save error HTML")

    def _save_item_record(self, item):
        try:
            item.full_clean()
            logging.info("Attempting to save item (Batch): %s (%s)", item.propertyName, item.pageUrl)
            item.save(False, False, None, None)
            logging.info("Successfully saved item (Batch): %s:%s", item.propertyName, item.pageUrl)
            return True
        except ValidationError as ve:
            msg = f"Validation failed for property: {getattr(item, 'pageUrl', 'UNKNOWN_URL')}\n"
            msg += f"Property name: {getattr(item, 'propertyName', 'UNKNOWN')}\n"
            missing_fields = [
                f"{field} (value: {getattr(item, field, 'N/A')}): {', '.join(errors)}"
                for field, errors in ve.message_dict.items()
            ]
            msg += f"Missing/invalid fields: {'; '.join(missing_fields)}"
            logging.warning(msg)
            logging.warning("Skipping save for this property due to validation errors.")
            self._save_error_html_record(item, sorted(ve.message_dict))
        except Exception as e:
            err_str = str(e).lower()
            if "duplicate entry" in err_str or "1062" in err_str:
                from django.utils import timezone as dj_timezone

                current_time = dj_timezone.now()
                current_day = current_time.date()
                if self._handle_duplicate_entry_fallback(item, type(item), current_day, current_time):
                    logger.info(
                        "Recovered duplicate entry via fallback update (Batch): %s",
                        getattr(item, "pageUrl", "UNKNOWN"),
                    )
                    return True
            raise

    def _save_item_with_retry(self, item, max_retries: int = 3):
        for attempt in range(max_retries):
            try:
                if self._save_item_record(item):
                    self._tag_integrity_sync(item)
                close_old_connections()
                return
            except OperationalError as e:
                if AdaptiveConcurrencyController.is_db_overload_error(e):
                    AdaptiveConcurrencyController.record_db_overload(f"OperationalError: {e}")
                if attempt < max_retries - 1:
                    logging.warning("Database error (attempt %d/%d): %s. Retrying in 5 seconds...", attempt + 1, max_retries, e)
                    close_old_connections()
                    from time import sleep
                    sleep(5)
                else:
                    logging.exception("Max retries reached. Failed to save %s", getattr(item, 'pageUrl', 'UNKNOWN'))
                    raise
            except Exception:
                logging.exception("save error %s:%s", getattr(item, 'propertyName', 'UNKNOWN'), getattr(item, 'pageUrl', 'UNKNOWN_URL'))
                raise

    def _afterRunProc(self, run_result):
        logging.debug("start afterRunProc")
        try:
            # Items are already persisted in _treatPage -> _handle_saved_property.
            _ = run_result
        finally:
            close_old_connections()
            logging.debug("finished afterRunProc")
