from decimal import Decimal
# -*- coding: utf-8 -*-
import re
import logging
import urllib.parse
from bs4 import BeautifulSoup

from package.models.keikyu import KeikyuMansion, KeikyuKodate, KeikyuTochi
from package.parser.baseParser import KodateParserBase, ListItem, MansionParserBase, ParserBase, TochiParserBase
from package.utils import converter
from package.utils.selector_loader import SelectorLoader

RESERVE_FUND_KEY = "修繕積立金"
LABEL_KENPEI_YOUSEKI = "建ぺい率/容積率"


def _first_spec(specs: dict, *keys: str) -> str:
    for k in keys:
        v = specs.get(k)
        if v:
            return v
    return ""


def _parse_table_specs(response: BeautifulSoup) -> dict:
    specs = {}
    for table in response.select("table"):
        for tr in table.select("tr"):
            ths = tr.find_all("th")
            tds = tr.find_all("td")
            for i in range(min(len(ths), len(tds))):
                key = ths[i].get_text().strip().replace("\n", "").replace(" ", "")
                val = re.sub(r'\s+', ' ', tds[i].get_text().strip())
                specs[key] = val
    return specs


def _parse_dl_summary_specs(response: BeautifulSoup) -> dict:
    specs = {}
    for dl in response.select("dl.searchresult-detail-list"):
        for dt, dd in zip(dl.select("dt"), dl.select("dd")):
            key = dt.get_text().strip().replace("\n", "").replace(" ", "").replace("：", "")
            val = re.sub(r'\s+', ' ', dd.get_text().strip())
            specs[key] = val
    return specs


def _apply_spec_fallbacks(specs: dict) -> None:
    fallback_mappings = {
        "面積": ["専有面積", "建物面積", "建物延面積", "土地面積"],
        "管理費": ["管理費等", "管理費/月"],
        RESERVE_FUND_KEY: ["修繕積立金等", "修繕積立金/月", "積立金"],
        "交通": ["最寄り駅", "最寄駅", "アクセス"],
        "現現況": ["現況", "現状", "入居状況"],
        "建物構造": ["構造", "構造・規模"],
        "引渡": ["引渡時期", "引渡/入居時期"]
    }
    for std_key, alt_keys in fallback_mappings.items():
        for alt in alt_keys:
            if alt in specs and std_key not in specs:
                specs[std_key] = specs[alt]
            if std_key in specs and alt not in specs:
                specs[alt] = specs[std_key]


class KeikyuParser(ParserBase):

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

    BASE_URL = 'https://www.keikyu-sumai.com'
    property_type = ""

    def __init__(self, params=None):
        super().__init__()
        self.selectors = SelectorLoader.load('keikyu', self.property_type or 'mansion')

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


    async def parseNextPage(self, response: BeautifulSoup):
        for a in response.select(".paging a, .pager a"):
            text = a.get_text().strip()
            if "次" in text or ">" in text or "next" in text.lower():
                href = a.get("href")
                if href:
                    return self.getRootDestUrl(href)
        return ""

    async def parseRootPage(self, response: BeautifulSoup):
        detail_links = set()
        for a in response.select('a[href*="detail"]'):
            href = a.get("href")
            if href:
                full_url = self.getRootDestUrl(href)
                parsed = urllib.parse.urlparse(full_url)
                path = parsed.path
                if not path.endswith('/'):
                    path += '/'
                normalized = f"{self.BASE_URL}{path}"
                if normalized not in detail_links:
                    detail_links.add(normalized)
                    logging.debug(f"[Keikyu] Match detail link: {normalized}")
                    price = self._extract_card_price(a)
                    yield ListItem(url=normalized, price=price)

    def _get_specs(self, response: BeautifulSoup) -> dict:
        specs = _parse_table_specs(response)
        specs.update(_parse_dl_summary_specs(response))
        _apply_spec_fallbacks(specs)
        return specs

    def _split_address(self, address):
        return super()._split_address(address)

    def _apply_keikyu_traffic(self, item, specs: dict, response: BeautifulSoup | None = None) -> None:
        traffic_str = (
            specs.get("交通", "")
            or specs.get("路線・駅", "")
            or specs.get("最寄駅", "")
            or specs.get("アクセス", "")
            or specs.get("沿線・駅", "")
        )
        if not traffic_str and response is not None:
            m = re.search(r"[^\s]{1,20}線[^\n]{0,20}駅[^\n]{0,15}徒歩\s*\d+\s*分", response.get_text(" ", strip=True))
            if m:
                traffic_str = m.group(0).strip()
        if traffic_str:
            self._populateTraffic(item, traffic_str)
            if getattr(item, "railwayWalkMinute1", None) in (None, 0):
                m_walk = re.search(r"徒歩\s*(\d+)\s*分", traffic_str)
                if m_walk:
                    item.railwayWalkMinute1 = int(m_walk.group(1))
                    if not getattr(item, "railwayWalkMinute1Str", None):
                        item.railwayWalkMinute1Str = f"{m_walk.group(1)}分"

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        item = super()._parsePropertyDetailPage(item, response)
        specs = self._get_specs(response)
        
        # 物件名
        item.propertyName = self._parsePropertyName(response)
            
        # 価格
        price_val = specs.get("価格", "") or specs.get("販売価格", "")
        if price_val:
            item.priceStr = price_val
            item.price = converter.parse_price(item.priceStr)

        # 所在地
        addr_val = specs.get("所在地", "") or specs.get("住所", "")
        if addr_val:
            item.address = addr_val
            item.address1, item.address2, item.address3 = self._split_address(item.address)

        # 交通
        self._apply_keikyu_traffic(item, specs, response)

        item.biko = specs.get("備考", "") or specs.get("その他", "")
        item.genkyo = self._parseCurrentStatus(response, specs)
        item.tochikenri = self._parseRights(response, specs)
        item.torihiki = specs.get("取引態様", "")
        item.hikiwatashi = specs.get("引渡時期", "") or specs.get("引渡", "")

        return item

    def _parseImageUrls(self, response: BeautifulSoup, page_url: str = "") -> list[dict[str, str]]:
        """物件詳細 HTML から画像 URL 候補配列を抽出する。"""
        return self._extract_default_image_urls(response, page_url)

class KeikyuMansionParser(KeikyuParser, MansionParserBase):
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
        val = specs.get(RESERVE_FUND_KEY, "")
        return converter.parse_yen(val) if val and 'converter' in globals() else super()._parseReserveFund(response, specs)

    def _parseKenpei(self, response, specs=None):
        return super()._parseKenpei(response, specs)

    def _parseYouseki(self, response, specs=None):
        return super()._parseYouseki(response, specs)

    property_type = 'mansion'

    def createEntity(self):
        return KeikyuMansion()

    def _parse_floors(self, item, specs):
        item.kaisuStr = _first_spec(specs, "所在階/構造・階建", "所在階", "階数", "構造・規模")
        if item.kaisuStr:
            # 所在階の抽出 (例: 3階 / 地上10階)
            m = re.search(r'(\d{1,5})階', item.kaisuStr)
            if m:
                item.floorType_kai = int(m.group(1))
            # 地上階建の抽出
            m_chijo = re.search(r'(?:地上|造)(\d{1,5})階建', item.kaisuStr) or re.search(r'地上(\d{1,5})階', item.kaisuStr)
            if m_chijo:
                item.floorType_chijo = int(m_chijo.group(1))
            # 地下階建の抽出
            m_chika = re.search(r'地下(\d{1,5})階建', item.kaisuStr) or re.search(r'地下(\d{1,5})階', item.kaisuStr)
            if m_chika:
                item.floorType_chika = int(m_chika.group(1))
            else:
                item.floorType_chika = 0

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        item = super()._parsePropertyDetailPage(item, response)
        specs = self._get_specs(response)

        item.madori = self._parseMadori(response, specs)
        
        item.senyuMensekiStr = specs.get("専有面積", "")
        if item.senyuMensekiStr:
            item.senyuMenseki = converter.parse_menseki(item.senyuMensekiStr)

        self._parse_floors(item, specs)

        # 築年月
        item.chikunengetsuStr = _first_spec(specs, "築年月", "完成時期")
        if item.chikunengetsuStr:
            item.chikunengetsu = converter.parse_chikunengetsu(item.chikunengetsuStr)

        item.balconyMensekiStr = specs.get("バルコニー面積", "")
        if item.balconyMensekiStr:
            item.balconyMenseki = converter.parse_menseki(item.balconyMensekiStr)

        # 総戸数
        item.soukosuStr = specs.get("総戸数", "")
        if item.soukosuStr:
            item.soukosu = converter.parse_numeric(item.soukosuStr)

        item.kanrihiStr = _first_spec(specs, "管理費等（月額）", "管理費（月額）", "管理費", "管理費等")
        if item.kanrihiStr:
            item.kanrihi = converter.parse_rent(item.kanrihiStr)

        item.syuzenTsumitateStr = _first_spec(specs, "修繕積立金（月額）", RESERVE_FUND_KEY, "修繕積立金")
        if item.syuzenTsumitateStr:
            item.syuzenTsumitate = converter.parse_rent(item.syuzenTsumitateStr)

        item.kouzou = self._parseKouzou(response, specs)
        item.kanriKeitai = specs.get("管理形態", "")
        item.kanriKaisya = specs.get("管理会社", "")
        
        item.saikou = _first_spec(specs, "主要採光", "向き")
        item.saikouMuki = item.saikou
        item.saikouMukiStr = item.saikou
        item.saikouKadobeya = specs.get("角部屋", "")
        item.kadobeya = item.saikouKadobeya

        return item

class KeikyuKodateParser(KeikyuParser, KodateParserBase):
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
        return KeikyuKodate()

    def _apply_ratios(self, item, specs: dict) -> None:
        kenpei_val = specs.get("建ぺい率", "") or specs.get(LABEL_KENPEI_YOUSEKI, "")
        youseki_val = specs.get("容積率", "") or specs.get(LABEL_KENPEI_YOUSEKI, "")
        if "／" in kenpei_val or "/" in kenpei_val:
            parts = re.split(r"[/／]", kenpei_val)
            item.kenpeiStr = parts[0].strip()
            item.yousekiStr = parts[1].strip() if len(parts) > 1 else ""
        else:
            item.kenpeiStr = kenpei_val
            item.yousekiStr = youseki_val
        if item.kenpeiStr:
            item.kenpei = converter.parse_ratio(item.kenpeiStr)
        if item.yousekiStr:
            item.youseki = converter.parse_ratio(item.yousekiStr)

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
        item.kaisuStr = specs.get("階数", "") or specs.get("階建", "")
        if not item.kaisuStr and item.kouzou:
            m_kai = re.search(r'(\d{1,3})階建', item.kouzou)
            if m_kai:
                item.kaisuStr = m_kai.group(1)
        if item.kaisuStr:
            item.kaisu = converter.parse_numeric(item.kaisuStr)

        self._apply_ratios(item, specs)

        item.youtoChiiki = self._parseYoutoChiiki(response, specs)
        item.setsudou = self._parseSetsudou(response, specs)

        return item

class KeikyuTochiParser(KeikyuParser, TochiParserBase):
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
        return KeikyuTochi()

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        item = super()._parsePropertyDetailPage(item, response)
        specs = self._get_specs(response)

        item.tochiMensekiStr = specs.get("土地面積", "")
        if item.tochiMensekiStr:
            item.tochiMenseki = converter.parse_menseki(item.tochiMensekiStr)

        item.kenchikuJoken = specs.get("建築条件", "")
        item.chimoku = self._parseChimoku(response, specs)
        
        kenpei_val = specs.get("建ぺい率", "") or specs.get(LABEL_KENPEI_YOUSEKI, "")
        youseki_val = specs.get("容積率", "") or specs.get(LABEL_KENPEI_YOUSEKI, "")
        if "／" in kenpei_val or "/" in kenpei_val:
            parts = re.split(r"[/／]", kenpei_val)
            item.kenpeiStr = parts[0].strip()
            item.yousekiStr = parts[1].strip() if len(parts) > 1 else ""
        else:
            item.kenpeiStr = kenpei_val
            item.yousekiStr = youseki_val
        if item.kenpeiStr:
            item.kenpei = converter.parse_ratio(item.kenpeiStr)
        if item.yousekiStr:
            item.youseki = converter.parse_ratio(item.yousekiStr)

        item.youtoChiiki = self._parseYoutoChiiki(response, specs)
        item.setsudou = self._parseSetsudou(response, specs)

        return item