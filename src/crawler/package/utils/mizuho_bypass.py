import asyncio
import logging
import re
from typing import Optional

import aiohttp

_CURL_CFFI_IMPERSONATE = "chrome124"
_CURL_CFFI_TIMEOUT_SEC = 15


def async_playwright():
    from playwright.async_api import async_playwright as _impl
    return _impl()


logger = logging.getLogger(__name__)

MIZUHO_BASE_URL = "https://www.mizuho-re.co.jp/"
_BLOCKED_PLAYWRIGHT_RESOURCE_TYPES = frozenset({"image", "media", "font"})


def _route_block_heavy_assets(route):
    if route.request.resource_type in _BLOCKED_PLAYWRIGHT_RESOURCE_TYPES:
        return route.abort()
    return route.continue_()

# Official detail sitemaps (robots.txt → sitemap_all.xml). WAF-safe discovery.
_SITEMAP_BY_KIND = {
    "house": ("https://www.mizuho-re.co.jp/sitemap_detail_house.xml",),
    "kodate": ("https://www.mizuho-re.co.jp/sitemap_detail_house.xml",),
    "mansion": ("https://www.mizuho-re.co.jp/sitemap_detail_mansion.xml",),
    "tochi": ("https://www.mizuho-re.co.jp/sitemap_detail_land.xml",),
    "land": ("https://www.mizuho-re.co.jp/sitemap_detail_land.xml",),
    "investment": (
        "https://www.mizuho-re.co.jp/sitemap_detail_kubun.xml",
        "https://www.mizuho-re.co.jp/sitemap_detail_whole.xml",
    ),
}


def infer_mizuho_sitemap_kind(url_or_type: str) -> str:
    """Map list URL or property_type to sitemap kind."""
    text = (url_or_type or "").lower()
    if "invest" in text:
        return "investment"
    if "house" in text or "kodate" in text:
        return "house"
    if "tochi" in text or "land" in text:
        return "land"
    if "mansion" in text:
        return "mansion"
    return "mansion"


def parse_mizuho_sitemap_locs(xml_text: str) -> list[str]:
    """Extract <loc> URLs from a Mizuho detail sitemap document.

    Regex-only (no xml.etree) to avoid XXE and satisfy defused-xml policy.
    """
    if not xml_text:
        return []
    locs = re.findall(r"<loc>\s*(https?://[^<\s]+)\s*</loc>", xml_text)
    seen: set[str] = set()
    out: list[str] = []
    for raw in locs:
        if "/property/" not in raw:
            continue
        url = raw if raw.endswith("/") else raw + "/"
        if url not in seen:
            seen.add(url)
            out.append(url)
    return out


def _sync_curl_cffi_get(url: str) -> tuple[int, str]:
    from curl_cffi import requests as curl_requests

    resp = curl_requests.get(
        url, impersonate=_CURL_CFFI_IMPERSONATE, timeout=_CURL_CFFI_TIMEOUT_SEC
    )
    return int(resp.status_code), resp.text


async def fetch_mizuho_via_curl_cffi(url: str) -> tuple[int | None, str]:
    """Fetch a Mizuho URL using curl_cffi browser TLS impersonation (Akamai bypass)."""
    try:
        return await asyncio.to_thread(_sync_curl_cffi_get, url)
    except Exception as exc:  # noqa: BLE001
        logger.warning("MizuhoBypass: curl_cffi fetch failed %s: %s", url, exc)
        return None, ""


async def _fetch_sitemap_text(session: aiohttp.ClientSession, sm_url: str) -> str | None:
    status, text = await fetch_mizuho_via_curl_cffi(sm_url)
    if status == 200 and text:
        return text
    if status is not None:
        logger.warning(
            "MizuhoBypass: curl_cffi sitemap HTTP %s for %s; falling back to aiohttp",
            status,
            sm_url,
        )
    try:
        async with session.get(sm_url, ssl=True) as resp:
            if resp.status != 200:
                logger.warning(
                    "MizuhoBypass: sitemap HTTP %s for %s",
                    resp.status,
                    sm_url,
                )
                return None
            return await resp.text(errors="replace")
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "MizuhoBypass: sitemap fetch failed %s: %s", sm_url, exc
        )
        return None


def _extend_collected(
    collected: list[str], locs: list[str], limit: Optional[int]
) -> None:
    for loc in locs:
        if loc not in collected:
            collected.append(loc)
        if limit is not None and len(collected) >= limit:
            return


async def get_mizuho_links_from_sitemap(
    kind_or_url: str, limit: Optional[int] = None
) -> list[str]:
    """Fetch official detail sitemap(s) for the property kind (aiohttp, no PW)."""
    kind = infer_mizuho_sitemap_kind(kind_or_url)
    sitemap_urls = _SITEMAP_BY_KIND.get(kind, _SITEMAP_BY_KIND["mansion"])
    collected: list[str] = []
    timeout = aiohttp.ClientTimeout(total=15)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            for sm_url in sitemap_urls:
                if limit is not None and len(collected) >= limit:
                    break
                text = await _fetch_sitemap_text(session, sm_url)
                if not text:
                    continue
                _extend_collected(collected, parse_mizuho_sitemap_locs(text), limit)
    except Exception as exc:  # noqa: BLE001
        logger.warning("MizuhoBypass: sitemap session failed: %s", exc)
        return []
    logger.info(
        "MizuhoBypass: sitemap kind=%s yielded %d links", kind, len(collected)
    )
    return collected if limit is None else collected[:limit]


def _check_page_errors(title: str, status: int | None, current_url: str = "") -> None:
    if status in (502, 503, 504) or "503" in title or "Service Unavailable" in title:
        from package.parser.baseParser import ServerBusyException
        raise ServerBusyException(f"Mizuho site temporarily unavailable ({status or '503'}): {title}")

    # 店舗情報やお知らせページへ強制転送された場合を検知
    url_lower = (current_url or "").lower()
    if ("/shop" in url_lower or "/branch" in url_lower or "/news" in url_lower or "/notice" in url_lower) and not ("/property/" in url_lower or "/buyers/" in url_lower or "/investors/" in url_lower):
        logger.warning("MizuhoBypass: Redirected away to shop/news page (%s, title=%s)", current_url, title)


async def _extract_links_from_page(page, response) -> list:
    title = await page.title()
    status = response.status if response else None
    raw_url = getattr(page, "url", "")
    current_url = raw_url if isinstance(raw_url, str) else str(raw_url)
    if not isinstance(raw_url, str):
        current_url = ""
    logger.info(
        "MizuhoBypass: Page loaded. URL: %s, Title: %s, Status: %s",
        current_url,
        title,
        status or "None",
    )
    _check_page_errors(title, status, current_url)

    if "403" in title or status == 403:
        logger.error("MizuhoBypass: Got blocked with 403!")
        return []

    hrefs = await page.evaluate("""() => {
        const links = [];
        document.querySelectorAll('a').forEach(a => {
            const href = a.getAttribute('href');
            if (!href) return;
            const h = href.toLowerCase();
            if (
                h.includes('/property/') ||
                h.includes('/buyers/detail/') ||
                h.includes('/investors/detail/') ||
                h.includes('/buyers/bukken/') ||
                /\\/buyers\\/[a-z0-9_-]*\\d{4,}/.test(h)
            ) {
                links.push(href);
            }
        });
        return links;
    }""")

    base_url = "https://www.mizuho-re.co.jp"
    links = []
    for href in hrefs:
        if href.startswith("/"):
            full_url = base_url + href
        elif href.startswith("http"):
            full_url = href
        else:
            continue
        if full_url not in links:
            links.append(full_url)

    logger.info(
        "MizuhoBypass: Successfully extracted %d detailed links via Playwright.",
        len(links),
    )
    return links


async def get_mizuho_links(url: str, limit: Optional[int] = None) -> list:
    """一覧が WAF で取れない場合に備え、公式 sitemap を先に試し、次に Playwright 一覧を試す。

    limit=None: production-scale sitemap fetch. Smoke callers may pass a small limit.
    """
    logger.info("MizuhoBypass: Initializing discovery for URL: %s", url)
    kind = infer_mizuho_sitemap_kind(url)
    sitemap_limit = max(1, int(limit)) if limit is not None else None
    sitemap_links = await get_mizuho_links_from_sitemap(kind, limit=sitemap_limit)
    if sitemap_links:
        logger.info(
            "MizuhoBypass: Using official sitemap (%d links) for kind=%s",
            len(sitemap_links),
            kind,
        )
        return sitemap_links
    logger.warning(
        "MizuhoBypass: sitemap empty for kind=%s; falling back to Playwright list",
        kind,
    )
    links = await _get_mizuho_links_once(url, limit=sitemap_limit)
    if limit is not None:
        return links[: max(1, int(limit))]
    return links


async def _get_mizuho_links_once(url: str, limit: int | None = None) -> list:
    links = []
    waf_blocked = False
    browser = None
    context = None
    try:
        async with async_playwright() as p:
            try:
                from package.utils.playwright_utils import build_chromium_launch_kwargs

                browser = await p.chromium.launch(
                    **build_chromium_launch_kwargs(
                        p.chromium,
                        headless=False,
                        args=[
                            "--headless=new",
                            "--disable-blink-features=AutomationControlled",
                            "--no-sandbox",
                            "--disable-setuid-sandbox",
                            "--disable-dev-shm-usage",
                        ],
                    )
                )
                context = await browser.new_context(
                    user_agent=(
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
                    ),
                    locale="ja-JP",
                    timezone_id="Asia/Tokyo",
                    viewport={"width": 1280, "height": 800},
                )
                await context.add_init_script("""
                    Object.defineProperty(navigator, 'webdriver', {
                        get: () => undefined
                    });
                    Object.defineProperty(navigator, 'languages', {
                        get: () => ['ja-JP', 'ja', 'en-US', 'en']
                    });
                    Object.defineProperty(navigator, 'plugins', {
                        get: () => [1, 2, 3, 4, 5]
                    });
                    window.chrome = {
                        runtime: {},
                        loadTimes: function() {},
                        csi: function() {},
                        app: {}
                    };
                """)

                page = await context.new_page()
                await page.route("**/*", _route_block_heavy_assets)
                await page.set_extra_http_headers(
                    {
                        "Accept": (
                            "text/html,application/xhtml+xml,application/xml;q=0.9,"
                            "image/avif,image/webp,image/apng,*/*;q=0.8,"
                            "application/signed-exchange;v=b3;q=0.7"
                        ),
                        "Accept-Language": "ja,en-US;q=0.9,en;q=0.8",
                        "Accept-Encoding": "gzip, deflate, br",
                        "Connection": "keep-alive",
                        "Upgrade-Insecure-Requests": "1",
                    }
                )

                logger.info(
                    "MizuhoBypass: Navigating to top page first to establish cookies..."
                )
                await page.goto(
                    MIZUHO_BASE_URL,
                    wait_until="domcontentloaded",
                    timeout=15000,
                )
                await page.wait_for_timeout(800)
                await page.mouse.move(200, 200)
                await page.wait_for_timeout(200)

                logger.info("MizuhoBypass: Navigating to target list page...")
                response = await page.goto(
                    url, wait_until="domcontentloaded", timeout=20000
                )
                await page.wait_for_timeout(1500)

                logger.info(
                    "MizuhoBypass: Executing fake mouse movement and scroll..."
                )
                await page.mouse.move(100, 100)
                await page.wait_for_timeout(200)
                await page.mouse.move(300, 400)
                await page.wait_for_timeout(200)
                await page.evaluate("window.scrollTo(0, 500)")
                await page.wait_for_timeout(400)
                await page.evaluate("window.scrollTo(0, 0)")
                await page.wait_for_timeout(400)

                links = await _extract_links_from_page(page, response)
                if not links:
                    logger.warning(
                        "MizuhoBypass: 0 links after first load; reloading in-session..."
                    )
                    await page.wait_for_timeout(3000)
                    await page.goto(
                        MIZUHO_BASE_URL,
                        wait_until="domcontentloaded",
                        timeout=15000,
                    )
                    await page.wait_for_timeout(1500)
                    response = await page.goto(
                        url, wait_until="domcontentloaded", timeout=20000
                    )
                    await page.wait_for_timeout(2000)
                    await page.evaluate("window.scrollTo(0, 600)")
                    await page.wait_for_timeout(800)
                    links = await _extract_links_from_page(page, response)
                if not links:
                    final_title = await page.title()
                    final_status = response.status if response else None
                    if final_status == 403 or "403" in (final_title or ""):
                        waf_blocked = True
            finally:
                if context:
                    try:
                        await context.close()
                    except Exception as close_error:  # noqa: BLE001
                        logger.debug(
                            "MizuhoBypass: Failed to close context: %s",
                            close_error,
                            exc_info=True,
                        )
                if browser:
                    try:
                        await browser.close()
                    except Exception as close_error:  # noqa: BLE001
                        logger.debug(
                            "MizuhoBypass: Failed to close browser: %s",
                            close_error,
                            exc_info=True,
                        )
    except Exception as e:  # noqa: BLE001
        from package.parser.baseParser import ServerBusyException
        if isinstance(e, ServerBusyException):
            raise
        logger.exception("MizuhoBypass: Error during Playwright operation: %s", e)
    if not links:
        try:
            logger.info("MizuhoBypass: 0 links from Playwright. Falling back to official detail sitemaps...")
            fallback_limit = max(1, int(limit)) if limit is not None else None
            links = await get_mizuho_links_from_sitemap(url, limit=fallback_limit)
        except Exception as exc:  # noqa: BLE001
            logger.warning("MizuhoBypass: Sitemap fallback failed: %s", exc)

    if not links and waf_blocked:
        from package.parser.baseParser import ServerBusyException

        raise ServerBusyException(
            f"MizuhoBypass: Akamai WAF 403 blocked sitemap and Playwright list for {url}"
        )

    return links


def interpret_mizuho_detail_fetch(url: str, status, title, html_text: str) -> bytes:
    """Playwright詳細取得結果を bytes / 終了 / エラーへ正規化する（単体テスト用に分離）。"""
    from package.parser.baseParser import ListingEndedException

    logger.info(
        "MizuhoBypass: Detail loaded. Title=%r Status=%s", title, status
    )
    if status == 403 or "403" in (title or ""):
        raise RuntimeError(f"MizuhoBypass: WAF blocked detail ({status}): {url}")
    if status in (404, 410):
        logger.warning("MizuhoBypass: Listing ended HTTP %s for %s", status, url)
        raise ListingEndedException(
            f"MizuhoBypass: Listing ended HTTP {status} for {url}"
        )
    if status and status >= 400:
        raise RuntimeError(f"MizuhoBypass: Detail HTTP {status} for {url}")
    return (html_text or "").encode("utf-8", errors="replace")


async def get_mizuho_page_html(url: str) -> bytes:
    """WAF回避用: Playwrightで詳細ページHTMLを取得する（403/404偽装時のフォールバック）。"""
    from package.parser.baseParser import ListingEndedException

    logger.info("MizuhoBypass: Fetching detail HTML via Playwright: %s", url)
    browser = None
    context = None
    try:
        async with async_playwright() as p:
            try:
                from package.utils.playwright_utils import build_chromium_launch_kwargs

                browser = await p.chromium.launch(
                    **build_chromium_launch_kwargs(
                        p.chromium,
                        headless=False,
                        args=[
                            "--headless=new",
                            "--disable-blink-features=AutomationControlled",
                            "--no-sandbox",
                            "--disable-setuid-sandbox",
                            "--disable-dev-shm-usage",
                        ],
                    )
                )
                context = await browser.new_context(
                    user_agent=(
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                        "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
                    ),
                    locale="ja-JP",
                    timezone_id="Asia/Tokyo",
                    viewport={"width": 1280, "height": 800},
                )
                await context.add_init_script("""
                    Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
                """)
                page = await context.new_page()
                await page.route("**/*", _route_block_heavy_assets)
                await page.goto(
                    MIZUHO_BASE_URL,
                    wait_until="domcontentloaded",
                    timeout=20000,
                )
                await page.wait_for_timeout(1000)
                response = await page.goto(
                    url, wait_until="domcontentloaded", timeout=30000
                )
                await page.wait_for_timeout(1500)
                status = response.status if response else None
                title = await page.title()
                content = await page.content()
                return interpret_mizuho_detail_fetch(url, status, title, content)
            finally:
                if context:
                    try:
                        await context.close()
                    except Exception as close_error:  # noqa: BLE001
                        logger.debug(
                            "MizuhoBypass: Failed to close context: %s",
                            close_error,
                            exc_info=True,
                        )
                if browser:
                    try:
                        await browser.close()
                    except Exception as close_error:  # noqa: BLE001
                        logger.debug(
                            "MizuhoBypass: Failed to close browser: %s",
                            close_error,
                            exc_info=True,
                        )
    except (RuntimeError, ListingEndedException):
        raise
    except Exception as e:  # noqa: BLE001
        logger.exception("MizuhoBypass: Detail HTML fetch failed: %s", e)
        raise RuntimeError(f"MizuhoBypass: Playwright failed for {url}: {e}") from e
    return b""


# 投資用パーサーとの後方互換性エイリアス
get_mizuho_investment_links = get_mizuho_links
