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
MIZUHO_TOP_TIMEOUT_MS = 35000
MIZUHO_PAGE_TIMEOUT_MS = 45000
_BLOCKED_PLAYWRIGHT_RESOURCE_TYPES = frozenset({"image", "media", "font"})


async def _warmup_mizuho_top_page(page, timeout_ms: int = MIZUHO_TOP_TIMEOUT_MS) -> None:
    """Establish cookies on the top page; fall back to direct target navigation on timeout."""
    try:
        await page.goto(
            MIZUHO_BASE_URL,
            wait_until="domcontentloaded",
            timeout=timeout_ms,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "MizuhoBypass: Top page warmup failed (timeout=%dms): %s; proceeding directly to target URL",
            timeout_ms,
            exc,
        )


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


def normalize_mizuho_url(url: str) -> str:
    """みずほ不動産販売のURLを最新・正規形式に補正する。"""
    if not url:
        return url
    u = url.strip()
    u = re.sub(r"/type_House(/|$)", r"/type_Kodate\1", u)
    u = re.sub(r"/type_Land(/|$)", r"/type_Tochi\1", u)
    u = re.sub(r"/(pref_\d+)/list/?$", r"/\1/", u)
    if "investors/search/area/all_apartment-building-dormitory-office-store-warehouse-factory-land-other" in u:
        u = "https://www.mizuho-re.co.jp/investors/search/area/all_apartment-building-dormitory-factory-mansion-office-others/part_mansion-office-others/area_11-12-13-14-15-16-17-18-19-1a-1b-21-22-23-24-25-26-27-28-29-2a-2b-2c-31/list/"
    return u


def is_mizuho_area_page(url: str) -> bool:
    """都道府県エリア選択画面（市区町村展開が必要な画面）かを判定する。"""
    if not url:
        return False
    norm = normalize_mizuho_url(url)
    return "/buyers/search/area/type_" in norm and "/pref_" in norm and "/city_" not in norm and not norm.rstrip("/").endswith("/list")


def extract_city_links_with_counts(html_text: str, base_url: str = "https://www.mizuho-re.co.jp") -> list[tuple[str, int]]:
    """エリア選択画面HTMLから市区町村リンクと物件件数を抽出し、件数降順でソートして返却する。"""
    if not html_text or not isinstance(html_text, (str, bytes)):
        return []
    import bs4

    soup = bs4.BeautifulSoup(html_text, "html.parser")
    cities: list[tuple[str, int]] = []
    seen: set[str] = set()
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if "city_" in href and "/list/" in href:
            full_url = href if href.startswith("http") else (base_url.rstrip("/") + "/" + href.lstrip("/"))
            if full_url in seen:
                continue
            seen.add(full_url)
            txt = a.get_text(strip=True)
            m = re.search(r"\((\d+)件\)", txt)
            cnt = int(m.group(1)) if m else 0
            cities.append((full_url, cnt))
    cities.sort(key=lambda x: x[1], reverse=True)
    return cities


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


def _filter_and_resolve_mizuho_hrefs(hrefs: list[str]) -> list[str]:
    base_url = "https://www.mizuho-re.co.jp"
    excluded_keywords = ("/comparison/", "/history/", "/favorite/")
    links: list[str] = []
    for href in hrefs:
        if not href or href.startswith("javascript:"):
            continue
        h_lower = href.lower()
        if any(kw in h_lower for kw in excluded_keywords):
            continue
        if href.startswith("/"):
            full_url = base_url + href
        elif href.startswith("http"):
            full_url = href
        else:
            continue
        if any(kw in full_url.lower() for kw in excluded_keywords):
            continue
        if full_url not in links:
            links.append(full_url)
    return links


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
            if (h.includes('/comparison/') || h.includes('/history/') || h.includes('/favorite/')) return;
            if (
                /\\/property\\/\\d{4,}/.test(h) ||
                /\\/buyers\\/detail\\/\\d{4,}/.test(h) ||
                /\\/investors\\/detail\\/\\d{4,}/.test(h) ||
                /\\/buyers\\/bukken\\/\\d{4,}/.test(h) ||
                /\\/buyers\\/[a-z0-9_-]*\\d{4,}/.test(h) ||
                /\\/investors\\/[a-z0-9_-]*\\d{4,}/.test(h)
            ) {
                links.push(href);
            }
        });
        return links;
    }""")

    links = _filter_and_resolve_mizuho_hrefs(hrefs)
    logger.info(
        "MizuhoBypass: Successfully extracted %d detailed links via Playwright.",
        len(links),
    )
    return links


async def get_mizuho_links(url: str, limit: Optional[int] = None) -> list:
    """一覧が WAF で取れない場合に備え、公式 sitemap を先に試し、次に Playwright 一覧を試す。

    limit=None: production-scale sitemap fetch. Smoke callers may pass a small limit.
    """
    url = normalize_mizuho_url(url)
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


async def _safe_close_playwright(context, browser) -> None:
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


async def _is_page_waf_blocked(page, response) -> bool:
    final_title = await page.title()
    final_status = response.status if response else None
    return final_status == 403 or "403" in (final_title or "")


async def _safe_page_content(page) -> str:
    try:
        content_res = page.content()
        if asyncio.iscoroutine(content_res) or hasattr(content_res, "__await__"):
            content_res = await content_res
        if isinstance(content_res, str):
            return content_res
        if isinstance(content_res, bytes):
            return content_res.decode("utf-8", errors="replace")
        return str(content_res or "")
    except Exception:  # noqa: BLE001
        return ""


async def _process_area_page_cities(
    page, cities: list[tuple[str, int]], limit: int | None = None
) -> list[str]:
    links: list[str] = []
    for city_url, cnt in cities:
        if cnt == 0 and limit is not None and links:
            continue
        try:
            city_resp = await page.goto(
                city_url, wait_until="domcontentloaded", timeout=MIZUHO_PAGE_TIMEOUT_MS
            )
            await page.wait_for_timeout(800)
            c_links = await _extract_links_from_page(page, city_resp)
            for cl in c_links:
                if cl not in links:
                    links.append(cl)
            if limit is not None and len(links) >= limit:
                break
        except Exception as city_err:  # noqa: BLE001
            logger.warning(
                "MizuhoBypass: Failed to load city page %s: %s", city_url, city_err
            )
    return links


async def _handle_mizuho_area_page(page, response, url: str, limit: int | None = None) -> list[str]:
    try:
        await page.wait_for_selector("a[href*='city_']", timeout=10000)
    except Exception as exc:  # noqa: BLE001
        logger.debug("MizuhoBypass: wait_for_selector city_ timed out: %s", exc)
    page_html = await _safe_page_content(page)
    cities = extract_city_links_with_counts(page_html)
    if cities:
        logger.info("MizuhoBypass: Found %d cities on area page %s", len(cities), url)
        return await _process_area_page_cities(page, cities, limit=limit)
    return await _extract_links_from_page(page, response)


async def _reload_mizuho_list_page(page, url: str) -> list[str]:
    logger.warning("MizuhoBypass: 0 links after first load; reloading in-session...")
    await page.wait_for_timeout(3000)
    await _warmup_mizuho_top_page(page)
    await page.wait_for_timeout(1500)
    response = await page.goto(url, wait_until="domcontentloaded", timeout=MIZUHO_PAGE_TIMEOUT_MS)
    await page.wait_for_timeout(2000)
    await page.evaluate("window.scrollTo(0, 600)")
    await page.wait_for_timeout(800)
    return await _extract_links_from_page(page, response)


async def _handle_mizuho_standard_page(page, response, url: str, limit: int | None = None) -> list[str]:
    logger.info("MizuhoBypass: Executing fake mouse movement and scroll...")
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
        page_html = await _safe_page_content(page)
        cities = extract_city_links_with_counts(page_html)
        if cities:
            logger.info("MizuhoBypass: Fallback expanding %d cities on %s", len(cities), url)
            links = await _process_area_page_cities(page, cities, limit=limit)
    if not links:
        links = await _reload_mizuho_list_page(page, url)
    return links


async def _extract_links_from_target_page(page, response, url: str, limit: int | None = None) -> list[str]:
    if is_mizuho_area_page(url):
        return await _handle_mizuho_area_page(page, response, url, limit=limit)
    return await _handle_mizuho_standard_page(page, response, url, limit=limit)


async def _try_sitemap_fallback(url: str, limit: int | None = None) -> list[str]:
    try:
        logger.info("MizuhoBypass: 0 links from Playwright. Falling back to official detail sitemaps...")
        fallback_limit = max(1, int(limit)) if limit is not None else None
        return await get_mizuho_links_from_sitemap(url, limit=fallback_limit)
    except Exception as exc:  # noqa: BLE001
        logger.warning("MizuhoBypass: Sitemap fallback failed: %s", exc)
        return []


async def _get_mizuho_links_once(url: str, limit: int | None = None) -> list:
    url = normalize_mizuho_url(url)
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
                await _warmup_mizuho_top_page(page)
                await page.wait_for_timeout(800)
                await page.mouse.move(200, 200)
                await page.wait_for_timeout(200)

                logger.info("MizuhoBypass: Navigating to target page: %s", url)
                response = await page.goto(
                    url, wait_until="domcontentloaded", timeout=MIZUHO_PAGE_TIMEOUT_MS
                )
                await page.wait_for_timeout(1000)

                links = await _extract_links_from_target_page(page, response, url, limit=limit)
                if not links:
                    waf_blocked = await _is_page_waf_blocked(page, response)
            finally:
                await _safe_close_playwright(context, browser)
    except Exception as e:  # noqa: BLE001
        from package.parser.baseParser import ServerBusyException
        if isinstance(e, ServerBusyException):
            raise
        logger.exception("MizuhoBypass: Error during Playwright operation: %s", e)
    if not links:
        links = await _try_sitemap_fallback(url, limit=limit)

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
                await _warmup_mizuho_top_page(page)
                await page.wait_for_timeout(1000)
                response = await page.goto(
                    url, wait_until="domcontentloaded", timeout=MIZUHO_PAGE_TIMEOUT_MS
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
