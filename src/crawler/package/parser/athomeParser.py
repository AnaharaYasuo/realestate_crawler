from __future__ import annotations

from typing import Any
from bs4 import BeautifulSoup
from package.parser.baseParser import InvestmentParserBase, KodateParserBase, MansionParserBase, ParserBase, TochiParserBase, ListingEndedException, ServerBusyException, SkipPropertyException
from package.models.athome import AthomeMansion, AthomeKodate, AthomeInvestmentApartment, AthomeTochi
from package.utils.selector_loader import SelectorLoader
from package.utils.data_validator import PropertyDataValidator
from package.utils import converter
from package.api.differential import ListItem
from decimal import Decimal
import asyncio
import atexit
import math
import os
import secrets
import logging
import re
import threading
import urllib.parse

logger = logging.getLogger(__name__)

HTML_PARSER = "html.parser"
LABEL_KAIDATE_KAI = "階建 / 階"

PATH_LIST = "/list/"
PATH_CITY = "/city/"
PATH_TOUSHI = "/toushi/"

ATHOME_NAV_KEYWORDS = (PATH_LIST, "-city", PATH_CITY, "/map/", "/line/", "/rosen_map/", "/buyall/")
ATHOME_LIST_KEYWORDS = ("tokyo", "saitama", "kanagawa", "chiba", "aichi", "-city", PATH_CITY, PATH_LIST, "toushi", "chuko", "buy_other")
_ATHOME_DIRECTION_RE = r'(北東|北西|南東|南西|北|南|東|西)'
_ATHOME_WIDTH_RE = r'(?:幅員|幅|道路|前面)\s*(?:約\s*)?(\d+(?:\.\d+)?)\s*[m米]?'
_ATHOME_DIR_WIDTH_RE = (
    r'(?:北東|北西|南東|南西|北|南|東|西)\s*(?:約\s*)?(\d+(?:\.\d+)?)\s*[m米]'
)
_ATHOME_MAGUCHI_RE = r'(\d+(?:\.\d+)?)\s*[m米]?'
_ATHOME_MAGUCHI_IN_SETSUDOU_RE = (
    r'(?:間口|接面|接す|接道)\s*[：:]?\s*(?:約\s*)?(\d+(?:\.\d+)?)\s*[m米]?'
)
_ATHOME_ROAD_TYPE_RE = r'(公道|私道)'
_ATHOME_ROAD_STRUCT_RE = r'(角地|二方|三方|四方|敷延|袋小路|中間地|両面道路)'
PATH_BUY_OTHER = "/buy_other/"
PATH_TOCHI = "/tochi/"
PATH_BLDG = "/bldg/"
_ATHOME_CHALLENGE_MARKERS = ("認証にご協力ください", "認証中", "Click to verify", "パズル認証", "Just a moment...")
_ATHOME_PLAYWRIGHT_ARGS = [
    '--disable-blink-features=AutomationControlled',
    '--no-sandbox',
    '--disable-setuid-sandbox',
    '--disable-dev-shm-usage',
    '--disable-gpu',
    '--disable-infobars',
    '--window-position=0,0',
    '--ignore-certificate-errors',
    '--user-agent=Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
    '(KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36',
]
_ATHOME_STEALTH_INIT = """
    Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
    Object.defineProperty(navigator, 'languages', { get: () => ['ja-JP', 'ja', 'en-US', 'en'] });
    Object.defineProperty(navigator, 'plugins', { get: () => [1, 2, 3, 4, 5] });
    window.chrome = { runtime: {} };
"""
_ATHOME_CONTENT_READY_JS = """() => {
    const text = document.body ? document.body.innerText : '';
    if (text.includes('認証中') || text.includes('認証にご協力')) {
        return false;
    }
    const hrefs = Array.from(document.querySelectorAll('a[href]'))
        .map(a => a.getAttribute('href') || '');
    const hasDetail = hrefs.some(h =>
        /\\/(mansion|kodate|tochi|buy_other)\\/.*?\\d{6,}/.test(h)
        || h.includes('bkdetail')
    );
    const hasPriceTable = text.includes('価格')
        && !!document.querySelector('#detailTitleArea, table');
    return hasDetail || hasPriceTable;
}"""
_ATHOME_LIST_SELECTOR = (
    "a[href*='bklist'], a[href*='bkdetail'], "
    "a[href*='tokyo'], .item-list, .building-list, "
    "#detailTitleArea"
)


class AthomeParser(ParserBase):

    def _get_specs(self, response):
        return self._get_specs_table(response)

    @staticmethod
    def _extract_line_station(line: str):
        if "/" in line:
            parts = line.split("/", 1)
            left = parts[0].strip()
            right = parts[1].strip()
            if "駅" in right:
                station_name = right.split("駅", 1)[0].split()[-1].strip()
                if left and station_name:
                    return left, station_name
        parts = line.split()
        if len(parts) >= 2 and "駅" in parts[1]:
            station_name = parts[1].split("駅", 1)[0].strip()
            if station_name:
                return parts[0].strip(), station_name
        return None, None

    @staticmethod
    def _extract_walk_minutes(text: str):
        cleaned = text.replace("約", "")
        m_m = re.search(r"(?:徒歩|停歩|歩)\s*(\d{1,6})\s*(?:[～~〜\-ー－]\s*\d{1,6}\s*)?[ｍm]", cleaned)
        if m_m:
            return (int(m_m.group(1)) + 79) // 80
        m_w = re.search(r"(?:徒歩|停歩|歩)\s*(\d{1,3})\s*(?:[～~〜\-ー－]\s*\d{1,3}\s*)?分", cleaned)
        return int(m_w.group(1)) if m_w else None

    @classmethod
    def _apply_walk_minutes_to_item(cls, item, line: str, idx: int) -> None:
        w_val = cls._extract_walk_minutes(line)
        if w_val is not None:
            if getattr(item, f"railwayWalkMinute{idx}", None) in (None, 0):
                setattr(item, f"railwayWalkMinute{idx}", w_val)
            if not getattr(item, f"railwayWalkMinute{idx}Str", None):
                setattr(item, f"railwayWalkMinute{idx}Str", f"{w_val}分")

    @classmethod
    def _apply_bus_minutes_to_item(cls, item, line: str, idx: int) -> None:
        cleaned = line.replace("約", "")
        m_bus = re.search(
            r"バス(?:乗車)?[】\(（]?\s*(\d{1,3})(?:\s*[～~〜\-ー－]\s*\d{1,3})?\s*分",
            cleaned,
        )
        if m_bus:
            b_val = int(m_bus.group(1))
            if getattr(item, f"busWalkMinute{idx}", None) in (None, 0):
                setattr(item, f"busWalkMinute{idx}", b_val)
            if not getattr(item, f"busWalkMinute{idx}Str", None):
                setattr(item, f"busWalkMinute{idx}Str", f"{b_val}分")
            if hasattr(item, f"busUse{idx}"):
                setattr(item, f"busUse{idx}", 1)
        # バス停名の抽出
        stop = cls._extract_bus_stop_from_text(line)
        if stop and hasattr(item, f"busStation{idx}") and not getattr(item, f"busStation{idx}", None):
            setattr(item, f"busStation{idx}", stop)

    @classmethod
    def _apply_single_access_line(cls, item, line: str, idx: int) -> None:
        r_name, s_name = cls._extract_line_station(line)
        if r_name and not getattr(item, f"railway{idx}", None):
            setattr(item, f"railway{idx}", r_name)
        if s_name and not getattr(item, f"station{idx}", None):
            setattr(item, f"station{idx}", s_name)

        cls._apply_walk_minutes_to_item(item, line, idx)
        cls._apply_bus_minutes_to_item(item, line, idx)

    @classmethod
    def _apply_athome_access_minutes(cls, item, traffic_str: str) -> None:
        """アットホームの交通文字列から徒歩・バス分数を安全に個別補完"""
        if not traffic_str:
            return
        lines = [l.strip() for l in re.split(r"[\r\n]+|\s{2,}", traffic_str) if l.strip()]
        if not lines:
            lines = [traffic_str.strip()]

        for idx, line in enumerate(lines[:5], start=1):
            cls._apply_single_access_line(item, line, idx)

        # 第1路線フォールバック
        if hasattr(item, "railwayWalkMinute1") and getattr(item, "railwayWalkMinute1", None) in (None, 0):
            first_w = cls._extract_walk_minutes(traffic_str)
            if first_w is not None:
                item.railwayWalkMinute1 = first_w
                if hasattr(item, "railwayWalkMinute1Str") and not getattr(item, "railwayWalkMinute1Str", None):
                    item.railwayWalkMinute1Str = f"{first_w}分"

    def _parseCurrentStatus(self, response, specs=None):
        specs = specs or self._get_specs(response)
        return specs.get("現況", "") or specs.get("現況状況", "")

    def _parseRights(self, response, specs=None):
        specs = specs or self._get_specs(response)
        return specs.get("権利", "") or specs.get("土地権利", "")

    def _parseKouzou(self, response, specs=None):
        specs = specs or self._get_specs(response)
        return specs.get("構造", "") or specs.get("建物構造", "")

    def _parsePropertyName(self, response, specs=None):
        return super()._parsePropertyName(response, specs)

    @staticmethod
    def _extract_toho_jikan_from_embedded_json(response) -> str | None:
        html_str = str(response)
        match = re.search(r'"accessInfo"\s*:\s*\[\s*\{[^}]*"tohoJikan"\s*:\s*"(\d+分)"', html_str)
        if not match:
            match = re.search(r'\\"accessInfo\\"\s*:\s*\[\s*\{[^}]*\\"tohoJikan\\"\s*:\s*\\"(\d+分)\\"', html_str)
        return match.group(1) if match else None

    def _parseTransport1(self, response, specs=None):
        transport = super()._parseTransport1(response, specs)
        if transport and not re.search(r"(徒歩|バス|分|時間|km|m\b)", transport):
            toho_jikan = self._extract_toho_jikan_from_embedded_json(response)
            if toho_jikan:
                return f"{transport} 徒歩{toho_jikan}"
        return transport

    BASE_URL = 'https://www.athome.co.jp'
    property_type = ''  # Default for type checker

    def __init__(self, params=None):
        super().__init__()
        self.selectors = SelectorLoader.load('athome', self.property_type or 'mansion')

    def getCharset(self):
        return "utf-8"

    async def _humanMouseMove(self, page, start_x, start_y, end_x, end_y):
        """Move a Playwright mouse between two points along a randomized path."""
        prng = secrets.SystemRandom()
        
        # 3次ベジエ曲線の制御点をランダムに生成
        control_x1 = start_x + (end_x - start_x) * prng.uniform(0.1, 0.4) + prng.randint(-50, 50)  # NOSONAR
        control_y1 = start_y + (end_y - start_y) * prng.uniform(0.1, 0.4) + prng.randint(-50, 50)  # NOSONAR
        control_x2 = start_x + (end_x - start_x) * prng.uniform(0.6, 0.9) + prng.randint(-50, 50)  # NOSONAR
        control_y2 = start_y + (end_y - start_y) * prng.uniform(0.6, 0.9) + prng.randint(-50, 50)  # NOSONAR
        
        # 移動ステップ数をランダムに決定 (15〜35ステップ)
        steps = prng.randint(15, 35)  # NOSONAR
        
        for i in range(steps + 1):
            t = i / steps
            # 3次ベジエ曲線公式
            x = (1-t)**3 * start_x + 3*(1-t)**2 * t * control_x1 + 3*(1-t) * t**2 * control_x2 + t**3 * end_x
            y = (1-t)**3 * start_y + 3*(1-t)**2 * t * control_y1 + 3*(1-t) * t**2 * control_y2 + t**3 * end_y
            
            # 手ブレをシミュレート
            if i < steps:
                x += prng.uniform(-1.5, 1.5)  # NOSONAR
                y += prng.uniform(-1.5, 1.5)  # NOSONAR
                
            # イージング（開始と終了はゆっくり、中間は速く）をシミュレートするディレイ
            ease_factor = math.sin(t * math.pi)  # 0 -> 1 -> 0
            delay = 0.005 + (1.0 - ease_factor) * 0.02 + prng.uniform(0.001, 0.005)  # NOSONAR
            
            await page.mouse.move(int(x), int(y))
            await asyncio.sleep(delay)

    async def _athome_scroll_midpage(self, page) -> None:
        for _ in range(2):
            try:
                await page.evaluate(
                    "window.scrollTo(0, document.body.scrollHeight / 2)"
                )
                break
            except Exception as scroll_err:
                logger.debug("Athome scroll retry: %s", scroll_err)
                await page.wait_for_timeout(400)

    async def _athome_wait_content_ready(self, page) -> None:
        try:
            await page.wait_for_function(_ATHOME_CONTENT_READY_JS, timeout=3500)
        except Exception as wait_err:
            logger.debug("Athome content-ready wait skipped: %s", wait_err)
            try:
                await page.wait_for_selector(_ATHOME_LIST_SELECTOR, timeout=2500)
            except Exception as sel_err:
                logger.debug("Athome list selector wait skipped: %s", sel_err)

    async def _athome_settle_page(self, page, url: str) -> None:
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=12000)
            # Athome often issues a follow-up navigation; wait for it to settle.
            try:
                await page.wait_for_load_state("networkidle", timeout=1500)
            except Exception as idle_err:
                logger.debug("Athome networkidle wait skipped: %s", idle_err)
            await page.wait_for_timeout(300)
            await self._athome_scroll_midpage(page)
            await page.wait_for_timeout(300)
            await self._athome_wait_content_ready(page)
        except Exception as goto_err:
            logger.warning("Playwright goto warning for %s: %s", url, goto_err)

    async def _athome_reload_if_challenge(self, page, url: str, content_str: str) -> str:
        if not any(m in content_str for m in _ATHOME_CHALLENGE_MARKERS):
            return content_str
        logger.info("Retrying page load for challenge screen at %s...", url)
        try:
            await page.reload(wait_until="domcontentloaded", timeout=10000)
            try:
                await page.wait_for_load_state("networkidle", timeout=2000)
            except Exception as idle_err:
                logger.debug("Athome reload networkidle skipped: %s", idle_err)
            await page.wait_for_timeout(800)
            return await page.content()
        except Exception as reload_err:
            logger.warning("Playwright reload warning for %s: %s", url, reload_err)
            return content_str

    _ATHOME_BLOCKED_RESOURCE_TYPES = frozenset({"image", "media", "font", "stylesheet"})
    _ATHOME_MEM_CRITICAL_MB_DEFAULT = 768.0
    _ATHOME_MEM_SEVERE_MB_DEFAULT = 1536.0
    _ATHOME_MEM_POLL_INTERVAL_SEC = 2.0
    _ATHOME_MEM_PAUSE_MAX_WAIT_SEC = 60.0
    _ATHOME_MEM_RELAX_COOLDOWN_SEC_DEFAULT = 60.0
    _athome_pw_state: dict = {}
    _athome_pw_thread_lock = threading.Lock()
    _athome_pw_thread: threading.Thread | None = None
    _athome_pw_loop: asyncio.AbstractEventLoop | None = None
    _athome_pw_atexit_registered: bool = False

    @classmethod
    def _athome_get_pw_concurrency(cls) -> int:
        raw = os.getenv("ATHOME_PLAYWRIGHT_CONCURRENCY") or "1"
        try:
            return max(1, int(raw))
        except ValueError:
            return 1

    @classmethod
    def _athome_get_available_memory_mb(cls) -> float | None:
        try:
            from package.utils.resource_limiter import detect_memory_headroom_mb  # noqa: PLC0415

            headroom = detect_memory_headroom_mb()
            if headroom is not None:
                return float(headroom)
        except Exception:
            pass
        try:
            import psutil  # noqa: PLC0415

            return float(psutil.virtual_memory().available) / (1024.0 * 1024.0)
        except Exception:
            return None

    @classmethod
    def _athome_compute_dynamic_concurrency(
        cls,
        max_concurrency: int,
        avail_mb: float | None = None,
    ) -> int:
        """Compute live Playwright concurrency based on available system memory.

        - Critical (< ATHOME_MEM_CRITICAL_MB, default 768MB): 0 (pause new tabs)
        - Severe   (< ATHOME_MEM_SEVERE_MB, default 1536MB): 1 (throttle down)
        - Normal   (>= ATHOME_MEM_SEVERE_MB): max_concurrency (relax back up)
        """
        if avail_mb is None:
            return max(1, max_concurrency)
        try:
            critical_mb = float(os.getenv("ATHOME_MEM_CRITICAL_MB", str(cls._ATHOME_MEM_CRITICAL_MB_DEFAULT)))
        except ValueError:
            critical_mb = cls._ATHOME_MEM_CRITICAL_MB_DEFAULT
        try:
            severe_mb = float(os.getenv("ATHOME_MEM_SEVERE_MB", str(cls._ATHOME_MEM_SEVERE_MB_DEFAULT)))
        except ValueError:
            severe_mb = cls._ATHOME_MEM_SEVERE_MB_DEFAULT

        if avail_mb < critical_mb:
            return 0
        if avail_mb < severe_mb:
            return 1
        return max(1, max_concurrency)

    class _DynamicMemoryConcurrencyGate:
        """Async context manager that dynamically throttles and relaxes Playwright concurrency."""

        def __init__(
            self,
            parser_cls,
            max_concurrency: int,
            poll_interval_sec: float | None = None,
            pause_max_wait_sec: float | None = None,
            relax_cooldown_sec: float | None = None,
        ) -> None:
            self._parser_cls = parser_cls
            self.max_concurrency = max(1, int(max_concurrency))
            self._poll_interval_sec = (
                poll_interval_sec
                if poll_interval_sec is not None
                else parser_cls._ATHOME_MEM_POLL_INTERVAL_SEC
            )
            self._pause_max_wait_sec = (
                pause_max_wait_sec
                if pause_max_wait_sec is not None
                else float(
                    os.getenv(
                        "ATHOME_MEM_PAUSE_MAX_WAIT_SEC",
                        str(parser_cls._ATHOME_MEM_PAUSE_MAX_WAIT_SEC),
                    )
                )
            )
            self._relax_cooldown_sec = (
                relax_cooldown_sec
                if relax_cooldown_sec is not None
                else float(
                    os.getenv(
                        "ATHOME_MEM_RELAX_COOLDOWN_SEC",
                        str(parser_cls._ATHOME_MEM_RELAX_COOLDOWN_SEC_DEFAULT),
                    )
                )
            )
            self._cond = asyncio.Condition()
            self._active = 0
            self._current_limit: int | None = None
            self._last_relax_ts: float = 0.0

        def _evaluate_limit(self, avail_mb: float | None, now: float) -> int:
            """Throttle immediately on pressure; relax gradually (+1 per cooldown) on recovery."""
            target = self._parser_cls._athome_compute_dynamic_concurrency(
                self.max_concurrency, avail_mb
            )
            if self._current_limit is None:
                self._current_limit = target
                self._last_relax_ts = now
                return self._current_limit

            if target < self._current_limit:
                # Immediate throttle-down on memory pressure
                prev = self._current_limit
                self._current_limit = target
                self._last_relax_ts = now
                logger.info(
                    "[AtHomeDynamicMemory] Concurrency throttled: %d -> %d (cap=%d, avail_mem=%sMB)",
                    prev,
                    self._current_limit,
                    self.max_concurrency,
                    f"{avail_mb:.0f}" if avail_mb is not None else "unknown",
                )
            elif target > self._current_limit:
                # Gradual +1 relaxation after cooldown to avoid simultaneous tab-launch memory spikes
                if (now - self._last_relax_ts) >= self._relax_cooldown_sec:
                    prev = self._current_limit
                    self._current_limit = min(target, self._current_limit + 1)
                    self._last_relax_ts = now
                    logger.info(
                        "[AtHomeDynamicMemory] Concurrency relaxed (+1 step): %d -> %d (target=%d, cap=%d, avail_mem=%sMB)",
                        prev,
                        self._current_limit,
                        target,
                        self.max_concurrency,
                        f"{avail_mb:.0f}" if avail_mb is not None else "unknown",
                    )
            return self._current_limit

        def _should_bypass_pause(
            self,
            wait_started: float | None,
            now: float,
            avail_mb: float | None,
        ) -> bool:
            if wait_started is None or self._active != 0:
                return False
            if (now - wait_started) < self._pause_max_wait_sec:
                return False
            logger.warning(
                "[AtHomeDynamicMemory] Pause wait exceeded %.1fs (avail_mem=%sMB); allowing 1 slot to avoid deadlock",
                self._pause_max_wait_sec,
                f"{avail_mb:.0f}" if avail_mb is not None else "unknown",
            )
            return True

        async def _wait_for_recheck(self) -> None:
            try:
                await asyncio.wait_for(self._cond.wait(), timeout=self._poll_interval_sec)
            except asyncio.TimeoutError:
                pass

        async def __aenter__(self):
            import time  # noqa: PLC0415

            wait_started: float | None = None
            async with self._cond:
                while True:
                    now = time.monotonic()
                    avail_mb = self._parser_cls._athome_get_available_memory_mb()
                    limit = self._evaluate_limit(avail_mb, now)

                    if limit > 0 and self._active < limit:
                        self._active += 1
                        return self

                    if limit == 0:
                        if wait_started is None:
                            wait_started = now
                        elif self._should_bypass_pause(wait_started, now, avail_mb):
                            self._active += 1
                            return self
                    else:
                        wait_started = None

                    await self._wait_for_recheck()

        async def __aexit__(self, exc_type, exc, tb):
            async with self._cond:
                self._active = max(0, self._active - 1)
                self._cond.notify(1)
            return False

    @classmethod
    def _athome_ensure_shared_loop(cls) -> asyncio.AbstractEventLoop:
        """Return a single process-wide background event loop for Playwright reuse.

        Local fire-and-forget workers run each detail URL in a fresh ``asyncio.run()``
        event loop. Pinning the shared Playwright driver and Chromium browser to one
        dedicated background loop prevents spawning a new ``node.exe`` + Chromium per
        request while preserving warm-browser reuse speed.
        """
        with AthomeParser._athome_pw_thread_lock:
            loop = AthomeParser._athome_pw_loop
            thread = AthomeParser._athome_pw_thread
            if (
                loop is not None
                and not loop.is_closed()
                and thread is not None
                and thread.is_alive()
            ):
                return loop

            ready = threading.Event()
            created_loop: list[asyncio.AbstractEventLoop] = []

            def _loop_runner() -> None:
                new_loop = asyncio.new_event_loop()
                asyncio.set_event_loop(new_loop)
                created_loop.append(new_loop)
                ready.set()
                try:
                    new_loop.run_forever()
                finally:
                    try:
                        new_loop.close()
                    except Exception:
                        pass

            thread = threading.Thread(
                target=_loop_runner,
                name="athome-playwright-loop",
                daemon=True,
            )
            thread.start()
            ready.wait(timeout=10.0)
            if not created_loop:
                raise RuntimeError("Failed to start shared athome Playwright event loop")
            AthomeParser._athome_pw_loop = created_loop[0]
            AthomeParser._athome_pw_thread = thread
            if not AthomeParser._athome_pw_atexit_registered:
                atexit.register(AthomeParser._athome_shutdown_shared_browser)
                AthomeParser._athome_pw_atexit_registered = True
            return AthomeParser._athome_pw_loop

    @classmethod
    def _athome_shutdown_shared_browser(cls) -> None:
        """Cleanly close the shared Playwright browser/driver and stop the background loop."""
        with AthomeParser._athome_pw_thread_lock:
            loop = AthomeParser._athome_pw_loop
            thread = AthomeParser._athome_pw_thread
            AthomeParser._athome_pw_loop = None
            AthomeParser._athome_pw_thread = None

        if loop is None or loop.is_closed():
            AthomeParser._athome_pw_state.clear()
            return

        async def _close_all() -> None:
            entries = list(AthomeParser._athome_pw_state.values())
            AthomeParser._athome_pw_state.clear()
            for entry in entries:
                browser = entry.get("browser")
                pw = entry.get("pw")
                entry["browser"] = None
                entry["pw"] = None
                if browser is not None:
                    try:
                        await browser.close()
                    except Exception:
                        pass
                if pw is not None:
                    try:
                        await pw.stop()
                    except Exception:
                        pass

        try:
            fut = asyncio.run_coroutine_threadsafe(_close_all(), loop)
            fut.result(timeout=10.0)
        except Exception:
            pass
        try:
            loop.call_soon_threadsafe(loop.stop)
        except Exception:
            pass
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=5.0)

    @classmethod
    def _athome_get_pw_entry(cls) -> dict:
        loop = asyncio.get_running_loop()
        loop_id = id(loop)
        entry = cls._athome_pw_state.get(loop_id)
        if entry is None:
            entry = {
                "lock": asyncio.Lock(),
                "sem": cls._DynamicMemoryConcurrencyGate(
                    cls, cls._athome_get_pw_concurrency()
                ),
                "pw": None,
                "browser": None,
            }
            cls._athome_pw_state[loop_id] = entry
        return entry

    @classmethod
    async def _athome_get_shared_browser(cls):
        from playwright.async_api import async_playwright

        entry = cls._athome_get_pw_entry()

        async with entry["lock"]:
            browser = entry["browser"]
            if browser is not None:
                is_conn = getattr(browser, "is_connected", None)
                if callable(is_conn) and is_conn():
                    return browser, entry["sem"]
                # Clean up disconnected browser/driver before relaunching
                try:
                    await browser.close()
                except Exception:
                    pass
                pw_old = entry["pw"]
                if pw_old is not None:
                    try:
                        await pw_old.stop()
                    except Exception:
                        pass
                entry["browser"] = None
                entry["pw"] = None

            from package.utils.playwright_utils import build_chromium_launch_kwargs

            pw = await async_playwright().start()
            browser = await pw.chromium.launch(
                **build_chromium_launch_kwargs(
                    pw.chromium,
                    headless=True,
                    args=_ATHOME_PLAYWRIGHT_ARGS,
                )
            )
            entry["pw"] = pw
            entry["browser"] = browser
            return browser, entry["sem"]

    async def _athome_fetch_on_shared_loop(self, url: str) -> bytes:
        logger.info("Playwright: fetching URL with stealth: %s...", url)
        entry = self._athome_get_pw_entry()
        async with entry["sem"]:
            browser, _ = await self._athome_get_shared_browser()
            context = await browser.new_context(
                user_agent=(
                    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                    '(KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36'
                ),
                viewport={'width': 1920, 'height': 1080},
                locale='ja-JP',
                timezone_id='Asia/Tokyo',
            )
            try:
                await context.add_init_script(_ATHOME_STEALTH_INIT)
                page = await context.new_page()

                async def _abort_heavy_assets(route):
                    if route.request.resource_type in self._ATHOME_BLOCKED_RESOURCE_TYPES:
                        await route.abort()
                    else:
                        await route.continue_()

                await page.route("**/*", _abort_heavy_assets)
                try:
                    await self._athome_settle_page(page, url)
                    content_str = await page.content()
                    content_str = await self._athome_reload_if_challenge(page, url, content_str)
                finally:
                    await page.close()
            finally:
                await context.close()
        content_bytes = content_str.encode('utf-8')
        logger.info(
            "Playwright stealth fetch success: %s bytes for URL: %s",
            len(content_bytes),
            url,
        )
        return content_bytes

    async def _athome_fetch_with_playwright(self, url: str) -> bytes:
        shared_loop = self._athome_ensure_shared_loop()
        if asyncio.get_running_loop() is shared_loop:
            return await self._athome_fetch_on_shared_loop(url)
        cf_future = asyncio.run_coroutine_threadsafe(
            self._athome_fetch_on_shared_loop(url), shared_loop
        )
        try:
            return await asyncio.wrap_future(cf_future)
        except asyncio.CancelledError:
            cf_future.cancel()
            raise

    _ATHOME_PLAYWRIGHT_TOTAL_TIMEOUT_SEC = 90

    async def _getContent(self, session, url):
        """Fetch a URL with Playwright, falling back to the base HTTP fetcher."""
        await asyncio.sleep(0.5)
        try:
            return await asyncio.wait_for(
                self._athome_fetch_with_playwright(url),
                timeout=self._ATHOME_PLAYWRIGHT_TOTAL_TIMEOUT_SEC,
            )
        except Exception:
            logger.exception("Playwright stealth fetch failed for %s", url)
            return await super()._getContent(session, url)

    @staticmethod
    def _athome_parse_maguchi(maguchi_info: str, setsudou_info: str):
        if maguchi_info:
            mag_match = re.search(_ATHOME_MAGUCHI_RE, maguchi_info)
            if mag_match:
                return Decimal(mag_match.group(1))
        if setsudou_info:
            mag_match = re.search(_ATHOME_MAGUCHI_IN_SETSUDOU_RE, setsudou_info)
            if mag_match:
                return Decimal(mag_match.group(1))
        return None

    @staticmethod
    def _athome_parse_road_width(road_info: str, setsudou_info: str):
        for text in (road_info, setsudou_info):
            if not text:
                continue
            width_match = re.search(_ATHOME_WIDTH_RE, text)
            if width_match:
                return width_match.group(0), Decimal(width_match.group(1))
            dir_width_match = re.search(_ATHOME_DIR_WIDTH_RE, text)
            if dir_width_match:
                return dir_width_match.group(0), Decimal(dir_width_match.group(1))
        return "", None

    @staticmethod
    def _athome_first_regex_group(*texts_and_pattern) -> str:
        *texts, pattern = texts_and_pattern
        for text in texts:
            if not text:
                continue
            m = re.search(pattern, text)
            if m:
                return m.group(1)
        return ""

    def _athome_apply_road_specs(self, item, specs: dict, *, default_struct: str = "中間地") -> None:
        road_info = specs.get("前面道路", "")
        setsudou_info = specs.get("接道状況", "")
        maguchi_info = specs.get("間口", "") or specs.get("接面", "")

        item.maguchiStr = maguchi_info
        maguchi = self._athome_parse_maguchi(maguchi_info, setsudou_info)
        if maguchi is not None:
            item.maguchi = maguchi

        road_width_str, road_width = self._athome_parse_road_width(road_info, setsudou_info)
        item.roadWidthStr = road_width_str
        if road_width is not None:
            item.roadWidth = road_width

        item.roadDirection = self._athome_first_regex_group(
            road_info, setsudou_info, _ATHOME_DIRECTION_RE
        )
        item.roadType = self._athome_first_regex_group(
            road_info, setsudou_info, _ATHOME_ROAD_TYPE_RE
        )
        struct = self._athome_first_regex_group(setsudou_info, _ATHOME_ROAD_STRUCT_RE)
        item.roadStructure = struct or default_struct

    def _athome_apply_okuyuki(self, item) -> None:
        if item.tochiMenseki and getattr(item, 'maguchi', None) and item.maguchi > 0:
            item.okuyuki = round(item.tochiMenseki / item.maguchi, 2)
            item.okuyukiStr = f"{item.okuyuki}m"

    def getRootDestUrl(self, link_url, base_domain=None):
        if not link_url:
            return ""
        if link_url.startswith('http'):
            return re.sub(r'(?<!:)//+', '/', link_url)
        base = base_domain or getattr(self, 'current_base_domain', None) or self.BASE_URL
        joined = urllib.parse.urljoin(base, link_url)
        return re.sub(r'(?<!:)//+', '/', joined)

    @staticmethod
    def _find_sequential_numbered_tag(response: BeautifulSoup):
        curr_tag = response.select_one(".pagination__list .current, .pagination__list .is-current, .pagination__item--current")
        if not curr_tag:
            return None
        try:
            curr_num = int(curr_tag.get_text().strip())
        except (ValueError, TypeError):
            return None
        target_str = str(curr_num + 1)
        for a in response.select(".pagination__list a"):
            if a.get_text().strip() == target_str:
                return a
        return None

    @staticmethod
    def _find_text_next_tag(response: BeautifulSoup):
        for a in response.find_all("a"):
            text = a.get_text().strip()
            if "次" in text or text in (">", "»"):
                return a
        return None

    async def parseNextPage(self, response, base_domain: str | None = None):
        """
        一覧ページから「次へ」のページリンクを抽出し、絶対URLとして返す
        """
        from bs4 import BeautifulSoup
        if not isinstance(response, BeautifulSoup):
            import lxml.etree
            html_str = lxml.etree.tostring(response, encoding='utf-8').decode('utf-8')
            response = BeautifulSoup(html_str, HTML_PARSER)

        next_tag = (
            response.select_one(".pagination__item--next a")
            or response.select_one(".pagination__next a")
            or response.select_one(".prg-next a")
            or self._find_sequential_numbered_tag(response)
            or self._find_text_next_tag(response)
        )
        if next_tag and next_tag.get("href"):
            return self.getRootDestUrl(next_tag["href"], base_domain=base_domain)
        return ""

    _ATHOME_TARGET_PREFS = ("tokyo", "saitama", "kanagawa", "chiba", "aichi")
    _ATHOME_EXCLUDED_LIST_TOKENS = (
        "/chintai/",
        "/shinchiku/",
        "reform-renovation",
        "/map/",
        "/line/",
        "/rosen_map/",
        "/buyall/",
        "-st/list",
        "-line/list",
        "-locate/list",
    )

    def _normalize_athome_url(self, href: str, base_domain: str) -> str:
        from package.utils.url_matcher import UrlMatcher

        full_url = self.getRootDestUrl(href, base_domain=base_domain)
        parsed = urllib.parse.urlparse(full_url)
        raw = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
        if parsed.query:
            raw += f"?{parsed.query}"
        return UrlMatcher.normalize(raw) or raw

    def _is_athome_detail_path(self, path: str, href: str) -> bool:
        if "RECOMMFLG=1" in href or "sref=nw_reco" in href:
            return False
        if PATH_LIST in path.lower() or path.lower().endswith("/list") or "bklist" in href:
            return False
        if "bkdetail" in href:
            return True
        ptype = getattr(self, "property_type", "")
        type_patterns = {
            "kodate": r'/(kodate|buy/kodate)/.*?(\d{6,})/?',
            "mansion": r'/(mansion|buy/mansion)/.*?(\d{6,})/?',
            "tochi": r'/(tochi|buy/tochi)/.*?(\d{6,})/?',
            "investmentapartment": r'/(buy_other|toushi|bldg|building|buy_toushi)/.*?(\d{6,})/?',
        }
        pattern = type_patterns.get(ptype, r'/(mansion|kodate|toushi|tochi|bldg|building|detail|buy_toushi|buy_other)/.*?(\d{6,})/?')
        return bool(re.search(pattern, path))

    def _extract_detail_links_from_soup(self, soup: BeautifulSoup, base_domain: str):
        for a in soup.select("a[href]"):
            sub_href = a.get("href")
            if not sub_href:
                continue
            sub_path = urllib.parse.urlparse(sub_href).path
            sub_is_nav = any(nav in sub_path for nav in ATHOME_NAV_KEYWORDS)
            if not sub_is_nav and self._is_athome_detail_path(sub_path, sub_href):
                url = self._normalize_athome_url(sub_href, base_domain)
                price = self._extract_card_price(a)
                yield ListItem(url=url, price=price)

    def _matches_athome_type_prefix(self, p_lower: str) -> bool:
        ptype = getattr(self, "property_type", "")
        type_prefixes = {
            "mansion": ("/mansion/chuko/",),
            "kodate": ("/kodate/chuko/",),
            "tochi": ("/tochi/",),
            "investmentapartment": (PATH_BUY_OTHER, PATH_TOUSHI),
        }
        allowed = type_prefixes.get(ptype)
        if not allowed:
            return True
        return any(p_lower.startswith(pref) for pref in allowed)

    def _is_athome_list_url(self, path: str, href: str, is_list_or_nav: bool) -> bool:
        _ = is_list_or_nav
        p_lower = (path or "").lower()
        h_lower = (href or "").lower()
        if any(tok in p_lower or tok in h_lower for tok in self._ATHOME_EXCLUDED_LIST_TOKENS):
            return False
        if "bklist" in h_lower or "sitemaplist" in p_lower:
            return True
        if not self._matches_athome_type_prefix(p_lower):
            return False
        if not any(f"/{pref}/" in p_lower for pref in self._ATHOME_TARGET_PREFS):
            return False
        return any(tok in p_lower for tok in ("-city/list", "city-list", PATH_CITY))

    async def _crawl_single_list_page(self, curr_l_url: str, base_domain: str) -> tuple[list[str], str | None]:
        try:
            list_html = await self._getContent(None, curr_l_url)
            if not list_html:
                return [], None
            parsed_curr = urllib.parse.urlparse(curr_l_url)
            page_base = f"{parsed_curr.scheme or 'https'}://{parsed_curr.netloc}" if parsed_curr.netloc else base_domain
            sub_soup = BeautifulSoup(list_html, HTML_PARSER)
            links = list(self._extract_detail_links_from_soup(sub_soup, page_base))
            next_page = await self.parseNextPage(sub_soup, base_domain=page_base)
            return links, next_page
        except Exception as e:
            logging.warning(f"Error expanding list_link {curr_l_url}: {e}")
            return [], None

    async def _step_sub_list_page(self, curr_l_url: str, base_domain: str, sem: asyncio.Semaphore, visited_l_urls: set):
        async with sem:
            links, next_page = await self._crawl_single_list_page(curr_l_url, base_domain)
        parsed_next = urllib.parse.urlparse(next_page or "")
        next_valid = (
            next_page
            and parsed_next.scheme in ("http", "https")
            and parsed_next.netloc in self.ATHOME_ALLOWED_HOSTS
            and next_page not in visited_l_urls
        )
        if next_valid:
            visited_l_urls.add(next_page)
            return links, next_page
        return links, None

    async def _crawl_sub_list_branch(
        self,
        l_url: str,
        base_domain: str,
        sem: asyncio.Semaphore,
        visited_l_urls: set,
        item_queue: asyncio.Queue,
    ) -> None:
        from package.utils.crawler_diagnostics import record_thread_activity
        from package.utils.crawler_watchdog import touch_crawler_progress

        curr_l_url = l_url
        visited_l_urls.add(curr_l_url)
        ptype = getattr(self, "property_type", "")
        for page_count in range(1, 31):
            if not curr_l_url:
                break
            touch_crawler_progress("athome", ptype)
            record_thread_activity(
                "sub_list_expand",
                current_url=curr_l_url,
                parent_list_url=l_url,
                extra={"page_count": page_count},
            )
            links, curr_l_url = await self._step_sub_list_page(
                curr_l_url, base_domain, sem, visited_l_urls
            )
            for link_item in links:
                await item_queue.put(link_item)

    async def _expand_sub_list_pages(self, list_links, base_domain: str):
        branch_list = list(list_links)
        if not branch_list:
            return
        visited_l_urls: set = set()
        list_concurrency = max(1, int(os.getenv("ATHOME_LIST_CONCURRENCY", "2")))
        sem = asyncio.Semaphore(list_concurrency)
        item_queue: asyncio.Queue = asyncio.Queue()
        tasks = [
            asyncio.create_task(
                self._crawl_sub_list_branch(u, base_domain, sem, visited_l_urls, item_queue)
            )
            for u in branch_list
        ]

        async def _wait_all():
            for res in await asyncio.gather(*tasks, return_exceptions=True):
                if isinstance(res, Exception):
                    logging.warning(f"[Athome] Error in parallel list expansion: {res}")
            await item_queue.put(None)

        waiter = asyncio.create_task(_wait_all())
        try:
            while (item := await item_queue.get()) is not None:
                yield item
        finally:
            if not waiter.done():
                waiter.cancel()

    ATHOME_ALLOWED_HOSTS = ("www.athome.co.jp", "toushi-athome.jp", "athome.co.jp")

    def _classify_and_collect_athome_url(self, href: str, detail_links: set, list_links: set) -> tuple[str | None, str | None]:
        parsed_url = urllib.parse.urlparse(href)
        if parsed_url.netloc and parsed_url.netloc not in self.ATHOME_ALLOWED_HOSTS:
            return None, None
        if parsed_url.scheme and parsed_url.scheme not in ("http", "https"):
            return None, None
        path = parsed_url.path
        netloc = parsed_url.netloc or "www.athome.co.jp"
        base = f"{parsed_url.scheme or 'https'}://{netloc}"
        is_list_or_nav = any(nav in path for nav in ATHOME_NAV_KEYWORDS)
        normalized = self._normalize_athome_url(href, base)
        
        if not is_list_or_nav and self._is_athome_detail_path(path, href):
            if normalized not in detail_links:
                detail_links.add(normalized)
                return normalized, None
        elif self._is_athome_list_url(path, href, is_list_or_nav) and normalized not in list_links and normalized != "https://toushi-athome.jp/":
            list_links.add(normalized)
        return None, base

    @classmethod
    def _ensure_soup_response(cls, response: Any) -> BeautifulSoup:
        if isinstance(response, BeautifulSoup):
            return response
        import lxml.etree
        html_str = lxml.etree.tostring(response, encoding='utf-8').decode('utf-8')
        return BeautifulSoup(html_str, HTML_PARSER)

    def _collect_root_links(self, response: BeautifulSoup) -> tuple[list[ListItem], set[str], str]:
        detail_items = []
        list_links = set()
        base = "https://www.athome.co.jp"
        detail_urls = set()

        for a in response.select("a[href]"):
            href = a.get("href")
            if not href:
                continue
            detail_url, found_base = self._classify_and_collect_athome_url(href, detail_urls, list_links)
            if found_base:
                base = found_base
            if detail_url:
                price = self._extract_card_price(a)
                detail_items.append(ListItem(url=detail_url, price=price))

        return detail_items, list_links, base

    async def parseRootPage(self, response):
        """
        検索結果一覧ページまたはエリア選択ページ（BeautifulSoup）から詳細物件ページ／市区町村一覧のURLを抽出する
        """
        response = self._ensure_soup_response(response)
        detail_items, list_links, base = self._collect_root_links(response)
        emitted_urls = set()

        for item in detail_items:
            emitted_urls.add(item.url)
            yield item

        if list_links:
            async for item in self._expand_sub_list_pages(list_links, base):
                url = item.url if isinstance(item, ListItem) else str(item)
                if url not in emitted_urls:
                    emitted_urls.add(url)
                    yield item

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        # 0. 認証チャレンジ画面の早期検知（エラー化せず ServerBusyException として待避）
        title_text = response.title.get_text().strip() if response.title else ""
        body_text = response.body.get_text() if response.body else ""
        if any(msg in title_text or msg in body_text for msg in _ATHOME_CHALLENGE_MARKERS):
            raise ServerBusyException("Athome challenge/verification detected")

        # 掲載終了・物件不在の早期検知
        if any(msg in title_text or msg in body_text for msg in ["掲載を終了しました", "お探しの物件は見つかりませんでした", "お探しのページは見つかりませんでした", "指定された物件は掲載を終了", "掲載終了物件"]) or response.select_one(".mod-message-end, .not-found"):
            raise ListingEndedException("Athome listing ended or not found")

        # 共通の親メソッド呼び出し
        item = super()._parsePropertyDetailPage(item, response)
        
        # 1. タイトル・物件名
        title_tag = response.select_one("#detailTitleArea h2 em") or response.select_one(".bukken-name") or response.select_one("h1")
        p_name = title_tag.get_text().strip() if title_tag else ""
        if not p_name and response.title:
            title_text = response.title.get_text().strip()
            title_text = re.sub(r'^【アットホーム】', '', title_text).strip()
            title_text = re.sub(r'｜.*$', '', title_text).strip()
            p_name = title_text
            
        if p_name:
            p_name = p_name.split('\n')[0].strip()
        item.propertyName = p_name
        
        # 2. 住所
        item.address = self._parseAddress(response)
        if item.address:
            item.address1, item.address2, item.address3 = self._split_address(item.address)

        # th/td テーブルの値を辞書化して抽出を容易にする
        specs = self._get_specs_table(response)

        # 2. 価格
        item.priceStr = self._parsePriceStr(response, specs)
        item.price = self._parsePrice(response, specs)
        
        # 3. 交通
        item.traffic = self._parseTraffic(response)
        self._populateTraffic(item, item.traffic)
        self._apply_athome_access_minutes(item, item.traffic)
        
        # 4. 共通情報
        item.kouzou = self._parseKouzou(response, specs)
        item.chikunengetsuStr = (
            specs.get("築年月", "")
            or specs.get("完成時期", "")
            or specs.get("建築年月", "")
            or specs.get("建築時期", "")
            or specs.get("完成時期（築年月）", "")
        )
        if item.chikunengetsuStr:
            item.chikunengetsu = converter.parse_chikunengetsu(item.chikunengetsuStr)
            
        # 土地権利および地代
        item.tochikenri = self._parseRights(response, specs)
        item.chidaiStr = self._parseChidaiStr(response, specs)
        item.chidai = self._parseChidai(response, specs)

        # 引渡しおよび現況
        item.hikiwatashi = self._parseHikiwatashi(response, specs)
        item.genkyo = self._parseGenkyo(response, specs)
            
        return item

    def _extract_dl_specs(self, response: BeautifulSoup, specs: dict) -> None:
        for dl in response.select("dl"):
            for dt, dd in zip(dl.find_all("dt"), dl.find_all("dd")):
                label = re.sub(r"\s+", "", dt.get_text())
                if label and label not in specs:
                    specs[label] = dd.get_text().strip().split('\n')[0].strip()

    def _get_specs_table(self, response: BeautifulSoup) -> dict:
        """
        アットホーム詳細ページの物件スペックテーブルを辞書化して返す。
        """
        specs = {}
        for row in response.select("table tr"):
            for th, td in zip(row.find_all("th"), row.find_all("td")):
                label = re.sub(r"\s+", "", th.get_text())
                if label:
                    val_cleaned = td.get_text().strip().split('\n')[0].strip()
                    specs[label] = val_cleaned
                    raw_lbl = th.get_text().strip()
                    if raw_lbl not in specs:
                        specs[raw_lbl] = val_cleaned

        self._extract_dl_specs(response, specs)
        return specs

    def _parseAddress(self, response: BeautifulSoup, specs=None) -> str:
        _ = specs
        for th in response.find_all(["th", "dt"]):
            text = th.get_text().strip()
            if "所在地" in text:
                sib = th.find_next_sibling(["td", "dd"])
                if sib:
                    return sib.get_text().strip().split('\n')[0].strip()
        el = response.select_one(".address, .bukken-address, [class*='address']")
        if el:
            return el.get_text().strip().split('\n')[0].strip()
        return ""

    def _parseTraffic(self, response: BeautifulSoup) -> str:
        candidates: list[str] = []
        for th in response.find_all(["th", "dt"]):
            text = th.get_text().strip()
            if "交通" in text:
                sib = th.find_next_sibling(["td", "dd"])
                if sib:
                    val = sib.get_text(" ", strip=True)
                    if val and val not in candidates:
                        candidates.append(val)
        if candidates:
            return "\n".join(candidates)
        el = response.select_one(".traffic, .access, .bukken-traffic, [class*='traffic']")
        if el:
            return el.get_text(" ", strip=True)
        return ""

    @staticmethod
    def _parse_price_from_specs(specs: dict) -> str:
        for k in ("価格", "販売価格", "物件価格"):
            if specs.get(k):
                return specs[k].split("\n")[0].strip()
        return ""

    @staticmethod
    def _extract_valid_athome_price_text(el) -> str:
        if not ParserBase._is_valid_selling_price_element(el):
            return ""
        txt = el.get_text().strip().split("\n")[0].strip()
        if any(unit in txt for unit in ("万", "億")) and (converter.parse_price(txt) or 0) > 0:
            return txt
        return ""

    @staticmethod
    def _parse_price_from_elements(response: BeautifulSoup) -> str:
        selectors = (".bukken-price", "#detailTitleArea .price", "span.price", "p.price", "td.price", ".price")
        for sel in selectors:
            for el in response.select(sel):
                hit = AthomeParser._extract_valid_athome_price_text(el)
                if hit:
                    return hit
        for td in response.find_all(["td", "dd"]):
            if ParserBase._is_valid_selling_price_element(td):
                txt = td.get_text().strip()
                if any(p in txt for p in ("価格", "販売価格")) and any(u in txt for u in ("万", "億")):
                    return txt.split("\n")[0].strip()
        return ""

    def _parsePriceStr(self, response: BeautifulSoup, specs=None) -> str:
        if specs is None:
            specs = self._get_specs_table(response)
        if specs and isinstance(specs, dict):
            val = self._parse_price_from_specs(specs)
            if val:
                return val
        for th in response.find_all(["th", "dt"]):
            text = re.sub(r"[（(].*", "", re.sub(r"\s+", "", th.get_text().strip()))
            if text in ("価格", "販売価格", "物件価格"):
                sib = th.find_next_sibling(["td", "dd"])
                if sib:
                    return sib.get_text().strip().split('\n')[0].strip()
        return self._parse_price_from_elements(response)

    def _parsePrice(self, response: BeautifulSoup, specs=None) -> int:
        pstr = self._parsePriceStr(response, specs)
        return converter.parse_price(pstr) or 0

class AthomeMansionParser(AthomeParser, MansionParserBase):
    def _parseRights(self, response, specs=None):
        return super()._parseRights(response, specs)

    def _parseHikiwatashi(self, response, specs=None):
        return super()._parseHikiwatashi(response, specs)

    def _parseTransport1(self, response, specs=None):
        return super()._parseTransport1(response, specs)

    def _parseGenkyo(self, response, specs=None):
        return super()._parseGenkyo(response, specs)

    def _parsePropertyName(self, response, specs=None):
        return super()._parsePropertyName(response, specs)

    def _parseYoutoChiiki(self, response, specs=None):
        return super()._parseYoutoChiiki(response, specs)

    def _parseCurrentStatus(self, response, specs=None):
        return super()._parseCurrentStatus(response, specs)


    def _parseSenyuMenseki(self, response, specs=None):
        specs = specs or self._get_specs(response)
        val = specs.get("専有面積", "") or specs.get("壁芯面積", "")
        if val:
            m = re.search(r'([\d\.]+)', val)
            return Decimal(m.group(1)) if m else None
        return super()._parseSenyuMenseki(response, specs)

    def _parseMadori(self, response, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("間取り", "") or specs.get("間取", "") or super()._parseMadori(response, specs)

    def _parseChikunengetsu(self, response, specs=None):
        return super()._parseChikunengetsu(response, specs)

    def _parseKouzou(self, response, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("構造", "") or super()._parseKouzou(response, specs)

    def _parseFloor(self, response, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("階数", "") or specs.get("所在階", "") or super()._parseFloor(response, specs)

    def _parseSouKosu(self, response, specs=None):
        specs = specs or self._get_specs(response)
        val = specs.get("総戸数", "")
        if val:
            m = re.search(r'(\d+)', val)
            return int(m.group(1)) if m else None
        return super()._parseSouKosu(response, specs)

    def _parseManagementFee(self, response, specs=None):
        specs = specs or self._get_specs(response)
        val = specs.get("管理費", "") or specs.get("管理費等", "")
        return converter.parse_yen(val) if val and 'converter' in globals() else super()._parseManagementFee(response, specs)

    def _parseReserveFund(self, response, specs=None):
        specs = specs or self._get_specs(response)
        val = specs.get("修繕積立金", "")
        return converter.parse_yen(val) if val and 'converter' in globals() else super()._parseReserveFund(response, specs)

    def _parseKenpei(self, response, specs=None):
        return super()._parseKenpei(response, specs)

    def _parseYouseki(self, response, specs=None):
        return super()._parseYouseki(response, specs)

    property_type = 'mansion'

    def createEntity(self):
        return AthomeMansion()

    def _check_buy_other_land_area(self, page_url: str, response: BeautifulSoup) -> None:
        if PATH_BUY_OTHER not in page_url:
            return
        specs_peek = self._get_specs_table(response)
        tochi_raw = (
            specs_peek.get("土地面積", "")
            or specs_peek.get("区画面積", "")
            or specs_peek.get("敷地面積", "")
            or specs_peek.get("面積", "")
        )
        if not tochi_raw or str(tochi_raw).strip() in ("", "-", "－", "―"):
            raise SkipPropertyException(
                f"Athome buy_other without land area skipped: {page_url}",
                permanent=True,
            )

    @staticmethod
    def _ensure_mansion_located_floor(item, response: BeautifulSoup, page_url: str, specs: dict | None = None) -> None:
        if PropertyDataValidator._has_located_floor(item.kaisuStr):
            return
        specs = specs or {}
        shumoku = str(specs.get("物件種目", ""))
        if any(term in shumoku for term in ("タウンハウス", "テラスハウス")):
            raise SkipPropertyException(
                f"Athome mansion townhouse/terrace house without located floor skipped: {page_url} ({shumoku})",
                permanent=True,
            )
        title_str = response.title.get_text() if response and response.title else ""
        search_txt = f"{getattr(item, 'propertyName', '')} {title_str}"
        floor_match = re.search(r"(?<!地上)(?:地下)?\d{1,3}階(?!建)", search_txt)
        if floor_match:
            fl = floor_match.group(0)
            item.kaisuStr = f"{item.kaisuStr} / {fl}" if item.kaisuStr else fl
            return
        raise SkipPropertyException(
            f"Athome mansion missing/undisclosed located floor skipped: {page_url} (kaisuStr={item.kaisuStr!r})",
            permanent=True,
        )

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        page_url = getattr(item, "pageUrl", "")

        item = super()._parsePropertyDetailPage(item, response)
        specs = self._get_specs_table(response)
        
        item.madori = self._parseMadori(response, specs)
        item.senyuMensekiStr = (
            specs.get("専有面積", "")
            or specs.get("壁芯面積", "")
            or specs.get("登記簿面積", "")
            or specs.get("内法面積", "")
            or self.get_senyu_menseki_str(response)
        )
        if item.senyuMensekiStr:
            item.senyuMenseki = converter.parse_menseki(item.senyuMensekiStr)
            
        item.kaisuStr = (
            specs.get(LABEL_KAIDATE_KAI, "")
            or specs.get("階建/階", "")
            or specs.get("所在階/階建", "")
            or specs.get("所在階／階建", "")
            or specs.get("所在階", "")
            or specs.get("階数", "")
            or specs.get("階建", "")
        )
        self._ensure_mansion_located_floor(item, response, page_url, specs=specs)
        if not item.senyuMenseki or float(item.senyuMenseki) <= 10.0:
            raise SkipPropertyException(
                f"Athome mansion invalid senyuMenseki ({item.senyuMenseki}) skipped: {page_url}",
                permanent=True,
            )
        if getattr(item, "price", None) is not None and 0 < float(item.price) < 1_000_000:
            raise SkipPropertyException(
                f"Athome mansion anomalous low price ({item.price}) skipped: {page_url}",
                permanent=True,
            )
        item.saikou = specs.get("主要採光面", "")
        item.soukosuStr = specs.get("総戸数", "")
        item.soukosu = converter.parse_number(item.soukosuStr)
        item.kanrihiStr = specs.get("管理費等", "")
        item.kanrihi = converter.parse_yen(item.kanrihiStr)
        item.syuzenTsumitateStr = specs.get("修繕積立金", "")
        item.syuzenTsumitate = converter.parse_yen(item.syuzenTsumitateStr)
        item.tyusyajo = specs.get("駐車場", "")
        
        return item


class AthomeKodateParser(AthomeParser, KodateParserBase):
    def _parseHikiwatashi(self, response, specs=None):
        return super()._parseHikiwatashi(response, specs)

    def _parseTransport1(self, response, specs=None):
        return super()._parseTransport1(response, specs)

    def _parseGenkyo(self, response, specs=None):
        return super()._parseGenkyo(response, specs)

    def _parsePropertyName(self, response, specs=None):
        return super()._parsePropertyName(response, specs)

    def _parseSetsudou(self, response, specs=None):
        return super()._parseSetsudou(response, specs)

    def _parseCurrentStatus(self, response, specs=None):
        return super()._parseCurrentStatus(response, specs)


    def _parseTochiMenseki(self, response, specs=None):
        return super()._parseTochiMenseki(response, specs)

    def _parseTatemonoMenseki(self, response, specs=None):
        return super()._parseTatemonoMenseki(response, specs)

    def _parseMadori(self, response, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("間取り", "") or specs.get("間取", "") or super()._parseMadori(response, specs)

    def _parseChikunengetsu(self, response, specs=None):
        return super()._parseChikunengetsu(response, specs)

    def _parseKouzou(self, response, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("構造", "") or super()._parseKouzou(response, specs)

    def _parseKenpei(self, response, specs=None):
        return super()._parseKenpei(response, specs)

    def _parseYouseki(self, response, specs=None):
        return super()._parseYouseki(response, specs)

    def _parseRights(self, response, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("権利", "") or specs.get("土地権利", "") or super()._parseRights(response, specs)

    def _parseYoutoChiiki(self, response, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("用途地域", "") or super()._parseYoutoChiiki(response, specs)

    property_type = 'kodate'

    def createEntity(self):
        return AthomeKodate()

    @staticmethod
    def _validate_switched_buy_other_areas(item, page_url: str, switched: bool) -> None:
        if not switched or PATH_BUY_OTHER not in page_url:
            return
        if not item.tatemonoMenseki or float(item.tatemonoMenseki) <= 5.0:
            raise SkipPropertyException(
                f"Athome kodate buy_other invalid/missing tatemonoMenseki ({item.tatemonoMenseki}) skipped: {page_url}",
                permanent=True,
            )
        if not item.tochiMenseki or float(item.tochiMenseki) <= 5.0:
            raise SkipPropertyException(
                f"Athome kodate buy_other invalid/missing tochiMenseki ({item.tochiMenseki}) skipped: {page_url}",
                permanent=True,
            )

    @staticmethod
    def _validate_kodate_price_and_area(item, page_url: str) -> None:
        if item.price and 0 < int(item.price) < 1_000_000:
            raise SkipPropertyException(
                f"Athome kodate anomalous low price ({item.price}) skipped: {page_url}",
                permanent=True,
            )
        tatemono = float(item.tatemonoMenseki) if item.tatemonoMenseki else 0.0
        tochi = float(item.tochiMenseki) if item.tochiMenseki else 0.0
        if tatemono > 10000.0 or tochi > 10000.0:
            raise SkipPropertyException(
                f"Athome kodate excessive area (tatemono={item.tatemonoMenseki}, tochi={item.tochiMenseki}) skipped: {page_url}",
                permanent=True,
            )
        max_area = max(tatemono, tochi)
        if item.price and int(item.price) > 0 and max_area > 5.0 and (float(item.price) / max_area) < 1000.0:
            raise SkipPropertyException(
                f"Athome kodate anomalous low unit price ({float(item.price) / max_area:.1f} JPY/sqm) skipped: {page_url}",
                permanent=True,
            )

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        page_url = getattr(item, "pageUrl", "") or ""
        name = self._parsePropertyName(response)
        specs_pre = self._get_specs_table(response)
        shumoku = str(specs_pre.get("物件種目", "") or specs_pre.get("種別", ""))
        switched = bool(getattr(item, "_switched_from_property_type", None))
        non_kodate_paths = (PATH_BLDG, "/mansion/", PATH_TOCHI) if switched else (PATH_BUY_OTHER, PATH_TOUSHI, PATH_BLDG, "/mansion/", PATH_TOCHI)
        if (
            any(kw in page_url for kw in non_kodate_paths)
            or any(kw in name for kw in ("一棟売アパート", "一棟売マンション"))
            or "マンション" in shumoku
            or "売地" in shumoku
        ):
            raise SkipPropertyException(
                f"Non-kodate property skipped: {page_url} ({name} / {shumoku})",
                permanent=True,
            )
        item = super()._parsePropertyDetailPage(item, response)
        specs = specs_pre

        item.madori = self._parseMadori(response, specs) or self.get_madori(response)

        item.tochiMensekiStr = (
            specs.get("土地面積", "")
            or specs.get("敷地面積", "")
            or specs.get("区画面積", "")
            or specs.get("公簿面積", "")
            or specs.get("実測面積", "")
            or specs.get("面積", "")
            or self.get_tochi_menseki_str(response)
        )
        if item.tochiMensekiStr:
            item.tochiMenseki = converter.parse_menseki(item.tochiMensekiStr)

        item.tatemonoMensekiStr = (
            specs.get("建物面積", "")
            or specs.get("延床面積", "")
            or specs.get("延べ面積", "")
            or specs.get("延床", "")
            or self.get_tatemono_menseki_str(response)
        )
        if item.tatemonoMensekiStr:
            item.tatemonoMenseki = converter.parse_menseki(item.tatemonoMensekiStr)

        self._validate_switched_buy_other_areas(item, page_url, switched)
        self._validate_kodate_price_and_area(item, page_url)

        item.kaisuStr = specs.get(LABEL_KAIDATE_KAI, "")
        item.tyusyajo = specs.get("駐車場", "")
        item.chimoku = self._parseChimoku(response, specs)
        item.kenpeiStr = specs.get("建ぺい率", "")
        item.kenpei = converter.parse_ratio(item.kenpeiStr)
        item.yousekiStr = specs.get("容積率", "")
        item.youseki = converter.parse_ratio(item.yousekiStr)
        item.youtoChiiki = self._parseYoutoChiiki(response, specs)
        item.setsudou = self._parseSetsudou(response, specs)

        self._athome_apply_road_specs(item, specs)
        self._athome_apply_okuyuki(item)

        return item


class AthomeInvestmentApartmentParser(AthomeParser, InvestmentParserBase):
    def _parseRights(self, response, specs=None):
        return super()._parseRights(response, specs)

    def _parseMonthlyRent(self, response, specs=None):
        return super()._parseMonthlyRent(response, specs)

    def _parseHikiwatashi(self, response, specs=None):
        return super()._parseHikiwatashi(response, specs)

    def _parseTransport1(self, response, specs=None):
        return super()._parseTransport1(response, specs)

    def _parseGenkyo(self, response, specs=None):
        return super()._parseGenkyo(response, specs)

    def _parsePropertyName(self, response, specs=None):
        return super()._parsePropertyName(response, specs)

    def _parseChimoku(self, response, specs=None):
        return super()._parseChimoku(response, specs)

    def _parseSetsudou(self, response, specs=None):
        return super()._parseSetsudou(response, specs)

    def _parseYoutoChiiki(self, response, specs=None):
        return super()._parseYoutoChiiki(response, specs)

    def _parseCurrentStatus(self, response, specs=None):
        return super()._parseCurrentStatus(response, specs)


    def _parseGrossYield(self, response, specs=None):
        return super()._parseGrossYield(response, specs)

    def _parseAnnualRent(self, response, specs=None):
        return super()._parseAnnualRent(response, specs)

    def _parseChikunengetsu(self, response, specs=None):
        return super()._parseChikunengetsu(response, specs)

    def _parseKouzou(self, response, specs=None) -> str:
        return super()._parseKouzou(response, specs)

    def _parseTochiMenseki(self, response, specs=None):
        return super()._parseTochiMenseki(response, specs)

    def _parseTatemonoMenseki(self, response, specs=None):
        return super()._parseTatemonoMenseki(response, specs)

    property_type = 'investmentapartment'

    def createEntity(self):
        return AthomeInvestmentApartment()

    async def parseRootPage(self, response):
        """Prefer buy_other / bldg / toushi details; skip mansion reco noise on invest hubs."""
        async for url in super().parseRootPage(response):
            path = urllib.parse.urlparse(url).path.lower()
            if any(tok in path for tok in (PATH_BUY_OTHER, "/bldg/", "/building/", PATH_TOUSHI, "/buy_toushi/")):
                yield url

    def _athome_reject_residential_shumoku(self, shumoku: str) -> None:
        if not shumoku:
            return
        # 投資一覧に居住用が混在 — 利回り無しの区分/戸建/土地は次URLへ
        if "マンション" in shumoku and "一棟" not in shumoku:
            raise SkipPropertyException(
                f"Athome invest list mixed residential mansion: {shumoku}",
                permanent=True,
            )
        if (
            ("戸建" in shumoku or "テラス" in shumoku)
            and "一棟" not in shumoku
            and "収益" not in shumoku
        ):
            raise SkipPropertyException(
                f"Athome invest list mixed residential kodate: {shumoku}",
                permanent=True,
            )
        if "土地" in shumoku and "一棟" not in shumoku:
            raise SkipPropertyException(
                f"Athome invest list mixed residential tochi: {shumoku}",
                permanent=True,
            )

    def _athome_parse_yield_str(self, specs: dict, biko: str) -> str:
        yield_str = (
            specs.get("利回り", "")
            or specs.get("表面利回り", "")
            or specs.get("想定利回り", "")
            or specs.get("予定利回り", "")
            or specs.get("現行利回り", "")
            or specs.get("満室想定利回り", "")
            or specs.get("実質利回り", "")
        )
        if yield_str:
            return yield_str
        m = re.search(r"(?:表面|想定|予定|現行|満室時?|実質)?利回り[】］\]：:\s]*(\d+(?:\.\d+)?)\s*[％%]", biko)
        if m:
            return m.group(1) + "%"
        m = re.search(r"利回り[】］\]：:\s]*(\d+(?:\.\d+)?)\s*[％%]?", biko)
        return (m.group(1) + "%") if m else ""

    def _athome_parse_rent_str(self, specs: dict, biko: str) -> str:
        rent_str = (
            specs.get("想定賃料", "")
            or specs.get("想定年間収入", "")
            or specs.get("年間想定収入", "")
            or specs.get("年間予定賃料収入", "")
            or specs.get("年間予定収入", "")
            or specs.get("満室想定年収", "")
            or specs.get("満室時想定年収", "")
            or specs.get("年間想定家賃収入", "")
            or specs.get("年間収入", "")
        )
        if rent_str:
            return rent_str
        m = re.search(r"(?:年間(?:予定|想定)?(?:賃料|家賃)?収入|満室(?:時)?想定年収)[】］\]：:\s]*([\d.,]+)\s*万円", biko)
        if m:
            return m.group(1) + "万円"
        m = re.search(r"(?:年間(?:予定|想定)?(?:賃料|家賃)?収入|満室(?:時)?想定年収)[】］\]：:\s]*([\d,]+)\s*円", biko)
        if m:
            return m.group(1) + "円"
        m = re.search(r"年間想定(?:家賃)?収入[：:\s]*([\d.,]+)\s*万円", biko)
        return (m.group(1) + "万円") if m else ""

    def _athome_derive_rent_from_yield(self, item) -> None:
        if not (item.grossYield and item.price and not item.annualRent):
            return
        try:
            gy = float(item.grossYield)
            if gy <= 0:
                return
            rent_val = int(float(item.price) * gy / 100.0)
            if rent_val > 0:
                item.annualRent = rent_val
                item.monthlyRent = rent_val // 12
        except (TypeError, ValueError) as err:
            logger.debug("Athome yield→rent derive skipped: %s", err)

    def _athome_fill_invest_areas(self, item, specs: dict) -> None:
        item.tochiMensekiStr = (
            specs.get("土地面積", "")
            or specs.get("敷地面積", "")
            or specs.get("区画面積", "")
            or specs.get("公簿面積", "")
            or specs.get("実測面積", "")
        )
        if item.tochiMensekiStr:
            item.tochiMenseki = converter.parse_menseki(item.tochiMensekiStr)

        item.tatemonoMensekiStr = (
            specs.get("建物面積", "")
            or specs.get("使用部分面積", "")
            or specs.get("延床面積", "")
            or specs.get("延べ面積", "")
            or specs.get("専有面積", "")
        )
        if item.tatemonoMensekiStr:
            item.tatemonoMenseki = converter.parse_menseki(item.tatemonoMensekiStr)
            if hasattr(item, "senyuMenseki") and getattr(item, "senyuMenseki", None) is None:
                item.senyuMenseki = item.tatemonoMenseki
                item.senyuMensekiStr = item.tatemonoMensekiStr

        item.soukosuStr = specs.get("総戸数", "")
        item.soukosu = converter.parse_number(item.soukosuStr)
        item.kaisuStr = specs.get(LABEL_KAIDATE_KAI, "")
        item.kenpeiStr = specs.get("建ぺい率", "")
        item.kenpei = converter.parse_ratio(item.kenpeiStr)
        item.yousekiStr = specs.get("容積率", "")
        item.youseki = converter.parse_ratio(item.yousekiStr)

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        # 物件種目の動的判定と委譲処理 (Dynamic Dispatch)
        specs = self._get_specs_table(response)
        self._athome_reject_residential_shumoku(specs.get("物件種目", ""))

        item = super()._parsePropertyDetailPage(item, response)

        # 投資用固有情報（専用欄が無い場合は備考に利回り・想定家賃が埋まる）
        biko = specs.get("備考", "") or ""
        item.grossYield = converter.parse_ratio(self._athome_parse_yield_str(specs, biko))
        rent_str = self._athome_parse_rent_str(specs, biko)
        item.annualRent = converter.parse_price(rent_str)
        item.monthlyRent = int(item.annualRent / 12) if item.annualRent else 0
        self._athome_derive_rent_from_yield(item)
        item.genkyo = self._parseCurrentStatus(response, specs)
        item.currentStatus = item.genkyo
        item.kouzou = (
            specs.get("建物構造", "")
            or specs.get("構造", "")
            or getattr(item, "kouzou", "")
        )
        self._athome_fill_invest_areas(item, specs)
        if (not item.tochiMenseki or float(item.tochiMenseki) <= 0) and (
            not item.tatemonoMenseki or float(item.tatemonoMenseki) <= 0
        ):
            raise SkipPropertyException(
                f"Athome investment listing missing both land and building area: {getattr(item, 'pageUrl', '')}",
                permanent=True,
            )
        item.setsudou = self._parseSetsudou(response, specs)
        item.chimoku = self._parseChimoku(response, specs)
        item.youtoChiiki = self._parseYoutoChiiki(response, specs)
        item.tochikenri = self._parseRights(response, specs)

        if not item.grossYield and not item.annualRent and not item.monthlyRent:
            raise SkipPropertyException(
                f"Athome investment listing missing both yield and rent: {getattr(item, 'pageUrl', '')}",
                permanent=True,
            )

        return item


class AthomeTochiParser(AthomeParser, TochiParserBase):
    @staticmethod
    def _extract_ratios_from_text(comp: str) -> list[str]:
        tokens = [t.rstrip('%％') for t in comp.replace('/', ' ').replace('・', ' ').split() if t.endswith(('%', '％'))]
        return tokens or re.findall(r"\d+", comp)

    @classmethod
    def _parse_tochi_kenpei_youseki(cls, specs: dict) -> tuple[str, str]:
        empty = {"", "-", "－", "―"}
        k = str(specs.get("建ぺい率", "") or specs.get("建蔽率", "")).strip()
        y = str(specs.get("容積率", "")).strip()
        if k not in empty and y not in empty:
            return k, y

        keys = ("建蔽率/容積率", "建ぺい率/容積率", "建蔽率／容積率", "建ぺい率／容積率", "建ぺい率・容積率", "建蔽率・容積率")
        comp = next((str(specs[key]) for key in keys if specs.get(key)), "")
        ratios = cls._extract_ratios_from_text(comp) if comp else []

        final_k = k
        if final_k in empty and ratios:
            final_k = f"{ratios[0]}%"

        final_y = y
        if final_y in empty and len(ratios) >= 2:
            final_y = f"{ratios[1]}%"

        return final_k, final_y

    def _parseHikiwatashi(self, response, specs=None):
        return super()._parseHikiwatashi(response, specs)

    def _parseTransport1(self, response, specs=None):
        return super()._parseTransport1(response, specs)

    def _parseGenkyo(self, response, specs=None):
        return super()._parseGenkyo(response, specs)

    def _parsePropertyName(self, response, specs=None):
        return super()._parsePropertyName(response, specs)

    def _parseMaguchi(self, response, specs=None):
        return super()._parseMaguchi(response, specs)

    def _parseCurrentStatus(self, response, specs=None):
        return super()._parseCurrentStatus(response, specs)


    def _parseTochiMenseki(self, response, specs=None):
        return super()._parseTochiMenseki(response, specs)

    def _parseKenpei(self, response, specs=None):
        return super()._parseKenpei(response, specs)

    def _parseYouseki(self, response, specs=None):
        return super()._parseYouseki(response, specs)

    def _parseChimoku(self, response, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("地目", "") or super()._parseChimoku(response, specs)

    def _parseSetsudou(self, response, specs=None) -> str:
        return super()._parseSetsudou(response, specs)

    def _parseRights(self, response, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("権利", "") or specs.get("土地権利", "") or super()._parseRights(response, specs)

    def _parseYoutoChiiki(self, response, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("用途地域", "") or super()._parseYoutoChiiki(response, specs)

    property_type = 'tochi'

    def createEntity(self):
        return AthomeTochi()

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        item = super()._parsePropertyDetailPage(item, response)
        specs = self._get_specs_table(response)

        # 土地面積
        item.tochiMensekiStr = (
            specs.get("土地面積", "")
            or specs.get("区画面積", "")
            or specs.get("敷地面積", "")
            or specs.get("公簿面積", "")
            or specs.get("実測面積", "")
            or specs.get("面積", "")
            or self.get_tochi_menseki_str(response)
        )
        if not item.tochiMensekiStr:
            for k, v in specs.items():
                k_str = str(k)
                if "面積" in k_str and ("土地" in k_str or "敷地" in k_str or "区画" in k_str) and v and str(v).strip() not in ("-", "－", "―"):
                    item.tochiMensekiStr = str(v)
                    break
        if item.tochiMensekiStr:
            item.tochiMenseki = converter.parse_menseki(item.tochiMensekiStr)
        if not item.tochiMenseki or float(item.tochiMenseki) <= 0:
            raise SkipPropertyException(
                f"AthomeTochi missing land area skipped: {getattr(item, 'pageUrl', '')}",
                permanent=True,
            )

        # 用途地域・建容
        item.youtoChiiki = self._parseYoutoChiiki(response, specs)
        k_val, y_val = self._parse_tochi_kenpei_youseki(specs)
        item.kenpeiStr = k_val
        item.kenpei = converter.parse_ratio(k_val)
        item.yousekiStr = y_val
        item.youseki = converter.parse_ratio(y_val)

        item.chimoku = self._parseChimoku(response, specs)
        item.setsudou = self._parseSetsudou(response, specs)
        self._athome_apply_road_specs(item, specs)

        return item
