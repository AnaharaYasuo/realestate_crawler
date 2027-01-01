from package.utils.road_parser import apply_road_details_to_item
from decimal import Decimal
# -*- coding: utf-8 -*-
import logging
import os
import re
import urllib.parse
from typing import Optional

from bs4 import BeautifulSoup
from package.parser.baseParser import InvestmentParserBase, KodateParserBase, MansionParserBase, ParserBase, TochiParserBase, ListingEndedException, LoadPropertyPageException, ServerBusyException, ServerDownException, SkipPropertyException
from package.models.mizuho import MizuhoMansion, MizuhoKodate, MizuhoTochi, MizuhoInvestment
from package.utils.selector_loader import SelectorLoader
from package.utils import converter
from package.utils.property_type_detector import PropertyTypeDetector
from package.utils.mizuho_bypass import get_mizuho_links
from package.api.differential import ListItem
import asyncio
import aiohttp

_HTTP_STATUS_ERR_PREFIX = "Property page returned HTTP status"


def _first_spec(specs: dict, *keys: str) -> str:
    for k in keys:
        v = specs.get(k)
        if v:
            return v
    return ""


class MizuhoParser(ParserBase):

    def _parseCurrentStatus(self, response, specs=None):
        specs = specs or self._get_specs(response)
        return specs.get("現況", "") or specs.get("現況状況", "")

    def _parseRights(self, response, specs=None):
        specs = specs or self._get_specs(response)
        return specs.get("権利", "") or specs.get("土地権利", "")

    def _parseTransport1(self, response, specs=None):
        return super()._parseTransport1(response, specs)

    BASE_URL = 'https://www.mizuho-re.co.jp'
    property_type = ''

    def __init__(self, params=None):
        super().__init__()
        self.selectors = SelectorLoader.load('mizuho', self.property_type or 'mansion')

    def getCharset(self):
        return "utf-8"

    def getRootDestUrl(self, link_url):
        if link_url.startswith('http'):
            return link_url
        if link_url.startswith('/'):
            return self.BASE_URL + link_url
        return self.BASE_URL + '/' + link_url

    def _ended_or_load_error(self, url: str, status: int, cause: Optional[Exception] = None):
        # Playwright/WAF 失敗は掲載終了より優先（誤って売止扱いにしない）
        if cause is not None:
            raise LoadPropertyPageException(str(cause)) from cause
        if status in (404, 410):
            raise ListingEndedException(
                f"{_HTTP_STATUS_ERR_PREFIX} {status}: {url}"
            )
        raise LoadPropertyPageException(
            f"Mizuho Playwright bypass returned empty for HTTP {status}: {url}"
        )

    @staticmethod
    def _is_list_url(url: str) -> bool:
        return "/search/" in url or url.rstrip("/").endswith("/list")

    async def _playwright_bypass_or_raise(self, url: str, status: int) -> bytes:
        from package.utils.mizuho_bypass import (
            fetch_mizuho_via_curl_cffi,
            get_mizuho_page_html,
        )

        cffi_status, cffi_text = await fetch_mizuho_via_curl_cffi(url)
        if cffi_status == 200 and cffi_text:
            self.consecutive_timeouts = 0
            return cffi_text.encode("utf-8", errors="replace")
        if cffi_status in (404, 410) and "403" not in cffi_text[:500]:
            raise ListingEndedException(
                f"{_HTTP_STATUS_ERR_PREFIX} {cffi_status}: {url}"
            )

        try:
            html = await get_mizuho_page_html(url)
        except RuntimeError as bypass_err:
            if self._is_list_url(url):
                logging.warning(
                    "Mizuho: List page WAF blocked (%s); falling back to parseRootPage sitemap flow: %s",
                    bypass_err,
                    url,
                )
                self._last_url = url
                return b"<html><body></body></html>"
            self._ended_or_load_error(url, status, bypass_err)
            raise  # pragma: no cover
        if html:
            self.consecutive_timeouts = 0
            return html
        if self._is_list_url(url):
            self._last_url = url
            return b"<html><body></body></html>"
        self._ended_or_load_error(url, status)
        return b""  # pragma: no cover

    async def _handle_http_status(self, response, url: str) -> bytes:
        status = response.status
        if status == 200:
            self.consecutive_timeouts = 0
            return await response.read()
        if status in (403, 404, 410, 503):
            logging.warning(
                f"Mizuho: HTTP {status} for {url}. Trying Playwright bypass..."
            )
            return await self._playwright_bypass_or_raise(url, status)
        if status in (500, 502, 504):
            raise ServerBusyException(
                f"{_HTTP_STATUS_ERR_PREFIX} {status}: {url}"
            )
        raise LoadPropertyPageException(f"HTTP Status {status}: {url}")

    async def _getContent(self, session: aiohttp.ClientSession, url: str) -> bytes:
        """通常取得が 403/404 のとき Playwright でWAF回避して詳細HTMLを取得する。"""
        headers = {
            'User-Agent': (
                'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                '(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
            )
        }
        max_timeouts = getattr(self, 'MAX_CONSECUTIVE_TIMEOUTS', 3)
        for attempt in range(max_timeouts):
            try:
                async with session.get(
                    url, headers=headers, timeout=aiohttp.ClientTimeout(total=15)
                ) as response:
                    return await self._handle_http_status(response, url)
            except (TimeoutError, aiohttp.ClientError) as e:
                cur_timeouts = getattr(self, 'consecutive_timeouts', 0) + 1
                self.consecutive_timeouts = cur_timeouts
                if cur_timeouts >= max_timeouts:
                    raise ServerDownException(
                        f"Target server is down or timing out repeatedly ({cur_timeouts} times)"
                    ) from e
                if attempt == max_timeouts - 1:
                    raise LoadPropertyPageException(
                        f"Timeout after {attempt + 1} attempts for URL: {url}"
                    ) from e
                await asyncio.sleep(1 * (attempt + 1))
        return b""

    async def parseNextPage(self, response: BeautifulSoup):
        # 「次へ」のリンクを探索
        for a in response.find_all("a"):
            text = a.get_text()
            if "次へ" in text or "次のページ" in text or "next" in text.lower():
                href = a.get("href")
                if href:
                    return self.getRootDestUrl(href)
        return ""

    def _load_temp_links_file(self):
        # 物件種別ごとに一時ファイルを分離し、他種別ジョブのURL混入を防ぐ
        prop_type = self.property_type or "mansion"
        links_file = f"src/crawler/Temp/mizuho_{prop_type}_links.txt"
        if not os.path.exists(links_file):
            return []
        logging.info(f"Mizuho: Loading start URLs from temporary file: {links_file}")
        try:
            with open(links_file, encoding="utf-8") as f:
                return [line.strip() for line in f if line.strip()]
        except Exception:
            logging.exception("Mizuho: Failed to read temporary URLs file")
            return []

    def _extract_static_detail_links(self, response: BeautifulSoup) -> list[ListItem]:
        detail_items = []
        seen = set()
        for a in response.find_all("a", href=re.compile(r'/(?:buyers|investors)/(?:property|detail)/\d+')):
            href = a.get("href")
            if not href:
                continue
            full_url = self.getRootDestUrl(href)
            parsed = urllib.parse.urlparse(full_url)
            path = parsed.path
            if not path.endswith('/'):
                path += '/'
            normalized = f"{self.BASE_URL}{path}"
            if normalized in seen:
                continue
            seen.add(normalized)
            price = self._extract_mizuho_card_price(a)
            detail_items.append(ListItem(url=normalized, price=price))
        return detail_items

    @classmethod
    def _extract_mizuho_card_price(cls, link) -> int | None:
        """みずほ物件カード要素から個別の物件価格のみを厳格に抽出する (Issue #1047: コンテナ範囲漏れ防止)"""
        if not hasattr(link, "find_parents"):
            return None
        # 詳細リンクの正規表現（buyers / investors の物件詳細URL）
        detail_re = re.compile(r"/(?:buyers|investors)/(?:property|detail)/\d+")
        card = link
        for parent in link.find_parents(["div", "li", "article", "section"], limit=4):
            hrefs = {a.get("href") for a in parent.find_all("a", href=detail_re)}
            # 異なる詳細リンクを2件以上含む祖先に到達した時点で探索を打ち切る
            if len(hrefs) > 1:
                break
            card = parent
        return cls._extract_price_from_container(card)

    async def _execute_playwright_bypass_links(self):
        logging.info(f"Mizuho: No links found in static HTML (possible WAF/JS). Executing Playwright bypass for {self.property_type}...")
        try:
            start_urls = {
                'mansion': "https://www.mizuho-re.co.jp/buyers/search/area/type_Mansion/pref_13/",
                'kodate': "https://www.mizuho-re.co.jp/buyers/search/area/type_Kodate/pref_13/",
                'tochi': "https://www.mizuho-re.co.jp/buyers/search/area/type_Tochi/pref_13/",
                'investment': "https://www.mizuho-re.co.jp/investors/search/area/all_apartment-building-dormitory-factory-mansion-office-others/part_mansion-office-others/area_11-12-13-14-15-16-17-18-19-1a-1b-21-22-23-24-25-26-27-28-29-2a-2b-2c-31/list/",
            }
            start_url = getattr(self, '_last_url', None) or start_urls.get(self.property_type, start_urls['mansion'])
            urls = await get_mizuho_links(start_url)
            if urls:
                logging.info(f"Mizuho: Successfully obtained {len(urls)} links via Playwright bypass.")
                return urls
            logging.warning("Mizuho: Playwright bypass returned 0 links.")
        except ServerBusyException:
            raise
        except Exception:
            logging.exception("Mizuho: Playwright bypass failed.")
        return []

    async def parseRootPage(self, response: BeautifulSoup):
        """
        みずほ不動産販売の一覧ページから物件詳細URLを抽出する。
        1. 一時ファイルからURLを読み込み (存在する場合)
        2. 静的HTMLから正規表現でリンクを抽出
        3. リンクが見つからない場合、PlaywrightによるWAF回避処理を実行
        """
        temp_urls = self._load_temp_links_file()
        if temp_urls:
            logging.info(f"Mizuho: Loaded {len(temp_urls)} URLs from temporary file.")
            for url in temp_urls:
                yield ListItem(url=url)
            return

        detail_items = self._extract_static_detail_links(response)
        if detail_items:
            for item in detail_items:
                yield item
            return

        bypass_urls = await self._execute_playwright_bypass_links()
        for url in bypass_urls:
            yield ListItem(url=url)

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        # tdの中の不要なボタン（周辺地図、街の情報、ローンシミュレーションなど）を除去してパースする
        # 元のDOMを壊さないよう、deep copyされたsoupを使うのが理想だが、ここでは直接decomposeする
        for btn_cls in ["mapBtn", "townBtn", "orangeBtn", "redBtn"]:
            for btn in response.find_all(class_=btn_cls):
                btn.decompose()
        for btn in response.find_all("button"):
            btn.decompose()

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
        self._populateTraffic(item, traffic_lines)

        # 共通テーブルスペック
        specs = self._get_specs(response)
        item.biko = specs.get("備考", "") or specs.get("その他", "")
        item.genkyo = self._parseCurrentStatus(response, specs)
        item.hikiwatashi = specs.get("引渡時期", "") or specs.get("引渡", "") or specs.get("引渡時期（予定）", "")
        item.tochikenri = self._parseRights(response, specs)
        item.torihiki = specs.get("取引態様", "")

        return item

    def _parsePropertyName(self, response: BeautifulSoup, _specs=None):
        # 物件タイトル要素
        title_el = response.select_one(".detailTitle .h3Title") or response.select_one(".detailTitle h4")
        if title_el:
            # 内包するimg（NEWマーク等）を取り除く
            new_img = title_el.find("img")
            if new_img:
                new_img.decompose()
            return title_el.get_text().strip()
        # 代替
        h1 = response.find("h1")
        if h1:
            return h1.get_text().strip()
        return ""

    def _parsePriceStr(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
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
        traffic_lines = []
        specs = self._get_specs(response)
        access_str = specs.get("交通", "")
        if access_str:
            # 「…徒歩9分湘南新宿ライン…」のように行区切りが消えて連結されるケースを
            # 「徒歩N分」の直後で分離する
            access_str = re.sub(r'(徒歩\s*[0-9０-９]+\s*分)(?=\S)', r'\1 ', access_str)
            # 複数行や改行、空白等で区切られた交通情報を分割
            parts = [p.strip() for p in re.split(r'[、\s]+', access_str) if p.strip()]
            
            # 分割したパーツを「路線」「駅」「徒歩分数」のまとまりごとに復元する
            # "徒歩XX分" が現れるまでを1つの交通情報行とする
            current_line = []
            for part in parts:
                current_line.append(part)
                if "徒歩" in part and "分" in part:
                    traffic_lines.append(" ".join(current_line))
                    current_line = []
            if current_line:
                traffic_lines.append(" ".join(current_line))
        return traffic_lines

    def _parseImages(self, response: BeautifulSoup):
        images = []
        # .slickDetailImg ul.slideWrap li img からスライド画像を全取得
        for img in response.select(".slickDetailImg ul.slideWrap li img"):
            src = img.get("src")
            if src:
                full_url = self.getRootDestUrl(src)
                if full_url not in images:
                    images.append(full_url)
        return images

    def _parseImageUrls(self, response: BeautifulSoup, page_url: str = "") -> list[dict[str, str]]:
        """物件詳細 HTML から画像 URL 候補配列を抽出する。"""
        from package.utils.image_handler import clean_images

        raw = self._parseImages(response) or []
        if raw:
            return clean_images([{"url": u, "label": ""} for u in raw if u])
        return self._extract_default_image_urls(response, page_url)

class MizuhoMansionParser(MizuhoParser, MansionParserBase):
    def _parseRights(self, response, specs=None):
        return super()._parseRights(response, specs)

    def _parseHikiwatashi(self, response, specs=None):
        return super()._parseHikiwatashi(response, specs)

    def _parseTransport1(self, response, specs=None):
        return super()._parseTransport1(response, specs)

    def _parseGenkyo(self, response, specs=None):
        return super()._parseGenkyo(response, specs)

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

    def __init__(self, params=None):
        super().__init__(params)
        self.ModelClass = MizuhoMansion

    def createEntity(self):
        return MizuhoMansion()

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        item = super()._parsePropertyDetailPage(item, response)
        specs = self._get_specs(response)

        # 間取り
        item.madori = self._parseMadori(response, specs)

        # 専有面積
        item.senyuMensekiStr = specs.get("専有面積", "")
        if item.senyuMensekiStr:
            item.senyuMenseki = converter.parse_menseki(item.senyuMensekiStr)

        # 所在階・総階数
        item.kaisuStr = specs.get("所在階", "")
        item.soukosuStr = specs.get("総戸数", "")
        if item.soukosuStr:
            item.soukosu = converter.parse_numeric(item.soukosuStr)

        # 築年月
        item.chikunengetsuStr = specs.get("築年月", "")
        if item.chikunengetsuStr:
            item.chikunengetsu = converter.parse_chikunengetsu(item.chikunengetsuStr)

        # 管理費・修繕積立金
        item.kanrihiStr = specs.get("管理費", "")
        if item.kanrihiStr:
            item.kanrihi = converter.parse_yen(item.kanrihiStr)
        item.syuzenTsumitateStr = specs.get("修繕積立金", "")
        if item.syuzenTsumitateStr:
            item.syuzenTsumitate = converter.parse_yen(item.syuzenTsumitateStr)

        # 建物構造・管理形態
        item.kouzou = self._parseKouzou(response, specs)
        item.kanriKeitai = specs.get("管理形態", "")
        item.kanriKaisya = specs.get("管理会社", "")
        item.balconyMensekiStr = specs.get("バルコニー面積", "")
        item.saikou = specs.get("主要採光面", "")

        prop_name = getattr(item, "propertyName", "") or ""
        if any(kw in prop_name for kw in ("店舗", "事務所", "工場", "倉庫", "一棟", "ビル", "アパート")):
            raise SkipPropertyException(
                f"MizuhoMansionParser rejected non-residential/commercial property: {prop_name}",
                permanent=True,
            )

        if getattr(item, "traffic", None):
            from package.utils.data_validator import PropertyDataValidator
            if not PropertyDataValidator._has_traffic_minutes(item):
                raise SkipPropertyException(
                    f"Mizuho mansion missing source traffic minutes: {item.traffic}",
                    permanent=True,
                )

        return item

class MizuhoKodateParser(MizuhoParser, KodateParserBase):
    def _parseHikiwatashi(self, response, specs=None):
        return super()._parseHikiwatashi(response, specs)

    def _parseTransport1(self, response, specs=None):
        return super()._parseTransport1(response, specs)

    def _parseGenkyo(self, response, specs=None):
        return super()._parseGenkyo(response, specs)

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

    def __init__(self, params=None):
        super().__init__(params)
        self.ModelClass = MizuhoKodate

    def createEntity(self):
        return MizuhoKodate()

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        page_url = getattr(item, "url", "") or getattr(self, "_last_url", "") or ""
        if "/investors/" in page_url:
            raise SkipPropertyException(
                f"MizuhoKodateParser rejected investor URL: {page_url}",
                permanent=True,
            )
        item = super()._parsePropertyDetailPage(item, response)
        prop_name = getattr(item, "propertyName", "") or ""
        if any(kw in prop_name for kw in ("一棟", "工場", "倉庫", "アパート", "ビル", "事務所", "店舗")):
            raise SkipPropertyException(
                f"MizuhoKodateParser rejected non-kodate property: {prop_name}",
                permanent=True,
            )
        specs = self._get_specs(response)

        # 土地面積
        item.tochiMensekiStr = specs.get("土地面積", "")
        if item.tochiMensekiStr:
            item.tochiMenseki = converter.parse_menseki(item.tochiMensekiStr)

        # 建物面積
        item.tatemonoMensekiStr = specs.get("建物面積", "")
        if item.tatemonoMensekiStr:
            item.tatemonoMenseki = converter.parse_menseki(item.tatemonoMensekiStr)

        # 構造・階数
        item.kouzou = self._parseKouzou(response, specs)
        item.kaisuStr = specs.get("階数", "")
        if item.kaisuStr:
            item.kaisu = converter.parse_numeric(item.kaisuStr)

        item.madori = self._parseMadori(response, specs)
        item.chikunengetsuStr = specs.get("築年月", "")
        if item.chikunengetsuStr:
            item.chikunengetsu = converter.parse_chikunengetsu(item.chikunengetsuStr)

        # 建ぺい率・容積率
        item.kenpeiStr = specs.get("建ぺい率", "")
        if item.kenpeiStr:
            item.kenpei = converter.parse_ratio(item.kenpeiStr)
        item.yousekiStr = specs.get("容積率", "")
        if item.yousekiStr:
            item.youseki = converter.parse_ratio(item.yousekiStr)

        # 用途地域・都市計画
        item.youtoChiiki = self._parseYoutoChiiki(response, specs)
        item.kuiki = specs.get("都市計画", "")
        item.setsudou = self._parseSetsudou(response, specs)
        apply_road_details_to_item(item, item.setsudou)

        if getattr(item, "traffic", None):
            from package.utils.data_validator import PropertyDataValidator
            if not PropertyDataValidator._has_traffic_minutes(item):
                raise SkipPropertyException(
                    f"Mizuho kodate missing source traffic minutes: {item.traffic}",
                    permanent=True,
                )

        return item

class MizuhoTochiParser(MizuhoParser, TochiParserBase):
    def _parseHikiwatashi(self, response, specs=None):
        return super()._parseHikiwatashi(response, specs)

    def _parseTransport1(self, response, specs=None):
        return super()._parseTransport1(response, specs)

    def _parseGenkyo(self, response, specs=None):
        return super()._parseGenkyo(response, specs)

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

    def __init__(self, params=None):
        super().__init__(params)
        self.ModelClass = MizuhoTochi

    def createEntity(self):
        return MizuhoTochi()

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        item = super()._parsePropertyDetailPage(item, response)
        specs = self._get_specs(response)

        # 土地面積
        item.tochiMensekiStr = specs.get("土地面積", "")
        if item.tochiMensekiStr:
            item.tochiMenseki = converter.parse_menseki(item.tochiMensekiStr)

        # 建ぺい率・容積率
        item.kenpeiStr = specs.get("建ぺい率", "")
        if item.kenpeiStr:
            item.kenpei = converter.parse_ratio(item.kenpeiStr)
        item.yousekiStr = specs.get("容積率", "")
        if item.yousekiStr:
            item.youseki = converter.parse_ratio(item.yousekiStr)

        # 都市計画・用途地域
        item.youtoChiiki = self._parseYoutoChiiki(response, specs)
        item.kuiki = specs.get("都市計画", "")
        item.setsudou = self._parseSetsudou(response, specs)
        apply_road_details_to_item(item, item.setsudou)
        item.chimoku = self._parseChimoku(response, specs)
        item.kenchikuJoken = specs.get("建築条件", "")

        return item


class MizuhoInvestmentParser(MizuhoParser, InvestmentParserBase):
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

    property_type = 'investment'

    def createEntity(self):
        return MizuhoInvestment()

    def _parse_investment_yield_and_rent(self, item, specs):
        gross_yield_str = _first_spec(specs, "利回り", "表面利回り", "想定利回り")
        if gross_yield_str:
            item.grossYield = converter.parse_ratio(gross_yield_str)

        annual_rent_str = _first_spec(specs, "想定年間収入", "年間想定収入", "想定収入", "現行年間収入")
        if annual_rent_str:
            rent_val = converter.parse_rent(annual_rent_str)
            if rent_val:
                item.annualRent = rent_val
                item.monthlyRent = rent_val // 12

    def _parse_investment_soukosu(self, item, specs):
        item.soukosuStr = _first_spec(specs, "総戸数", "住戸数")
        if item.soukosuStr:
            item.soukosu = converter.parse_numeric(item.soukosuStr)
        if not item.soukosu and item.biko:
            m = re.search(r'(?:住戸数|総戸数)[:：](\d+)戸', item.biko)
            if m:
                item.soukosu = int(m.group(1))

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        item = super()._parsePropertyDetailPage(item, response)
        specs = self._get_specs(response)

        self._parse_investment_yield_and_rent(item, specs)

        item.genkyo = self._parseCurrentStatus(response, specs)
        item.currentStatus = item.genkyo
        item.kouzou = self._parseKouzou(response, specs)

        # 築年月
        item.chikunengetsuStr = specs.get("築年月", "")
        if item.chikunengetsuStr:
            item.chikunengetsu = converter.parse_chikunengetsu(item.chikunengetsuStr)

        self._parse_investment_soukosu(item, specs)

        item.kaisuStr = _first_spec(specs, "階数", "建物階数")

        # 土地・建物面積
        item.tochiMensekiStr = specs.get("土地面積", "")
        if item.tochiMensekiStr:
            item.tochiMenseki = converter.parse_menseki(item.tochiMensekiStr)

        item.tatemonoMensekiStr = _first_spec(specs, "建物面積", "延床面積")
        if item.tatemonoMensekiStr:
            item.tatemonoMenseki = converter.parse_menseki(item.tatemonoMensekiStr)

        # 建ぺい率・容積率
        item.kenpeiStr = specs.get("建ぺい率", "")
        if item.kenpeiStr:
            item.kenpei = converter.parse_ratio(item.kenpeiStr)

        item.yousekiStr = specs.get("容積率", "")
        if item.yousekiStr:
            item.youseki = converter.parse_ratio(item.yousekiStr)

        item.setsudou = self._parseSetsudou(response, specs)
        apply_road_details_to_item(item, item.setsudou)
        item.chimoku = self._parseChimoku(response, specs)
        item.youtoChiiki = self._parseYoutoChiiki(response, specs)

        # 物件種別（Apartment, Mansion, Building）の判定 (共通化)
        item.propertyType = PropertyTypeDetector.detect_investment_type(item.propertyName or "")

        if not item.grossYield and not getattr(item, "annualRent", None):
            raise SkipPropertyException(
                f"Mizuho investment listing missing yield/rent: {(item.propertyName or '')[:60]}",
                permanent=True,
            )

        return item