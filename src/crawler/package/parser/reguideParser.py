import logging
from decimal import Decimal
import re
from typing import Any
import urllib.parse
from bs4 import BeautifulSoup, Tag
from package.api.differential import ListItem
from package.models.reguide import ReguideInvestment
from package.parser.baseParser import (
    AccessBlockedException,
    IncompatiblePropertyTypeException,
    ListingEndedException,
    SkipPropertyException,
)
from package.parser.investmentParser import InvestmentParser
from package.utils.http_client import DEFAULT_HEADERS
from package.utils import converter
from package.utils.selector_loader import SelectorLoader

logger = logging.getLogger(__name__)

DIGIT_REGEX = re.compile(r"(\d+)")
ALLOWED_DOMAIN = "re-guide.jp"
ALLOWED_SUBDOMAIN = ".re-guide.jp"


class ReguideInvestmentParser(InvestmentParser):
    property_type = "investment"
    BASE_URL = "https://www.re-guide.jp"
    MAX_CONSECUTIVE_TIMEOUTS = 5
    REQUEST_TIMEOUT_SEC = 25
    _shared_waf_cookies: dict[str, str] = {}

    @classmethod
    def clear_waf_cookies(cls) -> None:
        cls._shared_waf_cookies.clear()

    @classmethod
    def _store_waf_cookies(cls, cookies: list[dict]) -> None:
        for cookie in cookies:
            domain = str(cookie.get("domain", "")).lower().lstrip(".")
            name = cookie.get("name")
            value = cookie.get("value")
            if name and value is not None and (domain == ALLOWED_DOMAIN or domain.endswith(ALLOWED_SUBDOMAIN)):
                cls._shared_waf_cookies[str(name)] = str(value)

    @classmethod
    def _get_waf_cookies(cls) -> dict[str, str] | None:
        return dict(cls._shared_waf_cookies) if cls._shared_waf_cookies else None

    @staticmethod
    def _is_aws_waf_challenge(data: bytes) -> bool:
        if not data:
            return False
        lower = data[:4096].lower()
        return (
            b"awswafintegration" in lower
            or b"awswafcookiedomainlist" in lower
            or b"window.gokuprops" in lower
        )

    @staticmethod
    def _normalize_playwright_html_charset(content_str: str) -> bytes:
        from package.utils.playwright_utils import normalize_playwright_html_charset

        return normalize_playwright_html_charset(content_str)

    @staticmethod
    async def _reguide_fetch_with_playwright(url: str) -> bytes:
        from playwright.async_api import async_playwright
        from package.utils.playwright_utils import build_chromium_launch_kwargs

        logger.info("Playwright: fetching RE-Guide URL (AWS WAF bypass): %s", url)
        async with async_playwright() as p:
            browser = await p.chromium.launch(
                **build_chromium_launch_kwargs(
                    p.chromium,
                    headless=True,
                    args=[
                        "--disable-blink-features=AutomationControlled",
                        "--no-sandbox",
                        "--disable-setuid-sandbox",
                        "--disable-dev-shm-usage",
                    ],
                )
            )
            try:
                context = await browser.new_context(
                    user_agent=DEFAULT_HEADERS["User-Agent"],
                    locale="ja-JP",
                )
                page = await context.new_page()
                await page.goto(url, wait_until="networkidle", timeout=35000)
                content_str = await page.content()
                lower_content = content_str.lower()
                if (
                    len(content_str) < 2000
                    or "<title></title>" in lower_content
                    or "awswaf" in lower_content
                    or "challenge-container" in lower_content
                ):
                    try:
                        await page.wait_for_selector("h1", timeout=10000)
                    except Exception:
                        await page.wait_for_timeout(4000)
                    content_str = await page.content()
                ReguideInvestmentParser._store_waf_cookies(await context.cookies())
            finally:
                await browser.close()
        return ReguideInvestmentParser._normalize_playwright_html_charset(content_str)

    @classmethod
    async def _handle_response_data(cls, resp, url: str, attempt: int, max_attempts: int) -> bytes | None:
        if resp.status in (200, 202):
            data = await resp.read()
            if resp.status == 202 or cls._is_aws_waf_challenge(data):
                logger.warning(
                    "RE-Guide AWS WAF challenge detected (status=%d, %d bytes) for %s on attempt %d",
                    resp.status,
                    len(data),
                    url,
                    attempt + 1,
                )
                return None
            if len(data) >= 200:
                return data
            logger.warning(
                "RE-Guide short response (%d bytes) for %s on attempt %d",
                len(data),
                url,
                attempt + 1,
            )
            return None
        if resp.status == 404:
            raise ListingEndedException(f"RE-Guide 404 Listing Ended: {url}")
        if resp.status == 403:
            logger.warning("RE-Guide 403 Forbidden for %s on attempt %d", url, attempt + 1)
            if attempt == max_attempts - 1:
                raise AccessBlockedException(f"RE-Guide 403 Forbidden: {url}")
            return None
        logger.warning(
            "RE-Guide unexpected status %d for %s on attempt %d",
            resp.status,
            url,
            attempt + 1,
        )
        return None

    async def _try_playwright_waf_fallback(self, url: str) -> bytes | None:
        try:
            pw_data = await self._reguide_fetch_with_playwright(url)
            if pw_data and not self._is_aws_waf_challenge(pw_data):
                self._last_charset = "utf-8"
                return pw_data
        except Exception as pw_exc:
            logger.warning("RE-Guide Playwright fallback failed for %s: %s", url, pw_exc)
        return None

    def _build_request_kwargs(self, headers: dict, timeout) -> dict:
        req_kwargs = {"headers": headers, "timeout": timeout}
        waf_cookies = self._get_waf_cookies()
        if waf_cookies:
            req_kwargs["cookies"] = waf_cookies
        return req_kwargs

    async def _getContent(self, session, url: str) -> bytes:
        headers = dict(DEFAULT_HEADERS)
        max_attempts = 3
        import asyncio
        import aiohttp
        for attempt in range(max_attempts):
            try:
                timeout = aiohttp.ClientTimeout(total=self.REQUEST_TIMEOUT_SEC, connect=10, sock_read=20)
                async with session.get(url, **self._build_request_kwargs(headers, timeout)) as resp:
                    if resp.status == 202:
                        pw_data = await self._try_playwright_waf_fallback(url)
                        if pw_data is not None:
                            return pw_data
                        break
                    data = await self._handle_response_data(resp, url, attempt, max_attempts)
                    if data is not None:
                        self._last_charset = "euc-jp"
                        return data
            except (ListingEndedException, AccessBlockedException):
                raise
            except Exception as e:
                logger.warning("RE-Guide fetch attempt %d failed for %s: %s", attempt + 1, url, e)
            if attempt < max_attempts - 1:
                await asyncio.sleep(2.0 * (attempt + 1))
        return await super()._getContent(session, url)

    def __init__(self, params=None):
        super().__init__()
        self.selectors = SelectorLoader.load("reguide", self.property_type)

    @staticmethod
    def _is_current_page_li(li) -> bool:
        return not li.find("a") and bool(re.match(r"^\[\d+\]$", li.get_text(strip=True)))

    @staticmethod
    def _extract_page_link_href(li) -> str:
        a_tag = li.find("a")
        if not a_tag or not a_tag.get("href"):
            return ""
        href = a_tag["href"]
        decoded_href = urllib.parse.unquote(href)
        if "pager[p]=" in decoded_href and re.match(r"^\[\d+\]$", a_tag.get_text(strip=True)):
            return href
        return ""

    def _is_valid_reguide_url(self, url: str) -> bool:
        parsed = urllib.parse.urlparse(url)
        return (
            parsed.scheme in ("http", "https")
            and (parsed.netloc == ALLOWED_DOMAIN or parsed.netloc.endswith(ALLOWED_SUBDOMAIN))
        )

    async def parseNextPage(self, response: BeautifulSoup) -> str:
        """
        一覧ページから次ページの絶対URLを抽出する。
        ul.pager 内の現在ページ [N] の直後にあるリンクを取得。
        """
        pager_ul = response.select_one("ul.pager")
        if not pager_ul:
            return ""

        lis = pager_ul.find_all("li")
        for i, li in enumerate(lis):
            if not self._is_current_page_li(li):
                continue
            if i + 1 < len(lis):
                href = self._extract_page_link_href(lis[i + 1])
                if href:
                    base_url = getattr(response, "url", None) or f"{self.BASE_URL}/investment/list/"
                    candidate_url = urllib.parse.urljoin(base_url, href)
                    if self._is_valid_reguide_url(candidate_url):
                        return candidate_url
            break
        return ""

    @staticmethod
    def _extract_price_text_from_table(price_table: BeautifulSoup | Tag) -> str:
        ths = [th.get_text(strip=True) for th in price_table.select("th")]
        tds = price_table.select("td")
        for th, td in zip(ths, tds):
            if "価格" in th:
                return td.get_text(strip=True)
        return ""

    @classmethod
    def _extract_card_price(
        cls, card: BeautifulSoup | Tag | Any, cache: dict[Any, Any] | None = None
    ) -> int | None:
        """一覧カードから価格を抽出し、整数円またはNoneを返す"""
        price_table = card.select_one("table.price")
        if price_table:
            price_text = cls._extract_price_text_from_table(price_table)
        else:
            price_el = card.select_one(".price, [class*='price']")
            price_text = price_el.get_text(strip=True) if price_el else ""

        if not price_text:
            return None

        parsed = converter.parse_price(price_text)
        if parsed is None:
            return None
        try:
            val = int(parsed)
            return val if val > 0 else None
        except (ValueError, TypeError):
            return None

    def _extract_detail_url_from_card(self, card: BeautifulSoup | Tag) -> str | None:
        """一覧カードから投資用物件の詳細URLを抽出して検証する"""
        a_tag = card.select_one("a[href*='/investment/']")
        if a_tag is None:
            return None
        href = a_tag.get("href")
        if not href or not isinstance(href, str):
            return None
        abs_url = urllib.parse.urljoin(self.BASE_URL, href)
        parsed = urllib.parse.urlparse(abs_url)
        if (
            parsed.scheme in ("http", "https")
            and (parsed.netloc == ALLOWED_DOMAIN or parsed.netloc.endswith(ALLOWED_SUBDOMAIN))
            and re.match(r"^/investment/(?:\d+|detail/id/[^/]+)/?", parsed.path)
        ):
            return abs_url
        return None

    async def parseRootPage(self, response: BeautifulSoup):
        """
        一覧ページのSoupから詳細ページのListItem(url, price)を順次yieldする。
        """
        container = response.select_one("ul#result_list")
        seen_urls: set[str] = set()

        if container:
            for card in container.select("li"):
                abs_url = self._extract_detail_url_from_card(card)
                if not abs_url or abs_url in seen_urls:
                    continue
                seen_urls.add(abs_url)
                price = self._extract_card_price(card)
                yield ListItem(url=abs_url, price=price)

        # カード走査で拾えなかった残りの詳細URLをextract_detail_urlsで補完
        for url in self.extract_detail_urls(response):
            if url not in seen_urls:
                seen_urls.add(url)
                yield ListItem(url=url)

    def createEntity(self):
        """
        Entity factory for RE-Guide investment property.
        """
        return ReguideInvestment()

    @staticmethod
    def _derive_annual_rent_from_yield(item) -> None:
        if getattr(item, "annualRent", None) or not item.grossYield or not getattr(item, "price", None):
            return
        try:
            gy = Decimal(str(item.grossYield))
            price = Decimal(str(item.price))
            if gy <= 0 or price <= 0:
                return
            rent_val = int(price * gy / Decimal(100))
            if rent_val > 0:
                item.annualRent = rent_val
                if not getattr(item, "monthlyRent", None):
                    item.monthlyRent = rent_val // 12
        except Exception as err:
            logger.debug("RE-Guide yield->rent derive skipped: %s", err)

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        specs = self._get_specs(response)
        price = self._parsePrice(response, specs)
        if price is None:
            raise SkipPropertyException("Price is missing, skipping property")
        item.propertyName = self._parsePropertyName(response, specs)
        item.price = price
        item.priceStr = self._parsePriceStr(response, specs)
        item.address = self._parseAddress(response, specs)
        item.traffic = self._parseTransport1(response, specs)
        self._populateTraffic(item, item.traffic)
        item.grossYield = self._parseGrossYield(response, specs)
        item.annualRent = self._parseAnnualRent(response, specs)
        item.monthlyRent = self._parseMonthlyRent(response, specs)
        self._derive_annual_rent_from_yield(item)
        if not item.grossYield and not item.annualRent and not item.monthlyRent:
            raise IncompatiblePropertyTypeException(
                "RE-Guide investment property missing both yield and rent, skipping"
            )
        item.chikunengetsu = self._parseChikunengetsu(response, specs)
        item.chikunengetsuStr = specs.get("築年月", "")
        item.kouzou = self._parseKouzou(response, specs)
        item.tochiMenseki = self._parseTochiMenseki(response, specs)
        item.tochiMensekiStr = specs.get("土地面積", "")
        item.tatemonoMenseki = self._parseTatemonoMenseki(response, specs)
        item.tatemonoMensekiStr = specs.get("建物面積", "")
        item.genkyo = self._parseGenkyo(response, specs)
        item.currentStatus = self._parseCurrentStatus(response, specs)
        item.tochikenri = self._parseRights(response, specs)
        item.setsudou = self._parseSetsudou(response, specs)
        item.youtoChiiki = self._parseYoutoChiiki(response, specs)
        item.chimoku = self._parseChimoku(response, specs)
        item.hikiwatashi = self._parseHikiwatashi(response, specs)
        return item

    def getCharset(self):
        return getattr(self, "_last_charset", "euc-jp")

    async def getResponseBs(self, session, url: str, charset: str | None = None) -> BeautifulSoup:
        # Defer charset resolution until after _getContent() sets _last_charset
        # (Playwright returns UTF-8 bytes; aiohttp returns EUC-JP bytes).
        return await super().getResponseBs(session, url, charset=None)

    @staticmethod
    def _extract_row_specs(tr, specs: dict) -> None:
        ths = tr.find_all("th")
        tds = tr.find_all("td")
        if len(ths) == len(tds) and len(ths) > 0:
            for th, td in zip(ths, tds):
                key = th.get_text(strip=True)
                val = td.get_text(" ", strip=True)
                if key and val and key not in specs:
                    specs[key] = val
        elif len(ths) == 1 and len(tds) >= 1:
            key = ths[0].get_text(strip=True)
            val = tds[0].get_text(" ", strip=True)
            if key and val and key not in specs:
                specs[key] = val

    def _get_specs(self, response: BeautifulSoup) -> dict[str, str]:
        """
        詳細ページのスペックテーブル (th / td) を辞書化する。
        同一行に複数の th/td ペアが存在するテーブルレイアウトに対応。
        """
        specs: dict[str, str] = {}
        for table in response.find_all("table"):
            for tr in table.find_all("tr"):
                self._extract_row_specs(tr, specs)
        return specs

    def _parsePropertyName(self, response: BeautifulSoup, specs=None) -> str:
        target_specs = specs or self._get_specs(response)
        if target_specs.get("物件名"):
            return target_specs["物件名"]
        h1 = response.find("h1")
        if h1 is not None:
            # Remove badge tags like <span id="new_icon">
            for span in h1.find_all(["span", "img"]):
                span.decompose()
            text = h1.get_text(strip=True)
            if text:
                return text
        return super()._parsePropertyName(response, specs)

    def _parsePrice(self, response: BeautifulSoup, specs=None):
        price_str = self._parsePriceStr(response, specs)
        if not price_str:
            return None
        return converter.parse_price(price_str)

    def _parsePriceStr(self, response: BeautifulSoup, specs=None) -> str:
        target_specs = specs or self._get_specs(response)
        price_str = target_specs.get("価格(税込)", "") or target_specs.get("価格", "")
        if price_str:
            return price_str
        price_el = response.select_one(".price")
        if price_el:
            return price_el.get_text(strip=True)
        return ""

    def _parseAddress(self, response: BeautifulSoup, specs=None) -> str:
        target_specs = specs or self._get_specs(response)
        return target_specs.get("所在地", "") or super()._parseAddress(response, specs)

    def _parseTransport1(self, response: BeautifulSoup, specs=None) -> str:
        target_specs = specs or self._get_specs(response)
        return target_specs.get("交通", "") or super()._parseTransport1(response, specs)

    def _parseGrossYield(self, response: BeautifulSoup, specs=None):
        target_specs = specs or self._get_specs(response)
        yield_str = (
            target_specs.get("満室想定表面利回り", "")
            or target_specs.get("利回り", "")
            or target_specs.get("想定表面利回り", "")
        )
        if not yield_str:
            return None
        match = re.search(r"([\d\.]+)", yield_str)
        if match:
            try:
                return Decimal(match.group(1)).quantize(Decimal("0.01"))
            except Exception:
                return None
        return None

    def _parseAnnualRent(self, response: BeautifulSoup, specs=None):
        target_specs = specs or self._get_specs(response)
        rent_str = target_specs.get("満室想定年間収入", "") or target_specs.get("年間予定賃料収入", "")
        if not rent_str:
            return None
        if "万" in rent_str and "円" in rent_str:
            val = converter._extract_man_yen_part(rent_str.replace(" ", "").split("万"))
            if val is not None:
                return val
        return converter.parse_price(rent_str)

    def _parseMonthlyRent(self, response: BeautifulSoup, specs=None):
        target_specs = specs or self._get_specs(response)
        rent_str = target_specs.get("月額賃料", "") or target_specs.get("月額予定賃料", "") or target_specs.get("賃料", "")
        if not rent_str:
            return None
        return converter.parse_price(rent_str)

    def _parseChikunengetsu(self, response: BeautifulSoup, specs=None):
        target_specs = specs or self._get_specs(response)
        chiku_str = target_specs.get("築年月", "")
        if not chiku_str:
            return None
        return converter.parse_chikunengetsu(chiku_str)

    def _parseKouzou(self, response: BeautifulSoup, specs=None) -> str:
        target_specs = specs or self._get_specs(response)
        return target_specs.get("構造", "") or target_specs.get("建物構造", "")

    def _parseTochiMenseki(self, response: BeautifulSoup, specs=None):
        target_specs = specs or self._get_specs(response)
        tochi_str = target_specs.get("土地面積", "")
        if not tochi_str:
            return None
        return converter.parse_menseki(tochi_str)

    def _parseTatemonoMenseki(self, response: BeautifulSoup, specs=None):
        target_specs = specs or self._get_specs(response)
        tatemono_str = target_specs.get("建物面積", "")
        if not tatemono_str:
            return None
        return converter.parse_menseki(tatemono_str)

    def _parseCurrentStatus(self, response: BeautifulSoup, specs=None):
        target_specs = specs or self._get_specs(response)
        return target_specs.get("現況", "") or super()._parseCurrentStatus(response, specs)

    def _parseGenkyo(self, response: BeautifulSoup, specs=None):
        return self._parseCurrentStatus(response, specs)

    def _parseRights(self, response: BeautifulSoup, specs=None):
        target_specs = specs or self._get_specs(response)
        return target_specs.get("土地権利", "") or target_specs.get("権利", "") or super()._parseRights(response, specs)

    def _parseSetsudou(self, response: BeautifulSoup, specs=None):
        target_specs = specs or self._get_specs(response)
        return target_specs.get("接道状況", "") or target_specs.get("接道", "") or super()._parseSetsudou(response, specs)

    def _parseYoutoChiiki(self, response: BeautifulSoup, specs=None):
        target_specs = specs or self._get_specs(response)
        return target_specs.get("用途地域", "") or super()._parseYoutoChiiki(response, specs)

    def _parseChimoku(self, response: BeautifulSoup, specs=None):
        target_specs = specs or self._get_specs(response)
        return target_specs.get("地目", "") or super()._parseChimoku(response, specs)

    def _parseHikiwatashi(self, response: BeautifulSoup, specs=None):
        target_specs = specs or self._get_specs(response)
        return target_specs.get("引渡時期", "") or target_specs.get("引渡し", "") or super()._parseHikiwatashi(response, specs)

    def extract_detail_urls(self, html_content: str | BeautifulSoup) -> list[str]:
        """
        一覧ページのHTMLから詳細ページの絶対URL一覧を抽出する。
        同一ドメイン (re-guide.jp) のみ許可。
        """
        soup = (
            html_content
            if isinstance(html_content, BeautifulSoup)
            else BeautifulSoup(html_content, "html.parser")
        )
        urls: set[str] = set()
        container = soup.select_one("ul#result_list") or soup
        for a_tag in container.find_all("a", href=True):
            href = a_tag.get("href")
            if not isinstance(href, str) or not href:
                continue
            abs_url = urllib.parse.urljoin(self.BASE_URL, href)
            parsed = urllib.parse.urlparse(abs_url)
            if (
                parsed.scheme in ("http", "https")
                and (parsed.netloc == ALLOWED_DOMAIN or parsed.netloc.endswith(ALLOWED_SUBDOMAIN))
                and re.match(r"^/investment/(?:\d+|detail/id/[^/]+)/?", parsed.path)
            ):
                urls.add(abs_url)
        return sorted(urls)

    def _parseImageUrls(self, response: BeautifulSoup, page_url: str = "") -> list[dict[str, str]]:
        """物件詳細 HTML から画像 URL 候補配列を抽出する。"""
        return self._extract_default_image_urls(response, page_url)
