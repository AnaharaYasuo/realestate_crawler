from decimal import Decimal
# -*- coding: utf-8 -*-
import asyncio
import re
import logging
import urllib.parse
import requests
from package.utils.http_client import DEFAULT_HEADERS
from bs4 import BeautifulSoup

from package.models.keio import KeioMansion, KeioKodate, KeioTochi
from package.parser.baseParser import KodateParserBase, MansionParserBase, ParserBase, TochiParserBase
from package.utils import converter
from package.utils.selector_loader import SelectorLoader

def _first_spec(specs: dict, *keys: str) -> str:
    for k in keys:
        v = specs.get(k)
        if v:
            return v
    return ""


class KeioParser(ParserBase):

    def _parseCurrentStatus(self, response, specs=None):
        specs = specs or self._get_specs(response)
        return specs.get("現況", "") or specs.get("現況状況", "") or specs.get("建物現況", "")

    def _parseRights(self, response, specs=None):
        specs = specs or self._get_specs(response)
        return specs.get("権利", "") or specs.get("土地権利", "") or specs.get("土地の権利形態", "")

    def _parsePropertyName(self, response, specs=None):
        return super()._parsePropertyName(response, specs)

    def _parseTransport1(self, response, specs=None):
        return super()._parseTransport1(response, specs)

    def _parsePriceStr(self, response, specs=None):
        return super()._parsePriceStr(response, specs)

    BASE_URL = 'https://chukai.keiofudosan.co.jp'
    property_type = ""

    def __init__(self, params=None):
        self.selectors = SelectorLoader.load('keio', self.property_type)

    def getCharset(self):
        return "utf-8"

    def _parsePrice(self, response: BeautifulSoup, specs=None):
        return super()._parsePrice(response, specs)

    def _parseAddress(self, response: BeautifulSoup, specs=None):
        return super()._parseAddress(response, specs)




    def getRootDestUrl(self, link_url):
        if link_url.startswith('http'):
            url = link_url
        elif link_url.startswith('/'):
            url = self.BASE_URL + link_url
        else:
            url = self.BASE_URL + "/sale/search/area/pref_13/" + link_url

        # パラメータ重複除去
        parsed = urllib.parse.urlparse(url)
        params = urllib.parse.parse_qsl(parsed.query)
        seen = set()
        clean_params = []
        for k, v in params:
            if k not in seen:
                clean_params.append((k, v))
                seen.add(k)
        query = urllib.parse.urlencode(clean_params)
        return urllib.parse.urlunparse((parsed.scheme, parsed.netloc, parsed.path, parsed.params, query, parsed.fragment))

    current_page_num = 1
    current_base_url = ""

    def _get_request_headers(self) -> dict:
        return {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36',
            'Accept': 'application/json, text/javascript, */*; q=0.01',
            'Referer': 'https://chukai.keiofudosan.co.jp/',
        }

    @staticmethod
    def _raise_if_service_unavailable(resp, url: str) -> None:
        from package.parser.baseParser import ServiceUnavailableException, SiteMaintenanceException

        if getattr(resp, "status_code", 200) != 503:
            return
        resp_text = getattr(resp, "text", "") or ""
        if any(m in resp_text for m in ("利用停止", "メンテナンス", "システムメンテナンス")):
            raise SiteMaintenanceException(f"HTTP Status 503 Site Maintenance: {url}")
        raise ServiceUnavailableException(f"HTTP Status 503 Service Unavailable: {url}")

    async def getResponseBs(self, session, url, charset=None) -> BeautifulSoup:
        self.current_base_url = url
        if "get_search_result_sale" in url:
            from package.parser.baseParser import ServerBusyException

            headers = dict(DEFAULT_HEADERS)
            headers.update(self._get_request_headers())
            try:
                resp = await asyncio.to_thread(requests.get, url, headers=headers, timeout=20)
                self._raise_if_service_unavailable(resp, url)
                data = resp.json() if hasattr(resp, "json") and callable(resp.json) else {}
                html = data.get("html", "") if isinstance(data, dict) else ""
                return BeautifulSoup(html, "html.parser")
            except ServerBusyException:
                raise
            except Exception as e:
                logging.warning(f"Keio REST API fetch error: {e}")
                return BeautifulSoup("", "html.parser")
        return await super().getResponseBs(session, url, charset)

    def _build_page_url(self, target_page, href):
        if target_page and self.current_base_url:
            parsed = urllib.parse.urlparse(self.current_base_url)
            query = dict(urllib.parse.parse_qsl(parsed.query))
            query["page_num"] = str(target_page)
            new_query = urllib.parse.urlencode(query)
            return urllib.parse.urlunparse((parsed.scheme, parsed.netloc, parsed.path, parsed.params, new_query, parsed.fragment))
        if href and "page_num=" in href:
            return self.getRootDestUrl(href)
        return ""

    def _find_next_pager_el(self, response: BeautifulSoup):
        current = response.select_one("div.block_pager a.pager.current")
        if current:
            return current.find_next_sibling("a", class_="pager")
        for a in response.select("div.block_pager a.pager"):
            text = a.get_text().strip()
            if "次" in text or ">" in text:
                return a
        return None

    def _extract_target_page(self, el):
        target_page = el.get("data-page")
        if not target_page:
            t = el.get_text(strip=True)
            if t.isdigit():
                return t
        return target_page

    async def parseNextPage(self, response: BeautifulSoup):
        next_el = self._find_next_pager_el(response)
        if not next_el:
            return ""
        target_page = self._extract_target_page(next_el)
        href = next_el.get("href")
        return self._build_page_url(target_page, href)

    def _extract_price_from_card(self, a):
        card = a.find_parent(class_=re.compile(r'item|box|card|cassette', re.I)) or a.parent
        if not card:
            return None
        p_elem = card.find(class_=re.compile(r'price', re.I)) or card.find(string=re.compile(r'[0-9,.]+\s*万円'))
        if not p_elem:
            return None
        text = p_elem.get_text(strip=True) if hasattr(p_elem, "get_text") else str(p_elem).strip()
        return converter.parse_price(text)

    def _extract_keio_item(self, a, detail_links: set, base_search_url: str):
        from package.api.differential import ListItem
        href = a.get("href")
        if not href or "/sale/" not in href or not href.strip("/").split("/")[-1].isdigit():
            return None
        full_url = urllib.parse.urljoin(base_search_url, href)
        parsed = urllib.parse.urlparse(full_url)
        normalized = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
        if normalized in detail_links:
            return None
        detail_links.add(normalized)
        logging.debug(f"[Keio] Match detail link: {normalized}")
        return ListItem(url=normalized, price=self._extract_price_from_card(a))

    async def parseRootPage(self, response: BeautifulSoup):
        detail_links = set()
        base_search_url = "https://chukai.keiofudosan.co.jp/sale/search/area/pref_13/"

        for a in response.find_all("a", class_="abs_link"):
            item = self._extract_keio_item(a, detail_links, base_search_url)
            if item:
                yield item

    def _get_specs(self, response: BeautifulSoup) -> dict:
        specs = super()._get_specs(response)
        for table in response.select("table.spec_table_default, table"):
            for tr in table.select("tr"):
                ths = tr.find_all("th")
                tds = tr.find_all("td")
                for i in range(min(len(ths), len(tds))):
                    key = ths[i].get_text().strip().replace("\n", "").replace(" ", "")
                    val = tds[i].get_text().strip()
                    # 不要なテキスト（住宅ローンシミュレーションへのリンク等）の除外
                    val = val.replace('ローンシミュレーション', '').strip()
                    val = re.sub(r'\s+', ' ', val)
                    specs[key] = val
        return specs

    def _split_address(self, address):
        return super()._split_address(address)

    @staticmethod
    def _parseTrafficLines(traffic_str: str) -> list:
        """交通セルを1路線1行に分割する。

        <br> 区切りが get_text() で消え「徒歩12分多摩モノレール…」と連結されるため、
        「徒歩N分」の直後で改行を補ってから分割する（徒歩分数の取りこぼし防止）。
        """
        text = re.sub(r'(徒歩\s*[0-9０-９]+\s*分)(?=\S)', r'\1\n', traffic_str or "")
        lines = re.split(r'\n|[ \t]{2,}', text)
        return [t.strip() for t in lines if t.strip()]

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        item = super()._parsePropertyDetailPage(item, response)
        specs = self._get_specs(response)
        item.propertyName = self._parsePropertyName(response)
            
        # 価格
        price_val = specs.get("価格", "")
        if price_val:
            item.priceStr = price_val
            item.price = converter.parse_price(item.priceStr)

        # 所在地
        addr_val = specs.get("所在地", "")
        if addr_val:
            item.address = addr_val
            item.address1, item.address2, item.address3 = self._split_address(item.address)

        # 交通
        traffic_str = specs.get("交通", "")
        if traffic_str:
            self._populateTraffic(item, self._parseTrafficLines(traffic_str))

        item.biko = specs.get("備考", "")
        item.genkyo = self._parseCurrentStatus(response, specs)
        item.tochikenri = self._parseRights(response, specs)
        item.torihiki = specs.get("取引態様", "")
        item.hikiwatashi = specs.get("引渡時期", "") or specs.get("引渡", "")

        return item

    def _parseImageUrls(self, response: BeautifulSoup, page_url: str = "") -> list[dict[str, str]]:
        """物件詳細 HTML から画像 URL 候補配列を抽出する。"""
        return self._extract_default_image_urls(response, page_url)

class KeioMansionParser(KeioParser, MansionParserBase):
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
        return KeioMansion()

    def _parse_floors(self, item, specs):
        item.kaisuStr = _first_spec(specs, "所在階/階数", "所在階/構造・階建", "所在階", "階数")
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

    def _apply_keio_fees(self, item, specs: dict) -> None:
        item.kanrihiStr = specs.get("管理費", "") or specs.get("管理費等", "")
        item.syuzenTsumitateStr = specs.get("修繕積立金", "")
        combined_fee = specs.get("管理費/修繕積立金", "") or specs.get("管理費・修繕積立金", "") or specs.get("管理費等（月額）", "") or specs.get("管理費等(月額)", "")
        if combined_fee and ("/" in combined_fee or "／" in combined_fee):
            parts = re.split(r'[/／]', combined_fee, 1)
            if not item.kanrihiStr:
                item.kanrihiStr = parts[0].strip()
            if not item.syuzenTsumitateStr and len(parts) > 1:
                item.syuzenTsumitateStr = parts[1].strip()
        if item.kanrihiStr:
            item.kanrihi = converter.parse_rent(item.kanrihiStr)
        if item.syuzenTsumitateStr:
            item.syuzenTsumitate = converter.parse_rent(item.syuzenTsumitateStr)

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        item = super()._parsePropertyDetailPage(item, response)
        specs = self._get_specs(response)

        item.madori = self._parseMadori(response, specs)
        
        item.senyuMensekiStr = specs.get("専有面積", "")
        if item.senyuMensekiStr:
            item.senyuMenseki = converter.parse_menseki(item.senyuMensekiStr)

        self._parse_floors(item, specs)

        # 築年月
        item.chikunengetsuStr = specs.get("築年月", "")
        if item.chikunengetsuStr:
            item.chikunengetsu = converter.parse_chikunengetsu(item.chikunengetsuStr)

        item.balconyMensekiStr = _first_spec(specs, "バルコニー面積", "屋外設備")
        if item.balconyMensekiStr:
            item.balconyMenseki = converter.parse_menseki(item.balconyMensekiStr)

        # 総戸数
        item.soukosuStr = specs.get("総戸数", "")
        if item.soukosuStr:
            item.soukosu = converter.parse_numeric(item.soukosuStr)

        self._apply_keio_fees(item, specs)

        item.kouzou = self._parseKouzou(response, specs)
        item.kanriKeitai = specs.get("管理形態", "")
        item.kanriKaisya = specs.get("管理会社", "")
        
        item.saikou = _first_spec(specs, "主要採光", "向き")
        item.saikouMuki = item.saikou
        item.saikouMukiStr = item.saikou
        item.saikouKadobeya = specs.get("角部屋", "")
        item.kadobeya = item.saikouKadobeya

        return item

class KeioKodateParser(KeioParser, KodateParserBase):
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
        return KeioKodate()

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        item = super()._parsePropertyDetailPage(item, response)
        specs = self._get_specs(response)

        item.madori = self._parseMadori(response, specs)

        item.tochiMensekiStr = specs.get("土地面積", "")
        if item.tochiMensekiStr:
            item.tochiMenseki = converter.parse_menseki(item.tochiMensekiStr)

        item.tatemonoMensekiStr = specs.get("建物面積", "")
        if item.tatemonoMensekiStr:
            item.tatemonoMenseki = converter.parse_menseki(item.tatemonoMensekiStr)

        # 築年月
        item.chikunengetsuStr = specs.get("築年月", "")
        if item.chikunengetsuStr:
            item.chikunengetsu = converter.parse_chikunengetsu(item.chikunengetsuStr)

        item.kouzou = self._parseKouzou(response, specs)
        item.kaisuStr = specs.get("階数", "") or specs.get("階建", "") or specs.get("構造・階建", "") or specs.get("規模", "")
        if item.kaisuStr:
            item.kaisu = converter.parse_numeric(item.kaisuStr)

        item.kenpeiStr = specs.get("建ぺい率", "")
        item.yousekiStr = specs.get("容積率", "")
        combined_ky = specs.get("建ぺい率/容積率", "") or specs.get("建ぺい率／容積率", "") or specs.get("建ぺい・容積率", "")
        if combined_ky and ("/" in combined_ky or "／" in combined_ky):
            ky_parts = re.split(r'[/／]', combined_ky, 1)
            if not item.kenpeiStr:
                item.kenpeiStr = ky_parts[0].strip()
            if not item.yousekiStr:
                item.yousekiStr = ky_parts[1].strip()
        if item.kenpeiStr:
            item.kenpei = converter.parse_ratio(item.kenpeiStr)
        if item.yousekiStr:
            item.youseki = converter.parse_ratio(item.yousekiStr)

        item.youtoChiiki = self._parseYoutoChiiki(response, specs)
        item.setsudou = self._parseSetsudou(response, specs)

        return item

class KeioTochiParser(KeioParser, TochiParserBase):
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
        return KeioTochi()

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        item = super()._parsePropertyDetailPage(item, response)
        specs = self._get_specs(response)

        item.tochiMensekiStr = specs.get("土地面積", "")
        if item.tochiMensekiStr:
            item.tochiMenseki = converter.parse_menseki(item.tochiMensekiStr)

        item.kenchikuJoken = specs.get("建築条件", "")
        item.chimoku = self._parseChimoku(response, specs)
        
        item.kenpeiStr = specs.get("建ぺい率", "")
        item.yousekiStr = specs.get("容積率", "")
        combined_ky = specs.get("建ぺい率/容積率", "") or specs.get("建ぺい率／容積率", "") or specs.get("建ぺい・容積率", "")
        if combined_ky and ("/" in combined_ky or "／" in combined_ky):
            ky_parts = re.split(r'[/／]', combined_ky, 1)
            if not item.kenpeiStr:
                item.kenpeiStr = ky_parts[0].strip()
            if not item.yousekiStr:
                item.yousekiStr = ky_parts[1].strip()
        if item.kenpeiStr:
            item.kenpei = converter.parse_ratio(item.kenpeiStr)
        if item.yousekiStr:
            item.youseki = converter.parse_ratio(item.yousekiStr)

        item.youtoChiiki = self._parseYoutoChiiki(response, specs)
        item.setsudou = self._parseSetsudou(response, specs)

        return item