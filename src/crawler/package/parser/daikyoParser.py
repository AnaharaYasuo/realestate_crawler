from decimal import Decimal
# -*- coding: utf-8 -*-
from typing import Optional
import aiohttp
import re
import logging
import urllib.parse
from bs4 import BeautifulSoup

from package.models.daikyo import DaikyoMansion, DaikyoKodate, DaikyoTochi
from package.parser.baseParser import (
    KodateParserBase,
    MansionParserBase,
    ParserBase,
    SkipPropertyException,
    TochiParserBase,
)
from package.utils import converter
from package.utils.selector_loader import SelectorLoader

def _first_spec(specs: dict, *keys: str) -> str:
    for k in keys:
        v = specs.get(k)
        if v:
            return v
    return ""

class DaikyoParser(ParserBase):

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

    def _parsePriceStr(self, response, specs=None):
        return super()._parsePriceStr(response, specs)

    BASE_URL = 'https://www.daikyo-anabuki.co.jp'
    property_type = ""

    def __init__(self, params=None):
        self.selectors = SelectorLoader.load('daikyo', self.property_type or 'mansion')

    def getCharset(self):
        return "utf-8"

    def _parsePrice(self, response: BeautifulSoup, specs=None):
        return super()._parsePrice(response, specs)

    def _parseAddress(self, response: BeautifulSoup, specs=None):
        return super()._parseAddress(response, specs)



    def getRootDestUrl(self, link_url):
        if link_url.startswith('http'):
            return link_url
        if link_url.startswith('/'):
            return self.BASE_URL + link_url
        return self.BASE_URL + "/" + link_url

    async def getResponseBs(self, session, url, charset=None) -> BeautifulSoup:
        return await super().getResponseBs(session, url, charset)


    def _find_paging_link(self, response: BeautifulSoup) -> str:
        for a in response.select(".paging a, .pager a, .result-pager a"):
            text = a.get_text().strip()
            if "次" in text or ">" in text or "next" in text.lower():
                href = a.get("href")
                if href:
                    return self.getRootDestUrl(href)
        return ""

    def _find_page_param_link(self, response: BeautifulSoup) -> str:
        for a in response.find_all("a", href=re.compile(r'[?&]page=\d+')):
            text = a.get_text().strip()
            classes = a.get("class") or []
            if "次" in text or ">" in text or "next" in text.lower() or "jsPagingNext" in classes:
                href = a.get("href")
                if href:
                    return self.getRootDestUrl(href)
        return ""

    async def parseNextPage(self, response: BeautifulSoup):
        # 1. 専門クラス・モダンセレクタ
        next_tag = response.select_one(".jsPagingNext, a[class*='PagingNext'], .result-pager__next a, a[rel='next']")
        if next_tag is not None:
            href = next_tag.get("href")
            if href:
                return self.getRootDestUrl(href)

        # 2. 汎用セレクタ (.paging, .pager, .result-pager)
        paging_url = self._find_paging_link(response)
        if paging_url:
            return paging_url

        # 3. page=N パラメータを持つリンク
        return self._find_page_param_link(response)

    def _normalize_detail_url(self, href: str) -> str:
        if not href or "/sumai/" in href:
            return ""
        full_url = self.getRootDestUrl(href)
        parsed = urllib.parse.urlparse(full_url)
        path = parsed.path
        if not path.endswith('/'):
            path += '/'
        return f"{self.BASE_URL}{path}"

    MAX_PREF_PAGES = 30

    def _extract_card_item(self, card, detail_links: set):
        from package.api.differential import ListItem
        a = card.select_one('a[href*="detail"]')
        if not a or not a.get("href"):
            return None
        normalized = self._normalize_detail_url(a.get("href"))
        if normalized in detail_links:
            return None
        detail_links.add(normalized)

        price_val = None
        price_el = card.select_one('.price, .result-list__price, span[class*="price"], td.price, .priceText')
        if price_el:
            price_val = converter.parse_price(price_el.get_text(strip=True))

        logging.debug(f"[Daikyo] Match detail link: {normalized}, price: {price_val}")
        return ListItem(url=normalized, price=price_val)

    def _extract_detail_links(self, soup: BeautifulSoup, detail_links: set):
        from package.api.differential import ListItem
        for card in soup.select('.result-list__item, .cassette, .object-item, article, tr'):
            item = self._extract_card_item(card, detail_links)
            if item:
                yield item

        for a in soup.select('a[href*="detail"]'):
            href = a.get("href")
            if not href:
                continue
            normalized = self._normalize_detail_url(href)
            if normalized not in detail_links:
                detail_links.add(normalized)
                logging.debug(f"[Daikyo] Additional detail link: {normalized}")
                yield ListItem(url=normalized, price=None)

    def _extract_pref_urls(self, response: BeautifulSoup) -> set:
        slug_map = {"kodate": "house", "tochi": "land"}
        target_slug = slug_map.get(self.property_type, "mansion")
        pref_pattern = re.compile(rf'/buy/{target_slug}/p\d+/?$')
        pref_urls = set()
        for a in response.find_all("a", href=pref_pattern):
            href = a.get("href")
            if href:
                pref_urls.add(self.getRootDestUrl(href))
        return pref_urls

    async def _step_pref_page(self, s, curr_p_url: str, visited_p_urls: set, detail_links: set):
        try:
            p_html = await self._getContent(s, curr_p_url)
            if not p_html:
                return [], None
            p_soup = BeautifulSoup(p_html, "html.parser")
            links = list(self._extract_detail_links(p_soup, detail_links))
            next_page = await self.parseNextPage(p_soup)
            if next_page and next_page not in visited_p_urls:
                visited_p_urls.add(next_page)
                return links, next_page
            return links, None
        except Exception as pe:
            logging.warning(f"[Daikyo] Failed to fetch pref {curr_p_url}: {pe}")
            return [], None

    async def _crawl_pref_url(self, p_url: str, detail_links: set, session: Optional[aiohttp.ClientSession] = None):
        curr_p_url = p_url
        visited_p_urls = {curr_p_url}
        own_session = None
        if session is None:
            own_session = aiohttp.ClientSession()
        s = session or own_session
        page_count = 0
        try:
            while curr_p_url and page_count < self.MAX_PREF_PAGES:
                page_count += 1
                links, curr_p_url = await self._step_pref_page(s, curr_p_url, visited_p_urls, detail_links)
                for link in links:
                    yield link
                if not curr_p_url:
                    break
        finally:
            if own_session is not None and not own_session.closed:
                await own_session.close()

    async def parseRootPage(self, response: BeautifulSoup):
        detail_links = set()
        for link in self._extract_detail_links(response, detail_links):
            yield link

        # 全国トップページ等の場合、各都道府県別URL (/buy/{type}/pXX/) を取得して展開
        pref_urls = self._extract_pref_urls(response)
        if pref_urls:
            import asyncio
            sem = asyncio.Semaphore(10)
            queue = asyncio.Queue()

            async with aiohttp.ClientSession() as session:
                async def _worker(url):
                    try:
                        async with sem:
                            async for item in self._crawl_pref_url(url, detail_links, session=session):
                                await queue.put(item)
                    except Exception as e:
                        logging.warning(f"[Daikyo] Error in pref parallel crawl for {url}: {e}")

                tasks = [asyncio.create_task(_worker(u)) for u in sorted(pref_urls)]

                async def _waiter():
                    await asyncio.gather(*tasks, return_exceptions=True)
                    await queue.put(None)

                waiter_task = asyncio.create_task(_waiter())

                while True:
                    item = await queue.get()
                    if item is None:
                        break
                    yield item
                await waiter_task

    def _get_specs(self, response: BeautifulSoup) -> dict:
        specs = {}
        for row in response.select(".table-detail-01__content"):
            th = row.select_one(".table-detail-01__title")
            td = row.select_one(".table-detail-01__box")
            if th and td:
                key = th.get_text().strip().replace("\n", "").replace(" ", "")
                val = td.get_text().strip()
                val = re.sub(r'\s+', ' ', val)
                specs[key] = val
                
        for table in response.select("table"):
            for tr in table.select("tr"):
                ths = tr.find_all("th")
                tds = tr.find_all("td")
                for i in range(min(len(ths), len(tds))):
                    key = ths[i].get_text().strip().replace("\n", "").replace(" ", "")
                    val = tds[i].get_text().strip()
                    val = re.sub(r'\s+', ' ', val)
                    specs[key] = val
        return specs

    def _split_address(self, address):
        return super()._split_address(address)

    @staticmethod
    def _extract_minutes_from_post_bus(post_bus: str):
        cleaned = post_bus.replace("徒歩", "").strip()
        m = re.search(r'([0-9０-９]{1,3})\s*分', cleaned)
        if m:
            return int(m.group(1).translate(str.maketrans("０１２３４５６７８９", "0123456789")))
        return None

    def _parseBusStopWalk(self, item, traffic_str: str):
        """「工業高校前バス停４分」形式（バス停からの徒歩分）を busStation1/busWalkMinute1 に設定する。

        大京穴吹の地方物件は鉄道駅を持たずバス停名＋分数のみ掲載されるため、
        汎用パースでは徒歩分数が取得できない。既に値がある場合は上書きしない。
        """
        if not hasattr(item, "busWalkMinute1") or getattr(item, "busWalkMinute1", None):
            return
        if not traffic_str or "バス停" not in traffic_str:
            return
        pre_bus, post_bus = traffic_str.split("バス停", 1)
        stop = pre_bus.split()[-1].strip("「」 \t\r\n\u3000") if pre_bus.strip() else ""
        minutes = self._extract_minutes_from_post_bus(post_bus)
        if not stop or minutes is None:
            return
        item.busStation1 = stop
        item.busWalkMinute1Str = f"{minutes}分"
        item.busWalkMinute1 = minutes
        if hasattr(item, "busUse1"):
            item.busUse1 = 1
        # 汎用フォールバックが「◯◯バス停」を駅名として誤設定するのを防ぐ
        if getattr(item, "station1", "") and "バス停" in str(item.station1):
            item.station1 = ""

    def _populate_price_and_address(self, item, specs, response):
        price_val = _first_spec(specs, "価格", "販売価格")
        if not price_val:
            price_el = response.select_one(".text-price-01") or response.select_one(".text-price-01__number")
            if price_el:
                price_val = price_el.get_text(strip=True)
        if price_val:
            item.priceStr = price_val
            item.price = converter.parse_price(item.priceStr)

        addr_val = _first_spec(specs, "所在地", "住所")
        if addr_val:
            item.address = addr_val
            item.address1, item.address2, item.address3 = self._split_address(item.address)

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        item = super()._parsePropertyDetailPage(item, response)
        specs = self._get_specs(response)
        
        item.propertyName = self._parsePropertyName(response)
        self._populate_price_and_address(item, specs, response)

        traffic_str = specs.get("交通", "")
        if traffic_str:
            self._populateTraffic(item, traffic_str)
            self._parseBusStopWalk(item, traffic_str)

        item.biko = _first_spec(specs, "備考", "その他")
        item.genkyo = self._parseCurrentStatus(response, specs)
        item.tochikenri = self._parseRights(response, specs)
        item.torihiki = specs.get("取引態様", "")
        item.hikiwatashi = _first_spec(specs, "引渡時期", "引渡")

        # 築年月
        item.chikunengetsuStr = _first_spec(specs, "築年月", "築年", "完成時期", "完成年月", "竣工年月", "建築年月")
        if item.chikunengetsuStr:
            item.chikunengetsu = converter.parse_chikunengetsu(item.chikunengetsuStr)

        return item

    def _parseImageUrls(self, response: BeautifulSoup, page_url: str = "") -> list[dict[str, str]]:
        """物件詳細 HTML から画像 URL 候補配列を抽出する。"""
        return self._extract_default_image_urls(response, page_url)

class DaikyoMansionParser(DaikyoParser, MansionParserBase):
    def _parsePriceStr(self, response, specs=None):
        return super()._parsePriceStr(response, specs)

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
        return DaikyoMansion()

    def _parse_floors(self, item, specs):
        item.kaisuStr = _first_spec(specs, "所在階/建物階数", "所在階/構造・階建", "所在階", "階数")
        if item.kaisuStr:
            m = re.search(r'(\d{1,5})階', item.kaisuStr)
            if m:
                item.floorType_kai = int(m.group(1))
            m = re.search(r'地上(\d{1,5})階', item.kaisuStr)
            if m:
                item.floorType_chijo = int(m.group(1))
            m = re.search(r'地下(\d{1,5})階', item.kaisuStr)
            if m:
                item.floorType_chika = int(m.group(1))

    def _parse_kanri_syuzen(self, item, specs):
        kanri_syuzen_val = specs.get("管理費/修繕積立金", "")
        if kanri_syuzen_val:
            parts = re.split(r'[／/]', kanri_syuzen_val)
            if len(parts) >= 1:
                item.kanrihiStr = parts[0].strip()
                item.kanrihi = converter.parse_rent(item.kanrihiStr)
            if len(parts) >= 2:
                item.syuzenTsumitateStr = parts[1].strip()
                item.syuzenTsumitate = converter.parse_rent(item.syuzenTsumitateStr)
        else:
            item.kanrihiStr = specs.get("管理費", "")
            if item.kanrihiStr:
                item.kanrihi = converter.parse_rent(item.kanrihiStr)
            item.syuzenTsumitateStr = specs.get("修繕積立金", "")
            if item.syuzenTsumitateStr:
                item.syuzenTsumitate = converter.parse_rent(item.syuzenTsumitateStr)

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        item = super()._parsePropertyDetailPage(item, response)
        specs = self._get_specs(response)

        prop_name = getattr(item, "propertyName", "") or ""
        bukken_type = specs.get("物件種別", "") or specs.get("種別", "")
        is_building_land_only = (
            not specs.get("専有面積")
            and not specs.get("壁芯面積")
            and bool(specs.get("建物面積"))
            and bool(specs.get("土地面積"))
        )
        if (
            any(kw in prop_name for kw in ("一棟マンション", "一棟売"))
            or any(kw in bukken_type for kw in ("一棟", "アパート", "戸建", "土地"))
            or is_building_land_only
        ):
            from package.parser.baseParser import SkipPropertyException
            raise SkipPropertyException(f"DaikyoMansion: Non-mansion property skipped ({prop_name} / {bukken_type}).")

        item.madori = self._parseMadori(response, specs)
        
        item.senyuMensekiStr = specs.get("専有面積", "")
        if item.senyuMensekiStr:
            item.senyuMenseki = converter.parse_menseki(item.senyuMensekiStr)

        self._parse_floors(item, specs)

        # 築年月
        item.chikunengetsuStr = _first_spec(specs, "築年月", "築年", "完成時期")
        if item.chikunengetsuStr:
            item.chikunengetsu = converter.parse_chikunengetsu(item.chikunengetsuStr)

        item.balconyMensekiStr = specs.get("バルコニー面積", "")
        if item.balconyMensekiStr:
            item.balconyMenseki = converter.parse_menseki(item.balconyMensekiStr)

        item.soukosuStr = specs.get("総戸数", "")
        if item.soukosuStr:
            item.soukosu = converter.parse_numeric(item.soukosuStr)

        self._parse_kanri_syuzen(item, specs)

        item.kouzou = self._parseKouzou(response, specs)
        item.kanriKeitai = specs.get("管理形態", "")
        item.kanriKaisya = specs.get("管理会社", "")
        
        item.saikou = _first_spec(specs, "主要採光", "向き")
        item.saikouMuki = item.saikou
        item.saikouMukiStr = item.saikou
        item.saikouKadobeya = specs.get("角部屋", "")
        item.kadobeya = item.saikouKadobeya

        if getattr(item, "traffic", None):
            from package.parser.baseParser import SkipPropertyException
            from package.utils.data_validator import PropertyDataValidator
            if not PropertyDataValidator._has_traffic_minutes(item):
                raise SkipPropertyException(
                    f"Daikyo mansion missing source traffic minutes: {item.traffic}",
                    permanent=True,
                )

        return item

class DaikyoKodateParser(DaikyoParser, KodateParserBase):
    def _parsePriceStr(self, response, specs=None):
        return super()._parsePriceStr(response, specs)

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
        return (
            specs.get("構造", "")
            or specs.get("建物構造", "")
            or specs.get("構造・階建", "")
            or specs.get("所在階/構造・階建", "")
            or super()._parseKouzou(response, specs)
        )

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
        return DaikyoKodate()

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        item = super()._parsePropertyDetailPage(item, response)
        specs = self._get_specs(response)

        item.madori = self._parseMadori(response, specs)

        item.tochiMensekiStr = (
            specs.get("土地面積", "")
            or specs.get("敷地面積", "")
            or specs.get("土地公簿面積", "")
            or specs.get("公簿面積", "")
            or specs.get("区画面積", "")
        )
        if item.tochiMensekiStr:
            item.tochiMenseki = converter.parse_menseki(item.tochiMensekiStr)
        else:
            raise SkipPropertyException("DaikyoKodate: Non-kodate property mixed in search list.")

        item.tatemonoMensekiStr = specs.get("建物面積", "") or specs.get("延床面積", "")
        if item.tatemonoMensekiStr:
            item.tatemonoMenseki = converter.parse_menseki(item.tatemonoMensekiStr)

        item.kouzou = self._parseKouzou(response, specs)
        if not (item.kouzou or "").strip():
            raise SkipPropertyException("DaikyoKodate: kouzou empty (skip and try next)")

        item.kaisuStr = specs.get("階数", "") or specs.get("階建", "")
        if item.kaisuStr:
            item.kaisu = converter.parse_numeric(item.kaisuStr)

        item.kenpeiStr = specs.get("建ぺい率", "")
        if item.kenpeiStr:
            item.kenpei = converter.parse_ratio(item.kenpeiStr)

        item.yousekiStr = specs.get("容積率", "")
        if item.yousekiStr:
            item.youseki = converter.parse_ratio(item.yousekiStr)

        item.youtoChiiki = self._parseYoutoChiiki(response, specs)
        item.setsudou = self._parseSetsudou(response, specs)

        return item

class DaikyoTochiParser(DaikyoParser, TochiParserBase):
    def _parsePriceStr(self, response, specs=None):
        return super()._parsePriceStr(response, specs)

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
        return DaikyoTochi()

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        item = super()._parsePropertyDetailPage(item, response)
        specs = self._get_specs(response)

        item.tochiMensekiStr = specs.get("土地面積", "") or specs.get("敷地面積", "") or specs.get("土地公簿面積", "") or specs.get("公簿面積", "") or specs.get("区画面積", "")
        if item.tochiMensekiStr:
            item.tochiMenseki = converter.parse_menseki(item.tochiMensekiStr)
        else:
            from package.parser.baseParser import SkipPropertyException
            raise SkipPropertyException("DaikyoTochi: Non-tochi property mixed in search list.")



        item.kenchikuJoken = specs.get("建築条件", "")
        item.chimoku = self._parseChimoku(response, specs)
        
        item.kenpeiStr = specs.get("建ぺい率", "")
        if item.kenpeiStr:
            item.kenpei = converter.parse_ratio(item.kenpeiStr)

        item.yousekiStr = specs.get("容積率", "")
        if item.yousekiStr:
            item.youseki = converter.parse_ratio(item.yousekiStr)

        item.youtoChiiki = self._parseYoutoChiiki(response, specs)
        item.setsudou = self._parseSetsudou(response, specs)

        return item