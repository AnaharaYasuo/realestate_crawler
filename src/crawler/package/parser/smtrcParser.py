from package.utils.road_parser import apply_road_details_to_item
import asyncio
import datetime
import logging
import os
import re
import unicodedata

from bs4 import BeautifulSoup

from package.models.smtrc import SmtrcInvestment, SmtrcKodate, SmtrcMansion, SmtrcTochi
from package.parser.baseParser import (
    InvestmentParserBase,
    KodateParserBase,
    ListItem,
    LoadPropertyPageException,
    MansionParserBase,
    ParserBase,
    ServerBusyException,
    ServerDownException,
    SkipPropertyException,
    TochiParserBase,
)
from package.utils import converter
from package.utils.property_type_detector import PropertyTypeDetector
from package.utils.selector_loader import SelectorLoader

logger = logging.getLogger(__name__)

_SMTRC_PLAYWRIGHT_ARGS = [
    '--disable-blink-features=AutomationControlled',
    '--no-sandbox',
    '--disable-setuid-sandbox',
    '--disable-dev-shm-usage',
    '--disable-infobars',
    '--window-position=0,0',
    '--user-agent=Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
    '(KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36',
]
_SMTRC_STEALTH_INIT = """
    Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
    Object.defineProperty(navigator, 'languages', { get: () => ['ja-JP', 'ja', 'en-US', 'en'] });
    Object.defineProperty(navigator, 'plugins', { get: () => [1, 2, 3, 4, 5] });
    window.chrome = { runtime: {} };
"""


class SmtrcParser(ParserBase):

    def _parseCurrentStatus(self, response, specs=None):
        specs = specs or self._get_specs(response)
        return specs.get("現況", "") or specs.get("現況状況", "")

    def _parseRights(self, response, specs=None):
        specs = specs or self._get_specs(response)
        return specs.get("権利", "") or specs.get("土地権利", "")

    def _parsePropertyName(self, response, specs=None):
        return super()._parsePropertyName(response, specs)

    def _parseTransport1(self, response, specs=None):
        return super()._parseTransport1(response, specs)

    BASE_URL = 'https://smtrc.jp'
    property_type = ''

    def __init__(self, params=None):
        super().__init__()
        self.selectors = SelectorLoader.load('smtrc', self.property_type or 'mansion')

    def getCharset(self):
        return "utf-8"

    def getRootDestUrl(self, link_url):
        if link_url.startswith('http'):
            return link_url
        return self.BASE_URL + link_url

    async def parseNextPage(self, response: BeautifulSoup):
        # ページネーションリンクを探索
        for a in response.find_all("a"):
            text = a.get_text()
            if "次の" in text or "次へ" in text or "next" in text.lower():
                href = a.get("href")
                if href:
                    return self.getRootDestUrl(href)
        return ""

    async def parseRootPage(self, response):
        # 物件一覧ページから詳細リンクを抽出
        detail_links = set()
        for a in response.find_all("a", href=re.compile(r'/detail/CompareDetails')):
            href = a.get("href")
            if href:
                full_url = self.getRootDestUrl(href)
                import urllib.parse
                parsed = urllib.parse.urlparse(full_url)
                query = urllib.parse.parse_qs(parsed.query)
                code = query.get("propertyCode", [""])[0]
                if code:
                    normalized = f"{self.BASE_URL}/detail/CompareDetails?propertyCode={code}&pageId=D010"
                    if normalized not in detail_links:
                        detail_links.add(normalized)
                        price = self._extract_card_price(a)
                        yield ListItem(url=normalized, price=price)

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        item = super()._parsePropertyDetailPage(item, response)

        item.propertyName = self._parsePropertyName(response)
        item.priceStr = self._parsePriceStr(response)
        item.price = self._parsePrice(response)
        item.address = self._parseAddress(response)

        # 住所分割
        if item.address:
            item.address1, item.address2, item.address3 = self._split_address(item.address)

        # 交通情報のパース
        traffic_lines = self._parseTrafficLines(response)
        self._populateTraffic(item, "  ".join(traffic_lines))
        self._applyBusAccess1(item, traffic_lines)

        # 共通テーブルスペック
        specs = self._get_specs(response)
        item.biko = specs.get("備考", "")
        item.genkyo = specs.get("現況", "") or specs.get("現況状況", "")
        item.hikiwatashi = specs.get("引渡時期", "") or specs.get("引渡", "") or specs.get("引渡可能時期", "") or specs.get("引渡し可能年月", "") or specs.get("引渡し年月", "")
        item.tochikenri = specs.get("土地権利", "") or specs.get("権利", "")
        item.torihiki = specs.get("取引態様", "")

        # 築年月（表記揺れ 建築年月 もサポート）
        item.chikunengetsuStr = specs.get("築年月") or specs.get("建築年月", "")
        if item.chikunengetsuStr:
            item.chikunengetsu = converter.parse_chikunengetsu(item.chikunengetsuStr)

        return item

    def _parsePriceStr(self, response: BeautifulSoup, specs=None):
        _ = specs
        price_elem = response.select_one(".price-value, .property-price")
        if price_elem:
            return price_elem.get_text().strip()
        specs = self._get_specs(response)
        return specs.get("価格", "")

    def _parsePrice(self, response: BeautifulSoup, specs=None):
        price_str = self._parsePriceStr(response, specs)
        if price_str:
            return converter.parse_price(price_str)
        return 0

    def _parseAddress(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        return specs.get("所在地", "")

    def _split_address(self, address):
        return super()._split_address(address)

    def _parseTrafficLines(self, response: BeautifulSoup):
        specs = self._get_specs(response)
        traffic_text = specs.get("交通", "")
        if not traffic_text:
            return []
        # 改行や「、」で分割
        lines = []
        for l in re.split(r'[\r\n、]+', traffic_text):
            l = l.strip()
            if l:
                lines.append(l)
        return lines

    @staticmethod
    def _applyBusAccess1(item, traffic_lines: list) -> None:
        """1行目がバス便 (例: 'JR横浜線 淵野辺駅 バス乗車12分桜台二丁目停 徒歩3分') の場合、
        バス乗車分を busWalkMinute1 / busUse1 に、バス停からの徒歩分を railwayWalkMinute1 に設定する。
        (汎用 _populateTraffic は最初の 'N分' = バス乗車分 を徒歩分と誤認するため上書き補正)
        """
        if not traffic_lines:
            return
        line = traffic_lines[0]
        m_bus = re.search(r"バス(?:乗車)?\s*(\d+)\s*分", line)
        if not m_bus:
            return
        item.busUse1 = 1
        item.busWalkMinute1Str = f"{m_bus.group(1)}分"
        item.busWalkMinute1 = int(m_bus.group(1))
        m_walk = re.search(r"(?:徒歩|停歩)\s*(\d+)\s*分", line[m_bus.end():])
        if m_walk:
            item.railwayWalkMinute1Str = f"徒歩{m_walk.group(1)}分"
            item.railwayWalkMinute1 = int(m_walk.group(1))
        else:
            item.railwayWalkMinute1Str = ""
            item.railwayWalkMinute1 = None
        m_stop = re.search(r"分\s*([^\s\d]+?)停", line[m_bus.start():])
        if m_stop:
            item.busStation1 = m_stop.group(1)

    async def _smtrc_fetch_with_playwright(self, url: str) -> bytes:
        from playwright.async_api import async_playwright
        from package.utils.playwright_utils import build_chromium_launch_kwargs

        logger.info("Playwright: fetching smtrc URL with stealth: %s...", url)
        proxy_cfg = self._build_playwright_proxy_config()
        async with async_playwright() as p:
            launch_kwargs = build_chromium_launch_kwargs(
                p.chromium,
                headless=True,
                args=_SMTRC_PLAYWRIGHT_ARGS,
            )
            if proxy_cfg:
                launch_kwargs["proxy"] = proxy_cfg
            browser = await p.chromium.launch(**launch_kwargs)
            try:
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
                    await context.add_init_script(_SMTRC_STEALTH_INIT)
                    page = await context.new_page()
                    await page.route(
                        "**/*",
                        lambda route: route.abort()
                        if route.request.resource_type in ("image", "media", "font")
                        else route.continue_(),
                    )
                    try:
                        await page.goto(url, wait_until="domcontentloaded", timeout=15000)
                        try:
                            await page.wait_for_load_state("networkidle", timeout=2000)
                        except Exception as idle_err:
                            logger.debug("smtrc networkidle skipped: %s", idle_err)
                        await page.wait_for_timeout(500)
                        content_str = await page.content()
                    finally:
                        await page.close()
                finally:
                    await context.close()
            finally:
                await browser.close()
            content_bytes = content_str.encode('utf-8')
            logger.info("Playwright stealth fetch success: %s bytes for smtrc URL: %s", len(content_bytes), url)
            return content_bytes

    @staticmethod
    def _get_smtrc_proxy_url() -> str | None:
        return (
            os.getenv("SMTRC_PROXY_URL", "").strip()
            or os.getenv("RESIDENTIAL_PROXY_URL", "").strip()
            or None
        )

    @classmethod
    def _build_playwright_proxy_config(cls) -> dict[str, str] | None:
        proxy_url = cls._get_smtrc_proxy_url()
        if not proxy_url:
            return None
        import urllib.parse

        parsed = urllib.parse.urlparse(proxy_url)
        if not parsed.scheme or not parsed.hostname:
            return {"server": proxy_url}
        server = f"{parsed.scheme}://{parsed.hostname}"
        if parsed.port:
            server = f"{server}:{parsed.port}"
        cfg: dict[str, str] = {"server": server}
        if parsed.username:
            cfg["username"] = urllib.parse.unquote(parsed.username)
        if parsed.password:
            cfg["password"] = urllib.parse.unquote(parsed.password)
        return cfg

    @classmethod
    def _sync_smtrc_curl_cffi_get(cls, url: str) -> tuple[int, bytes]:
        from curl_cffi import requests as curl_requests

        proxy_url = cls._get_smtrc_proxy_url()
        if proxy_url:
            proxies = {"http": proxy_url, "https": proxy_url}
            for profile in ("chrome124", "chrome120"):
                try:
                    resp = curl_requests.get(url, impersonate=profile, proxies=proxies, timeout=20)
                    if int(resp.status_code) == 200 and len(resp.content) >= 1000:
                        return int(resp.status_code), resp.content
                    logger.warning(
                        "smtrc curl_cffi (%s) via proxy returned HTTP %s (%s bytes) for %s",
                        profile,
                        resp.status_code,
                        len(resp.content),
                        url,
                    )
                except Exception as proxy_exc:  # noqa: BLE001
                    logger.warning("smtrc curl_cffi (%s) via proxy failed for %s: %s", profile, url, proxy_exc)

        last_status, last_content = 0, b""
        for profile in ("chrome124", "chrome120"):
            resp = curl_requests.get(url, impersonate=profile, timeout=15)
            last_status, last_content = int(resp.status_code), resp.content
            if last_status == 200 and len(last_content) >= 1000:
                return last_status, last_content
        return last_status, last_content

    async def _smtrc_fetch_with_curl_cffi(self, url: str) -> bytes:
        try:
            status, body = await asyncio.to_thread(self._sync_smtrc_curl_cffi_get, url)
            if status == 200 and len(body) >= 1000:
                logger.info("smtrc curl_cffi fetch success: %s bytes for %s", len(body), url)
                return body
            logger.warning("smtrc curl_cffi returned HTTP %s (%s bytes) for %s", status, len(body), url)
        except Exception as exc:  # noqa: BLE001
            logger.warning("smtrc curl_cffi fetch failed for %s: %s", url, exc)
        return b""

    async def _smtrc_fallback_fetch(self, url: str, raise_server_busy: bool = False) -> bytes:
        cffi_content = await self._smtrc_fetch_with_curl_cffi(url)
        if len(cffi_content) >= 1000:
            return cffi_content
        pw_content = await self._smtrc_fetch_with_playwright(url)
        if len(pw_content) >= 1000:
            return pw_content
        if raise_server_busy:
            await asyncio.sleep(2.0)
        else:
            logger.warning("smtrc retry Playwright stealth for %s...", url)
        retried_content = await self._smtrc_fetch_with_playwright(url)
        if len(retried_content) >= 1000:
            return retried_content
        if raise_server_busy:
            logger.warning(
                "smtrc Playwright fetch received small content (%s bytes) for %s; graceful skip",
                len(retried_content),
                url,
            )
            raise ServerBusyException(
                f"smtrc WAF challenge or temporary block ({len(retried_content)} bytes) for {url}"
            ) from None
        raise RuntimeError(
            f"smtrc Playwright fetch failed: content size too small ({len(retried_content)} bytes) for {url}"
        )

    @staticmethod
    def _is_smtrc_waf_or_timeout(exc: Exception) -> bool:
        err_str = str(exc).lower()
        return any(
            kw in err_str
            for kw in ["403", "forbidden", "timeout", "server down", "timed out", "clienterror"]
        ) or isinstance(exc, (asyncio.TimeoutError, ServerDownException, LoadPropertyPageException))

    async def _getContent(self, session, url):
        """HTTPリクエストでWAF 403や微小レスポンス（<1000 bytes）が発生した場合、curl_cffi → Playwrightステルス取得にフォールバック"""
        try:
            content = await super()._getContent(session, url)
            if len(content) >= 1000:
                return content
            logger.warning("smtrc small content (%s bytes) detected for %s, trying curl_cffi...", len(content), url)
            return await self._smtrc_fallback_fetch(url, raise_server_busy=False)
        except Exception as e:
            if self._is_smtrc_waf_or_timeout(e):
                logger.warning("smtrc connection/WAF error (%s) detected for %s, trying curl_cffi...", e, url)
                return await self._smtrc_fallback_fetch(url, raise_server_busy=True)
            raise

    def _parseImageUrls(self, response: BeautifulSoup, page_url: str = "") -> list[dict[str, str]]:
        """物件詳細 HTML から画像 URL 候補配列を抽出する。"""
        return self._extract_default_image_urls(response, page_url)

class SmtrcMansionParser(SmtrcParser, MansionParserBase):
    def _parseFloor(self, response, specs=None):
        return super()._parseFloor(response, specs)

    def _parseYouseki(self, response, specs=None):
        return super()._parseYouseki(response, specs)

    def _parseSouKosu(self, response, specs=None):
        return super()._parseSouKosu(response, specs)

    def _parseSenyuMenseki(self, response, specs=None):
        return super()._parseSenyuMenseki(response, specs)

    def _parseHikiwatashi(self, response, specs=None):
        return super()._parseHikiwatashi(response, specs)

    def _parseRights(self, response, specs=None):
        return super()._parseRights(response, specs)

    def _parseTransport1(self, response, specs=None):
        return super()._parseTransport1(response, specs)

    def _parseManagementFee(self, response, specs=None):
        return super()._parseManagementFee(response, specs)

    def _parseMadori(self, response, specs=None):
        return super()._parseMadori(response, specs)

    def _parseGenkyo(self, response, specs=None):
        return super()._parseGenkyo(response, specs)

    def _parseChikunengetsu(self, response, specs=None):
        return super()._parseChikunengetsu(response, specs)

    def _parsePropertyName(self, response, specs=None):
        return super()._parsePropertyName(response, specs)

    def _parseKenpei(self, response, specs=None):
        return super()._parseKenpei(response, specs)

    def _parseKouzou(self, response, specs=None):
        return super()._parseKouzou(response, specs)

    def _parseReserveFund(self, response, specs=None):
        return super()._parseReserveFund(response, specs)

    def _parseYoutoChiiki(self, response, specs=None):
        return super()._parseYoutoChiiki(response, specs)

    def _parseCurrentStatus(self, response, specs=None):
        return super()._parseCurrentStatus(response, specs)

    property_type = 'mansion'

    def createEntity(self):
        return SmtrcMansion()

    @staticmethod
    def _parse_floor_spec(item, kaisu_str: str) -> None:
        if not kaisu_str:
            return
        item.floorType_kai = converter.parse_numeric(kaisu_str)
        chijo_match = re.search(r"地上\s*(\d+)階", kaisu_str)
        if chijo_match:
            item.floorType_chijo = int(chijo_match.group(1))
        chika_match = re.search(r"地下\s*(\d+)階", kaisu_str)
        if chika_match:
            item.floorType_chika = int(chika_match.group(1))

    @staticmethod
    def _parse_kouzou_spec(kouzou: str) -> str:
        if not kouzou:
            return ""
        if "鉄骨鉄筋コンクリート" in kouzou:
            return "ＳＲＣ造"
        if "鉄筋コンクリート" in kouzou:
            return "ＲＣ造"
        if "鉄骨" in kouzou:
            return "Ｓ造"
        if "木造" in kouzou:
            return "木造"
        return ""

    @staticmethod
    def _parse_kyutaishin_spec(chikunengetsu) -> int:
        if not chikunengetsu:
            return 0
        try:
            return 1 if chikunengetsu < datetime.date(1982, 1, 1) else 0
        except Exception:
            return 0

    _MANSION_MARKERS = ("マンション", "タワー", "レジデンス", "コート", "ハイツ", "コーポ", "パレス", "パーク", "ライオンズ")
    _NON_MANSION_MARKERS = ("一戸建", "戸建", "売地", "土地")

    @classmethod
    def _ensure_smtrc_mansion_type(cls, item, specs: dict) -> None:
        pname = str(getattr(item, "propertyName", "") or "")
        shumoku = str(specs.get("物件種目", "") or specs.get("種別", ""))
        combined = f"{pname} {shumoku}"
        if any(nm in combined for nm in cls._NON_MANSION_MARKERS) and not any(
            mm in combined for mm in cls._MANSION_MARKERS
        ):
            raise SkipPropertyException(f"Non-mansion property in SmtrcMansionParser: {getattr(item, 'pageUrl', '')} ({pname})")

    @staticmethod
    def _extract_smtrc_madori(item, specs: dict, response: BeautifulSoup) -> str:
        val = specs.get("間取り", "") or specs.get("間取", "")
        if val:
            return val
        for k, v in specs.items():
            if "間取" in str(k) and v:
                return str(v)
        pname = str(getattr(item, "propertyName", "") or "")
        body_txt = response.get_text(" ", strip=True) if response else ""
        m_madori = re.search(r"\d{1,2}[SLDKＲ]{1,4}|ワンルーム", f"{pname} {body_txt}")
        if m_madori:
            return m_madori.group(0)
        m_no_digit = re.search(r"間取り?\s*([SLDKＲ]{1,4})(?:\s|$)", body_txt)
        return m_no_digit.group(1) if m_no_digit else ""

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        item = super()._parsePropertyDetailPage(item, response)
        specs = self._get_specs(response)
        self._ensure_smtrc_mansion_type(item, specs)

        item.madori = self._extract_smtrc_madori(item, specs, response)
        item.senyuMensekiStr = (
            specs.get("専有面積", "") or specs.get("壁芯面積", "") or specs.get("建物面積", "")
        )
        if item.senyuMensekiStr:
            item.senyuMenseki = converter.parse_menseki(item.senyuMensekiStr)
        if not item.senyuMenseki or float(item.senyuMenseki) <= 0:
            raise SkipPropertyException(f"SmtrcMansion missing senyuMenseki skipped: {getattr(item, 'pageUrl', '')}")

        item.kaisuStr = (
            specs.get("所在階", "")
            or specs.get("所在階/階建", "")
            or specs.get("所在階／階建", "")
            or specs.get("階数", "")
            or specs.get("階建", "")
        )
        if not item.kaisuStr:
            raise SkipPropertyException(f"SmtrcMansion missing kaisuStr skipped: {getattr(item, 'pageUrl', '')}")
        self._parse_floor_spec(item, item.kaisuStr)

        item.balconyMensekiStr = specs.get("バルコニー面積", "")
        item.balconyMenseki = converter.parse_menseki(item.balconyMensekiStr) if item.balconyMensekiStr else None

        item.saikou = specs.get("主要採光面", "") or specs.get("採光", "")
        item.soukosuStr = specs.get("総戸数", "")
        item.soukosu = converter.parse_numeric(item.soukosuStr) if item.soukosuStr else None

        item.kanrihiStr = specs.get("管理費", "") or specs.get("管理費等", "")
        item.kanrihi = converter.parse_yen(item.kanrihiStr) if item.kanrihiStr else None

        item.syuzenTsumitateStr = specs.get("修繕積立金", "")
        item.syuzenTsumitate = converter.parse_yen(item.syuzenTsumitateStr) if item.syuzenTsumitateStr else None

        item.kanriKeitai = specs.get("管理形態", "")
        item.kanriKaisya = specs.get("管理会社", "")
        item.kouzou = specs.get("構造", "")
        item.floorType_kouzou = self._parse_kouzou_spec(item.kouzou)
        item.kyutaishin = self._parse_kyutaishin_spec(item.chikunengetsu)

        item.bunjoKaisya = specs.get("分譲会社", "")
        item.sekouKaisya = specs.get("施工会社", "")
        
        return item


class SmtrcKodateParser(SmtrcParser, KodateParserBase):
    def _parseYouseki(self, response, specs=None):
        return super()._parseYouseki(response, specs)

    def _parseRights(self, response, specs=None):
        return super()._parseRights(response, specs)

    def _parseHikiwatashi(self, response, specs=None):
        return super()._parseHikiwatashi(response, specs)

    def _parseTochiMenseki(self, response, specs=None):
        return super()._parseTochiMenseki(response, specs)

    def _parseTransport1(self, response, specs=None):
        return super()._parseTransport1(response, specs)

    def _parseMadori(self, response, specs=None):
        return super()._parseMadori(response, specs)

    def _parseGenkyo(self, response, specs=None):
        return super()._parseGenkyo(response, specs)

    def _parseChikunengetsu(self, response, specs=None):
        return super()._parseChikunengetsu(response, specs)

    def _parsePropertyName(self, response, specs=None):
        return super()._parsePropertyName(response, specs)

    def _parseKenpei(self, response, specs=None):
        return super()._parseKenpei(response, specs)

    def _parseKouzou(self, response, specs=None):
        return super()._parseKouzou(response, specs)

    def _parseTatemonoMenseki(self, response, specs=None):
        return super()._parseTatemonoMenseki(response, specs)

    def _parseSetsudou(self, response, specs=None):
        return super()._parseSetsudou(response, specs)

    def _parseYoutoChiiki(self, response, specs=None):
        return super()._parseYoutoChiiki(response, specs)

    def _parseCurrentStatus(self, response, specs=None):
        return super()._parseCurrentStatus(response, specs)

    property_type = 'kodate'

    def createEntity(self):
        return SmtrcKodate()

    def _apply_kodate_structure_and_floor(self, item, specs: dict) -> None:
        item.kaisuStr = specs.get("階数", "") or specs.get("建物階数", "") or specs.get("階建", "")
        if item.kaisuStr:
            item.kaisu = converter.parse_numeric(item.kaisuStr)
        if not item.kaisu and item.kouzou:
            km = re.search(r'([0-9０-９]{1,3})階建', item.kouzou)
            if km:
                try:
                    import unicodedata
                    item.kaisu = int(unicodedata.normalize('NFKC', km.group(1)))
                except Exception:
                    pass
        item.madori = specs.get("間取り", "")
        item.kouzou = specs.get("構造", "") or specs.get("建物構造", "") or specs.get("構造/階建", "")
        if "/" in (item.kouzou or "") and not specs.get("構造"):
            # e.g. "木造/3階建" → structure only
            item.kouzou = item.kouzou.split("/", 1)[0].strip()

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        item = super()._parsePropertyDetailPage(item, response)
        specs = self._get_specs(response)

        item.tochiMensekiStr = specs.get("土地面積", "")
        if item.tochiMensekiStr:
            item.tochiMenseki = converter.parse_menseki(item.tochiMensekiStr)

        item.tatemonoMensekiStr = (
            specs.get("建物面積", "")
            or specs.get("建物延面積", "")
            or specs.get("延床面積", "")
        )
        if item.tatemonoMensekiStr:
            item.tatemonoMenseki = converter.parse_menseki(item.tatemonoMensekiStr)

        self._apply_kodate_structure_and_floor(item, specs)

        # 都市計画関連
        item.youtoChiiki = specs.get("用途地域", "")
        item.kuiki = specs.get("都市計画", "")
        
        # 建ぺい率・容積率
        item.kenpeiStr = specs.get("建ぺい率", "")
        if item.kenpeiStr:
            item.kenpei = converter.parse_ratio(item.kenpeiStr)
        item.yousekiStr = specs.get("容積率", "")
        if item.yousekiStr:
            item.youseki = converter.parse_ratio(item.yousekiStr)

        # 接道状況の抽出
        item.setsudou = specs.get("接道状況", "") or specs.get("接道", "")
        apply_road_details_to_item(item, item.setsudou)
        
        return item


class SmtrcTochiParser(SmtrcParser, TochiParserBase):
    def _parseYouseki(self, response, specs=None):
        return super()._parseYouseki(response, specs)

    def _parseRights(self, response, specs=None):
        return super()._parseRights(response, specs)

    def _parseHikiwatashi(self, response, specs=None):
        return super()._parseHikiwatashi(response, specs)

    def _parseTochiMenseki(self, response, specs=None):
        return super()._parseTochiMenseki(response, specs)

    def _parseTransport1(self, response, specs=None):
        return super()._parseTransport1(response, specs)

    def _parseGenkyo(self, response, specs=None):
        return super()._parseGenkyo(response, specs)

    def _parsePropertyName(self, response, specs=None):
        return super()._parsePropertyName(response, specs)

    def _parseMaguchi(self, response, specs=None):
        return super()._parseMaguchi(response, specs)

    def _parseChimoku(self, response, specs=None):
        return super()._parseChimoku(response, specs)

    def _parseKenpei(self, response, specs=None):
        return super()._parseKenpei(response, specs)

    def _parseSetsudou(self, response, specs=None):
        return super()._parseSetsudou(response, specs)

    def _parseYoutoChiiki(self, response, specs=None):
        return super()._parseYoutoChiiki(response, specs)

    def _parseCurrentStatus(self, response, specs=None):
        return super()._parseCurrentStatus(response, specs)

    property_type = 'tochi'

    def createEntity(self):
        return SmtrcTochi()

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        item = super()._parsePropertyDetailPage(item, response)
        specs = self._get_specs(response)

        item.tochiMensekiStr = specs.get("土地面積", "")
        if item.tochiMensekiStr:
            item.tochiMenseki = converter.parse_menseki(item.tochiMensekiStr)

        item.kenchikuJoken = specs.get("建築条件", "") or specs.get("建築条件付土地", "")
        item.chimoku = specs.get("地目", "")
        item.youtoChiiki = specs.get("用途地域", "")
        item.kuiki = specs.get("都市計画", "")
        item.kokudoHou = specs.get("国土法届出", "") or specs.get("国土法", "")

        # 建ぺい率・容積率
        item.kenpeiStr = specs.get("建ぺい率", "")
        if item.kenpeiStr:
            item.kenpei = converter.parse_ratio(item.kenpeiStr)
        item.yousekiStr = specs.get("容積率", "")
        if item.yousekiStr:
            item.youseki = converter.parse_ratio(item.yousekiStr)

        item.setsudou = specs.get("接道状況", "") or specs.get("接道", "")
        apply_road_details_to_item(item, item.setsudou)

        return item


class SmtrcInvestmentParser(SmtrcParser, InvestmentParserBase):
    def _parseRights(self, response, specs=None):
        return super()._parseRights(response, specs)

    def _parseMonthlyRent(self, response, specs=None):
        return super()._parseMonthlyRent(response, specs)

    def _parseHikiwatashi(self, response, specs=None):
        return super()._parseHikiwatashi(response, specs)

    def _parseTochiMenseki(self, response, specs=None):
        return super()._parseTochiMenseki(response, specs)

    def _parseTransport1(self, response, specs=None):
        return super()._parseTransport1(response, specs)

    def _parseGrossYield(self, response, specs=None):
        return super()._parseGrossYield(response, specs)

    def _parseChikunengetsu(self, response, specs=None):
        return super()._parseChikunengetsu(response, specs)

    def _parseGenkyo(self, response, specs=None):
        return super()._parseGenkyo(response, specs)

    def _parsePropertyName(self, response, specs=None):
        return super()._parsePropertyName(response, specs)

    def _parseChimoku(self, response, specs=None):
        return super()._parseChimoku(response, specs)

    def _parseAnnualRent(self, response, specs=None):
        return super()._parseAnnualRent(response, specs)

    def _parseKouzou(self, response, specs=None):
        return super()._parseKouzou(response, specs)

    def _parseTatemonoMenseki(self, response, specs=None):
        return super()._parseTatemonoMenseki(response, specs)

    def _parseSetsudou(self, response, specs=None):
        return super()._parseSetsudou(response, specs)

    def _parseYoutoChiiki(self, response, specs=None):
        return super()._parseYoutoChiiki(response, specs)

    def _parseCurrentStatus(self, response, specs=None):
        return super()._parseCurrentStatus(response, specs)

    property_type = 'investment'

    def createEntity(self):
        return SmtrcInvestment()

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        item = super()._parsePropertyDetailPage(item, response)
        specs = self._get_specs(response)

        self._apply_invest_yield_and_rent(item, specs)
        if (
            not item.grossYield
            and not getattr(item, "annualRent", None)
            and not getattr(item, "monthlyRent", None)
        ):
            raise SkipPropertyException(
                f"Commercial/self-use listing without rent or yield on SMTRC: {getattr(item, 'pageUrl', '')}",
                permanent=True,
            )
        self._apply_invest_structure_and_counts(item, specs)
        self._apply_invest_areas_and_ratios(item, specs)

        item.setsudou = specs.get("接道状況", "") or specs.get("接道", "")
        apply_road_details_to_item(item, item.setsudou)
        item.chimoku = specs.get("地目", "")
        item.youtoChiiki = specs.get("用途地域", "")
        item.propertyType = PropertyTypeDetector.detect_investment_type(item.propertyName or "")
        return item

    _REMARKS_YIELD_LABELS: tuple[str, ...] = (
        "表面利回り",
        "想定利回り",
        "予定利回り",
        "現行利回り",
        "満室時利回り",
        "満室利回り",
        "実質利回り",
        "利回り",
    )
    _REMARKS_ANNUAL_RENT_LABELS: tuple[str, ...] = (
        "想定年間賃料収入",
        "想定年間家賃収入",
        "想定年間収入",
        "年間想定賃料収入",
        "年間想定家賃収入",
        "年間想定収入",
        "年間予定賃料収入",
        "年間予定収入",
        "現行年間賃料収入",
        "現行年間収入",
        "満室時想定年収",
        "満室想定年収",
        "年間賃料収入",
        "年間家賃収入",
        "年間賃料",
        "年間収入",
    )
    _REMARKS_MONTHLY_RENT_LABELS: tuple[str, ...] = (
        "月額想定賃料",
        "月額現行賃料",
        "月額賃料",
        "月額家賃",
        "月間賃料",
        "月間家賃",
    )

    @classmethod
    def _extract_yield_from_remarks(cls, remarks: str) -> str:
        if not remarks:
            return ""
        for label in cls._REMARKS_YIELD_LABELS:
            m = re.search(rf"{label}[】\]：:\s約]*(\d+(?:\.\d+)?)\s*%", remarks)
            if m:
                return f"{m.group(1)}%"
        return ""

    @classmethod
    def _extract_labeled_rent(cls, remarks: str, labels: tuple[str, ...]) -> int | None:
        for label in labels:
            m = re.search(rf"{label}[】\]：:\s約]*([\d.,]+)\s*(万円|円)", remarks)
            if m:
                val = converter.parse_rent(f"{m.group(1)}{m.group(2)}")
                if val:
                    return val
        return None

    @classmethod
    def _extract_rent_from_remarks(cls, remarks: str) -> tuple[int | None, int | None]:
        if not remarks:
            return None, None
        annual_val = cls._extract_labeled_rent(remarks, cls._REMARKS_ANNUAL_RENT_LABELS)
        if annual_val:
            return annual_val, annual_val // 12
        monthly_val = cls._extract_labeled_rent(remarks, cls._REMARKS_MONTHLY_RENT_LABELS)
        if monthly_val:
            return monthly_val * 12, monthly_val
        return None, None

    @classmethod
    def _apply_invest_yield_and_rent(cls, item, specs: dict) -> None:
        remarks_raw = " ".join(
            part for part in (specs.get("備考", ""), specs.get("特記事項", "")) if part
        )
        remarks = unicodedata.normalize("NFKC", remarks_raw) if remarks_raw else ""

        gross_yield_str = (
            specs.get("利回り", "")
            or specs.get("表面利回り", "")
            or specs.get("想定利回り", "")
            or specs.get("現行利回り", "")
            or specs.get("予定利回り", "")
            or specs.get("満室想定利回り", "")
            or specs.get("実質利回り", "")
            or cls._extract_yield_from_remarks(remarks)
        )
        if gross_yield_str:
            item.grossYield = converter.parse_ratio(gross_yield_str)

        annual_rent_str = (
            specs.get("想定年間収入", "")
            or specs.get("年間想定収入", "")
            or specs.get("想定収入", "")
            or specs.get("現行年間収入", "")
            or specs.get("年間賃料", "")
            or specs.get("年間収入", "")
        )
        if annual_rent_str:
            rent_val = converter.parse_rent(annual_rent_str)
            if rent_val:
                item.annualRent = rent_val
                item.monthlyRent = rent_val // 12
                return

        annual_val, monthly_val = cls._extract_rent_from_remarks(remarks)
        if annual_val:
            item.annualRent = annual_val
            item.monthlyRent = monthly_val

    @staticmethod
    def _extract_kaisu_from_kouzou(kouzou: str) -> int | None:
        km = re.search(r'([0-9０-９]{1,3})階建', kouzou or "")
        if not km:
            return None
        return int(unicodedata.normalize('NFKC', km.group(1)))

    @classmethod
    def _apply_invest_structure_and_counts(cls, item, specs: dict) -> None:
        item.currentStatus = specs.get("現況", "")
        item.kouzou = specs.get("構造", "") or specs.get("建物構造", "") or specs.get("構造/階建", "")
        if "/" in (item.kouzou or "") and not specs.get("構造"):
            item.kouzou = item.kouzou.split("/", 1)[0].strip()
        item.soukosuStr = specs.get("総戸数", "") or specs.get("戸数", "")
        if item.soukosuStr:
            item.soukosu = converter.parse_numeric(item.soukosuStr)
        item.kaisuStr = specs.get("階数", "") or specs.get("建物階数", "") or specs.get("階建", "")
        if item.kaisuStr:
            item.kaisu = converter.parse_numeric(item.kaisuStr)
        if not item.kaisu and item.kouzou:
            item.kaisu = cls._extract_kaisu_from_kouzou(item.kouzou)

    @staticmethod
    def _apply_invest_areas_and_ratios(item, specs: dict) -> None:
        item.tochiMensekiStr = specs.get("土地面積", "")
        if item.tochiMensekiStr:
            item.tochiMenseki = converter.parse_menseki(item.tochiMensekiStr)
        item.tatemonoMensekiStr = (
            specs.get("建物面積", "")
            or specs.get("建物延面積", "")
            or specs.get("延床面積", "")
        )
        if item.tatemonoMensekiStr:
            item.tatemonoMenseki = converter.parse_menseki(item.tatemonoMensekiStr)
        item.kenpeiStr = specs.get("建ぺい率", "")
        if item.kenpeiStr:
            item.kenpei = converter.parse_ratio(item.kenpeiStr)
        item.yousekiStr = specs.get("容積率", "")
        if item.yousekiStr:
            item.youseki = converter.parse_ratio(item.yousekiStr)