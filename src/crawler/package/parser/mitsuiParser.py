import asyncio
import importlib
import sys
import unicodedata

from bs4 import BeautifulSoup

from package.models.mitsui import MitsuiKodate, MitsuiMansion, MitsuiTochi

importlib.reload(sys)
import datetime
import logging
import re
from decimal import Decimal, InvalidOperation
from typing import Any

from package.parser.baseParser import (
    InvestmentParserBase,
    KodateParserBase,
    MansionParserBase,
    ParserBase,
    SkipPropertyException,
    TochiParserBase,
)
from package.utils import converter
from package.utils import logging_config  # noqa: F401
from package.utils.property_type_detector import PropertyTypeDetector
from package.utils.selector_loader import SelectorLoader

REGEX_DECIMAL = r'[\d\.]+'
REGEX_DIGITS = r'(\d+)'
REGEX_DECIMAL_GROUP = r"(\d+(?:\.\d+)?)"
ROAD_WIDTH_PREFIX = "前面道路幅員により"
RESERVE_FUND_KEY = "修繕積立金"
MANSION_KEYWORD = "マンション"
_TRANSIT_SPLIT_PATTERN = re.compile(
    r'((?:徒歩|停歩|バス)\s*\d+\s*分)\s*(?=[^\d\s]+[線駅「])'
)


class MitsuiParser(ParserBase):

    def _is_matching_html_property_type(
        self, response: BeautifulSoup | None, expected_type: str
    ) -> bool:
        """HTML のタイトル・本文・スペックから判定した種別が自パーサーの種別と一致するか確認する。"""
        if response is None or not expected_type:
            return False
        title = (response.title.get_text(" ", strip=True) if response.title else "") or ""
        specs = self._get_specs(response)
        html_text = response.get_text(" ", strip=True)[:2000]
        if not title and not specs and not html_text:
            return False
        detected = PropertyTypeDetector.detect(
            url="",
            title=title,
            html_text=html_text,
            specs=specs,
        )
        return detected == expected_type

    def _parseCurrentStatus(self, response, specs=None):
        target_specs = specs or self._get_specs(response)
        return target_specs.get("現況", "") or target_specs.get("現況状況", "")

    def _parseRights(self, response, specs=None):
        target_specs = specs or self._get_specs(response)
        return target_specs.get("権利", "") or target_specs.get("土地権利", "")

    def _parsePropertyName(self, response, specs=None):
        return super()._parsePropertyName(response, specs)

    property_type = ""
    BASE_URL='https://www.rehouse.co.jp'

    def __init__(self, params=None):
        super().__init__()
        self.selectors = SelectorLoader.load('mitsui', self.property_type)

    # _get_specs is now handled by ParserBase, so it's removed from here.
        
    def getCharset(self):
        return None  # Auto-detect

    def _parseTransport1(self, response: BeautifulSoup, specs=None) -> str:
        return super()._parseTransport1(response, specs)

    def createEntity(self):
        # Base implementation, overridden in concrete parser subclasses
        return None

    def getRootXpath(self):
        xpath = self.selectors.get('root_xpath', '')
        logging.trace(f"[{self.property_type}] root_xpath: {xpath}")
        return xpath

    def getRootDestUrl(self, link_url):
        if not link_url:
            return ""
        if link_url.startswith("http"):
            url = link_url
        elif link_url.startswith("/"):
            url = self.BASE_URL + link_url
        else:
            section = "tohshi" if self.property_type == "investment" else self.property_type
            url = f"{self.BASE_URL}/buy/{section}/{link_url}"
        return url

    async def parseRootPage(self, response):
        async for dest_url in self._parsePageCore(response, self.getRootXpath, self.getRootDestUrl):
            if not dest_url:
                continue
            if not dest_url.startswith("http"):
                dest_url = self.BASE_URL + ("/" if not dest_url.startswith("/") else "") + dest_url
            # 都道府県URL (/prefecture/XX/) の場合、市区町村選択親ページ (/city/) へ誘導
            if re.search(r'/prefecture/\d+/?$', dest_url):
                dest_url = dest_url.rstrip('/') + '/city/'
            yield dest_url

    def getAreaXpath(self):
        xpath = self.selectors.get('area_xpath', '')
        logging.trace(f"[{self.property_type}] area_xpath: {xpath}")
        return xpath

    def getAreaDestUrl(self, link_url):
        if not link_url:
            return ""
        # 親ページ自身 (/city/) はスキップ
        clean = link_url.split("?")[0].rstrip("/")
        if clean.endswith("/city"):
            return ""
        dest = self.BASE_URL + link_url if not link_url.startswith("http") else link_url
        separator = "&" if "?" in dest else "?"
        return f"{dest}{separator}limit=200"

    async def parseAreaPage(self, response):        
        async for dest_url in self._parsePageCore(response, self.getAreaXpath, self.getAreaDestUrl):
            if dest_url:
                yield dest_url

    def getPropertyListXpath(self):
        xpath = self.selectors.get('property_list_xpath', '')
        logging.trace(f"[{self.property_type}] property_list_xpath: {xpath}")
        return xpath

    def getPropertyListDestUrl(self, link_url):
        return self.BASE_URL + link_url

    async def parsePropertyListPage(self, response):
        async for item in self._parsePageCore(response, self.getPropertyListXpath, self.getPropertyListDestUrl):
            yield item

    async def getPropertyListNextPageUrl(self, response):
        await asyncio.sleep(0)
        logging.trace("getPropertyListNextPageUrl")
        try:
            if hasattr(response, 'select_one'):
                next_css = self.selectors.get('next_page_css', 'a.pagination-next, a.is-next, a[rel="next"]')
                next_el = response.select_one(next_css)
                if not next_el:
                    next_el = response.find('a', string=re.compile("次へ|次"))
                if next_el and next_el.get('href'):
                    href = next_el.get('href')
                    return href if href.startswith('http') else self.BASE_URL + href
        except (AttributeError, TypeError, ValueError, KeyError) as e:
            logging.warning(f"getPropertyListNextPageUrl exception: {e}")
        return ""

    def _get_specs(self, soup: BeautifulSoup):
        data = super()._get_specs(soup)
        if not soup:
            return data
        self._merge_td_header_specs(soup, data)
        return data

    @classmethod
    def _merge_td_header_specs(cls, soup: BeautifulSoup, data: dict) -> None:
        for tr in soup.find_all("tr"):
            if cls._is_in_noise_container(tr):
                continue
            cells = tr.find_all(["th", "td"])
            if len(cells) >= 2:
                cls._merge_cell_pairs(cells, data)

    @staticmethod
    def _merge_cell_pairs(cells, data: dict) -> None:
        for i in range(0, len(cells), 2):
            if i + 1 >= len(cells):
                continue
            key = re.sub(r"\s+", "", cells[i].get_text(strip=True))
            val = cells[i + 1].get_text(strip=True)
            if key and key not in data:
                data[key] = val
            key_spaced = cells[i].get_text(" ", strip=True)
            if key_spaced and key_spaced not in data:
                data[key_spaced] = val

    _LOAN_NOISE_WORDS = ("月々", "シミュレーション", "借入")
    _PRICE_LABELS = ("価格", "販売価格", "物件価格")
    _MITSUI_MANSION_PATH = "/buy/mansion/"
    _MITSUI_TOCHI_PATH = "/buy/tochi/"
    _MITSUI_KODATE_PATH = "/buy/kodate/"

    @classmethod
    def _clean_mitsui_price_text(cls, text: str) -> str:
        if not text or text in cls._PRICE_LABELS:
            return ""
        cleaned = re.split(r"[/／]|月々|借入|シミュレーション", str(text))[0].strip()
        if not cleaned or any(noise in cleaned for noise in cls._LOAN_NOISE_WORDS):
            return ""
        return cleaned

    def get_price_str(self, response: BeautifulSoup) -> str:
        specs = self._get_specs(response)
        for k in self._PRICE_LABELS:
            cleaned = self._clean_mitsui_price_text(specs.get(k, ""))
            if cleaned:
                return cleaned
        if response:
            for el in response.select(
                ".text-price-regular, .price, .mod-price, span.priceNum, td.price, .priceText, .detail-price, .bukken-price"
            ):
                if not self._is_valid_selling_price_element(el):
                    continue
                cleaned = self._clean_mitsui_price_text(el.get_text(strip=True))
                if cleaned:
                    return cleaned
        return self._clean_mitsui_price_text(super().get_price_str(response))

    def get_address(self, response: BeautifulSoup) -> str:
        addr = super().get_address(response)
        if addr:
            addr = re.sub(r'GoogleMaps.*$', '', addr).strip()
        return addr

    def _validate_price_or_skip(self, item, response: BeautifulSoup) -> None:
        body_text = response.get_text(" ", strip=True) if response else ""
        price_str_val = str(item.priceStr or "").strip()
        if price_str_val in ("未定", "価格未定", "販売価格未定") or (
            (not item.price or item.price <= 0)
            and ("価格未定" in body_text or "予定価格" in body_text or "分譲カタログ" in body_text or price_str_val in ("-", "―", "相談", "応相談"))
        ):
            raise SkipPropertyException(
                f"Mitsui property skipped due to undetermined/zero price: {getattr(item, 'pageUrl', '')} ({item.priceStr})"
            )

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        # 掲載終了・成約済物件の早期検出 (Issue #1255)
        page_url = getattr(item, "pageUrl", "")
        self._raise_if_listing_ended(response, page_url)

        item = super()._parsePropertyDetailPage(item, response)

        item.propertyName = self.get_property_name(response)
        item.priceStr = self.get_price_str(response)
        item.price = self.get_price(response)
        self._validate_price_or_skip(item, response)
        item.address = self.get_address(response)
        
        item.address1 = self._parseAddress1(response)
        item.address2 = self._parseAddress2(response)
        item.address3 = self._parseAddress3(response)

        item.hikiwatashi = self.get_hikiwatashi(response)
        item.genkyo = self.get_genkyo(response)
        item.tochikenri = self.get_rights(response)
        item.sonotaHiyouStr = self._parseSonotaHiyou(response)
        item.torihiki = self._parseTorihiki(response)
        item.biko = self._parseBiko(response)
        
        # 築年月の追加
        item.chikunengetsuStr = self.get_chikunengetsu_str(response)
        item.chikunengetsu = self.get_chikunengetsu(response)
        
        # Traffic
        traffic_lines = self._parseTrafficLines(response)
        item.railwayCount = len(traffic_lines)
        traffic_str = "  ".join(traffic_lines)
        item.traffic = traffic_str
        self._populateTraffic(item, traffic_str)
        # populate individual parsed traffic fields for first 4 entries
        if not getattr(item, "railway1", None):
            item.railway1 = self._parseRailway1(response)
        if not getattr(item, "station1", None):
            item.station1 = self._parseStation1(response)
        if getattr(item, "railwayWalkMinute1", None) in (None, 0):
            walk1 = self._parseRailwayWalkMinute1(response)
            if walk1:
                item.railwayWalkMinute1 = walk1
        if not getattr(item, "railwayWalkMinute1Str", None):
            item.railwayWalkMinute1Str = self._parseRailwayWalkMinute1Str(response)
        if not getattr(item, "busStation1", None):
            item.busStation1 = self._parseBusStation1(response)
        if getattr(item, "busWalkMinute1", None) in (None, 0):
            bus1 = self._parseBusWalkMinute1(response)
            if bus1:
                item.busWalkMinute1 = bus1
        if not getattr(item, "busWalkMinute1Str", None):
            item.busWalkMinute1Str = self._parseBusWalkMinute1Str(response)
        if hasattr(item, "busUse1") and not getattr(item, "busUse1", None):
            item.busUse1 = self._parseBusUse1(response)

        # ヘッダー行誤登録防止ガード (Issue #917)
        self._assert_not_header_row(item)

        return item

    def _parseChikunengetsuStr(self, response, _specs=None):
        return self.get_chikunengetsu_str(response)

    def _parseChikunengetsu(self, response, _specs=None):
        return self.get_chikunengetsu(response)

    def _parsePriceStr(self, response, _specs=None):
        return self.get_price_str(response)

    def _parsePrice(self, response, _specs=None):
        return self.get_price(response)


    def _parseAddress(self, response, _specs=None):
        return self.get_address(response)

    def _parseAddress1(self, response, _specs=None):
        address = self._parseAddress(response)
        pref, _, _ = self._split_address(address)
        return pref

    def _parseAddress2(self, response, _specs=None):
        address = self._parseAddress(response)
        _, city, _ = self._split_address(address)
        return city

    def _parseAddress3(self, response, _specs=None):
        address = self._parseAddress(response)
        _, _, town = self._split_address(address)
        return town.strip() if town else ""

    def _parseHikiwatashi(self, response, _specs=None):
        return self.get_hikiwatashi(response)

    def _parseGenkyo(self, response, _specs=None):
        return self.get_genkyo(response)

    def _parseTochikenri(self, response, _specs=None):
        return self.get_rights(response)

    def _parseSonotaHiyou(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get("その他費用", "")

    def _parseTorihiki(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get("取引態様", "")

    def _parseBiko(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get("備考", "")

    def _extract_traffic_from_soup(self, res) -> list[str]:
        lines = []
        for p in res.find_all("p"):
            text_parts = list(p.stripped_strings)
            if text_parts:
                lines.append(" ".join(text_parts))
        if not lines:
            text_parts = list(res.stripped_strings)
            if text_parts:
                lines = [" ".join(text_parts)]

        # If lines contain joined transit info without newlines (e.g. 六本木駅徒歩9分広尾駅徒歩13分)
        split_lines = []
        for line in lines:
            split_lines.extend(self._split_single_transit_line(line))
        return split_lines

    def _extract_traffic_from_selectors(self, response) -> list[str]:
        if not response:
            return []
        selectors = (
            ".traffic-detail", ".access-detail", ".property-traffic",
            ".detail-traffic", ".c-traffic", "div[class*='traffic']", "div[class*='access']",
            ".p-detail-traffic", "section[class*='access']", "section[class*='traffic']"
        )
        for sel in selectors:
            el = response.select_one(sel)
            if not el:
                continue
            lines = [s.strip() for s in el.stripped_strings if s.strip()]
            if lines:
                return lines
        return []

    @staticmethod
    def _is_traffic_label_tag(tag, labels: tuple[str, ...]) -> bool:
        if tag.name == "td" and not any(c in (tag.get("class") or []) for c in ("table-header", "label")):
            return False
        t_lbl = tag.get_text(strip=True)
        return any(lbl in t_lbl for lbl in labels)

    def _extract_traffic_from_th_dt(self, response) -> list[str]:
        if not response:
            return []
        labels = ("交通", "最寄り駅", "最寄駅", "沿線", "アクセス")
        for tag in response.find_all(["th", "dt", "td"]):
            if not self._is_traffic_label_tag(tag, labels) or not tag.parent:
                continue
            candidates = [el for el in tag.parent.find_all(["td", "dd"]) if el is not tag]
            if not candidates:
                continue
            extracted = self._extract_traffic_from_soup(candidates[0])
            if extracted:
                return extracted
        return []

    def _split_single_transit_line(self, line: str) -> list[str]:
        if re.search(r'(?:徒歩|停歩|バス)\s*\d+\s*分', line):
            norm = _TRANSIT_SPLIT_PATTERN.sub(r'\1\n', line)
            parts = [sl.strip() for sl in norm.split('\n') if sl.strip()]
            if len(parts) > 1:
                return parts
        return [line]

    def _extract_traffic_from_property_detail_infos(self, response) -> list[str]:
        if not response:
            return []
        for el in response.select(".property-detail-infos"):
            txt = el.get_text(" ", strip=True)
            if "交通" in txt:
                # 交通から所在地、価格、専有面積、土地面積等の後続項目の手前までを抽出
                after_traffic = txt.split("交通", 1)[1].strip()
                # 終端マーカーで分割
                delimiters = ["所在地", "価格", "専有面積", "土地面積", "建物面積", "間取り", "GoogleMaps"]
                for delim in delimiters:
                    if f" {delim}" in after_traffic:
                        after_traffic = after_traffic.split(f" {delim}", 1)[0].strip()
                if after_traffic:
                    return self._split_single_transit_line(after_traffic)
        return []

    def _extract_traffic_from_label_or_specs(self, response, _specs) -> list[str]:
        for label in ["最寄り駅", "交通", "沿線・駅", "アクセス"]:
            res = self._getValueByLabel(response, label) if hasattr(self, "_getValueByLabel") else None
            if res:
                extracted = self._extract_traffic_from_soup(res)
                if extracted:
                    return extracted
        specs = _specs if _specs is not None else self._get_specs(response)
        traffic_val = (
            specs.get("交通", "")
            or specs.get("最寄り駅", "")
            or specs.get("沿線・駅", "")
            or specs.get("アクセス", "")
        )
        lines = [t.strip() for t in traffic_val.split("\n") if t.strip()]
        if len(lines) == 1:
            return self._split_single_transit_line(lines[0])
        return lines

    def _parseTrafficLines(self, response, _specs=None):
        lines = self._extract_traffic_from_label_or_specs(response, _specs)
        if not lines:
            lines = self._extract_traffic_from_selectors(response) or self._extract_traffic_from_th_dt(response)
        if not lines:
            lines = self._extract_traffic_from_property_detail_infos(response)

        return [
            line for line in lines
            if line and not ("@context" in line or "schema" in line.lower() or "{" in line)
        ]

    def _parseRailwayCount(self, response, _specs=None):
        return len(self._parseTrafficLines(response))

    def _getTrafficField(self, response, index, field_to_get, default):
        lines = self._parseTrafficLines(response)
        if index > len(lines):
            return default
        line = lines[index - 1]
        handler = {
            "transfer": lambda: line,
            "railway": lambda: self._traffic_railway(line),
            "station": lambda: self._traffic_station(line),
            "railwayWalkMinuteStr": lambda: self._traffic_walk_str(line, default),
            "railwayWalkMinute": lambda: self._traffic_walk_int(line),
            "busWalkMinuteStr": lambda: self._traffic_bus_str(line, default),
            "busWalkMinute": lambda: self._traffic_bus_int(line),
            "busStation": lambda: default,
            "busUse": lambda: 1 if "バス" in line else 0,
        }.get(field_to_get)
        return handler() if handler else default

    @staticmethod
    def _traffic_railway(line: str) -> str:
        if "「" in line:
            m = re.search(r"^([^「]+)", line)
            return m.group(1).strip() if m else ""
        m = re.search(r"^([^\s]+)\s+([^\s]+)駅", line)
        if m:
            return m.group(1).strip()
        parts = line.split()
        return parts[0].strip() if parts else ""

    @staticmethod
    def _traffic_station(line: str) -> str:
        m = re.search(r"「([^」]{1,100})」|([^\s「」]{1,50})駅", line)
        if m:
            return (m.group(1) or m.group(2)).strip()
        return ""

    @staticmethod
    def _traffic_walk_str(line: str, default):
        m_walk = re.search(r"(?:徒歩|停歩)\s*(\d+)\s*分", line)
        return str(m_walk.group(1)) if m_walk else default

    @staticmethod
    def _traffic_walk_int(line: str) -> int:
        m_walk = re.search(r"(?:徒歩|停歩)\s*(\d+)\s*分", line)
        return int(m_walk.group(1)) if m_walk else 0

    @staticmethod
    def _traffic_bus_str(line: str, default):
        m_bus = re.search(r"バス\s*(\d+)\s*分", line)
        return str(m_bus.group(1)) if m_bus else default

    @staticmethod
    def _traffic_bus_int(line: str) -> int:
        m_bus = re.search(r"バス\s*(\d+)\s*分", line)
        return int(m_bus.group(1)) if m_bus else 0

    def _parseTransfer1(self, response, _specs=None): return self._getTrafficField(response, 1, 'transfer', "")
    def _parseRailway1(self, response, _specs=None): return self._getTrafficField(response, 1, 'railway', "")
    def _parseStation1(self, response, _specs=None): return self._getTrafficField(response, 1, 'station', "")
    def _parseRailwayWalkMinute1Str(self, response, _specs=None): return self._getTrafficField(response, 1, 'railwayWalkMinuteStr', "")
    def _parseRailwayWalkMinute1(self, response, _specs=None): return self._getTrafficField(response, 1, 'railwayWalkMinute', 0)
    def _parseBusStation1(self, response, _specs=None): return self._getTrafficField(response, 1, 'busStation', "")
    def _parseBusWalkMinute1Str(self, response, _specs=None): return self._getTrafficField(response, 1, 'busWalkMinuteStr', "")
    def _parseBusWalkMinute1(self, response, _specs=None): return self._getTrafficField(response, 1, 'busWalkMinute', 0)
    def _parseBusUse1(self, response, _specs=None): return self._getTrafficField(response, 1, 'busUse', 0)

    def _parseTransfer2(self, response, _specs=None): return self._getTrafficField(response, 2, 'transfer', "")
    def _parseRailway2(self, response, _specs=None): return self._getTrafficField(response, 2, 'railway', "")
    def _parseStation2(self, response, _specs=None): return self._getTrafficField(response, 2, 'station', "")
    def _parseRailwayWalkMinute2Str(self, response, _specs=None): return self._getTrafficField(response, 2, 'railwayWalkMinuteStr', "")
    def _parseRailwayWalkMinute2(self, response, _specs=None): return self._getTrafficField(response, 2, 'railwayWalkMinute', 0)
    def _parseBusStation2(self, response, _specs=None): return self._getTrafficField(response, 2, 'busStation', "")
    def _parseBusWalkMinute2Str(self, response, _specs=None): return self._getTrafficField(response, 2, 'busWalkMinuteStr', "")
    def _parseBusWalkMinute2(self, response, _specs=None): return self._getTrafficField(response, 2, 'busWalkMinute', 0)
    def _parseBusUse2(self, response, _specs=None): return self._getTrafficField(response, 2, 'busUse', 0)

    def _parseTransfer3(self, response, _specs=None): return self._getTrafficField(response, 3, 'transfer', "")
    def _parseRailway3(self, response, _specs=None): return self._getTrafficField(response, 3, 'railway', "")
    def _parseStation3(self, response, _specs=None): return self._getTrafficField(response, 3, 'station', "")
    def _parseRailwayWalkMinute3Str(self, response, _specs=None): return self._getTrafficField(response, 3, 'railwayWalkMinuteStr', "")
    def _parseRailwayWalkMinute3(self, response, _specs=None): return self._getTrafficField(response, 3, 'railwayWalkMinute', 0)
    def _parseBusStation3(self, response, _specs=None): return self._getTrafficField(response, 3, 'busStation', "")
    def _parseBusWalkMinute3Str(self, response, _specs=None): return self._getTrafficField(response, 3, 'busWalkMinuteStr', "")
    def _parseBusWalkMinute3(self, response, _specs=None): return self._getTrafficField(response, 3, 'busWalkMinute', 0)
    def _parseBusUse3(self, response, _specs=None): return self._getTrafficField(response, 3, 'busUse', 0)

    def _parseTransfer4(self, response, _specs=None): return self._getTrafficField(response, 4, 'transfer', "")
    def _parseRailway4(self, response, _specs=None): return self._getTrafficField(response, 4, 'railway', "")
    def _parseStation4(self, response, _specs=None): return self._getTrafficField(response, 4, 'station', "")
    def _parseRailwayWalkMinute4Str(self, response, _specs=None): return self._getTrafficField(response, 4, 'railwayWalkMinuteStr', "")
    def _parseRailwayWalkMinute4(self, response, _specs=None): return self._getTrafficField(response, 4, 'railwayWalkMinute', 0)
    def _parseBusStation4(self, response, _specs=None): return self._getTrafficField(response, 4, 'busStation', "")
    def _parseBusWalkMinute4Str(self, response, _specs=None): return self._getTrafficField(response, 4, 'busWalkMinuteStr', "")
    def _parseBusWalkMinute4(self, response, _specs=None): return self._getTrafficField(response, 4, 'busWalkMinute', 0)
    def _parseBusUse4(self, response, _specs=None): return self._getTrafficField(response, 4, 'busUse', 0)

    def _parseTransfer5(self, response, _specs=None): return self._getTrafficField(response, 5, 'transfer', "")
    def _parseRailway5(self, response, _specs=None): return self._getTrafficField(response, 5, 'railway', "")
    def _parseStation5(self, response, _specs=None): return self._getTrafficField(response, 5, 'station', "")
    def _parseRailwayWalkMinute5Str(self, response, _specs=None): return self._getTrafficField(response, 5, 'railwayWalkMinuteStr', "")
    def _parseRailwayWalkMinute5(self, response, _specs=None): return self._getTrafficField(response, 5, 'railwayWalkMinute', 0)
    def _parseBusStation5(self, response, _specs=None): return self._getTrafficField(response, 5, 'busStation', "")
    def _parseBusWalkMinute5Str(self, response, _specs=None): return self._getTrafficField(response, 5, 'busWalkMinuteStr', "")
    def _parseBusWalkMinute5(self, response, _specs=None): return self._getTrafficField(response, 5, 'busWalkMinute', 0)
    def _parseBusUse5(self, response, _specs=None): return self._getTrafficField(response, 5, 'busUse', 0)

    _COMPASS_DIR_RE = re.compile(r"([北東西南]+)")

    @staticmethod
    def _extract_road_haba_and_setsumen(value: str) -> tuple[str | None, str | None]:
        setsumen_pat = r'(?:接面|間口|接道長)[\s:：約]{0,6}(\d{1,5}(?:\.\d{1,3})?)\s{0,3}[mｍ]'
        haba_pat = r'(?:幅員|道路幅?|公道|私道)[\s:：約]{0,6}(\d{1,5}(?:\.\d{1,3})?)\s{0,3}[mｍ]'
        m_setsumen = re.search(setsumen_pat, value)
        setsumen_str = m_setsumen.group(1) if m_setsumen else None
        m_haba = re.search(haba_pat, value)
        if m_haba:
            return m_haba.group(1), setsumen_str
        cleaned = re.sub(setsumen_pat, '', value)
        m_any = re.search(r'(\d{1,5}(?:\.\d{1,3})?)\s{0,3}[mｍ]', cleaned)
        return (m_any.group(1) if m_any else None), setsumen_str

    @classmethod
    def _extract_road_kubun_and_muki(cls, text: str, default_str: str = "") -> tuple[str, str]:
        kubun = default_str
        for k in ("公道", "私道"):
            if k in text:
                kubun = k
                break
        m_muki = cls._COMPASS_DIR_RE.search(text)
        muki = m_muki.group(1) if m_muki else default_str
        return kubun, muki

    def _parse_single_setsudou_segment(self, wk_str: str) -> tuple[float, dict[str, Any]] | None:
        haba_str, setsumen_str = self._extract_road_haba_and_setsumen(wk_str)
        if not haba_str:
            return None
        try:
            haba = float(haba_str)
            kubun, muki = self._extract_road_kubun_and_muki(wk_str, "")
            return haba, {
                'douroHaba': Decimal(haba_str),
                'douroKubun': kubun,
                'douroMuki': muki,
                'setsumen': Decimal(setsumen_str) if setsumen_str else Decimal(0),
            }
        except (ValueError, ArithmeticError):
            return None

    def _parseSetudouDetails(self, setsudou):
        details: dict[str, Any] = {
            'douroHaba': Decimal(0),
            'douroKubun': "",
            'douroMuki': "",
            'setsumen': Decimal(0),
        }
        if not setsudou:
            return details

        max_haba = -1.0
        for wk_str in setsudou.split("、"):
            parsed = self._parse_single_setsudou_segment(wk_str)
            if parsed is not None and parsed[0] > max_haba:
                max_haba, details = parsed
        return details

    def _parseKenpeiDetails(self, value):
        if not value: return None
        if(value.find(ROAD_WIDTH_PREFIX)>-1 and value.find(ROAD_WIDTH_PREFIX + "前面道路幅員")==-1):
            s:str = value.split(ROAD_WIDTH_PREFIX)[1].split("％")[0]
            s=unicodedata.normalize("NFKD", s)
            s_obj = re.search(REGEX_DECIMAL, s)
            return s_obj.group() if s_obj else None
        else:
            try: return int(value.split("%")[0].strip())
            except Exception: return None

    def _parseYousekiDetails(self, value):
        return self._parseKenpeiDetails(value)

    def _parseImageUrls(self, response: BeautifulSoup, page_url: str = "") -> list[dict[str, str]]:
        """物件詳細 HTML から画像 URL 候補配列を抽出する。"""
        return self._extract_default_image_urls(response, page_url)



class MitsuiMansionParser(MitsuiParser, MansionParserBase):
    sectional_unit_guard_enabled = True

    def _parsePropertyName(self, response, specs=None):
        return super()._parsePropertyName(response, specs)

    def _parseRights(self, response, specs=None):
        return super()._parseRights(response, specs)

    def _parseYoutoChiiki(self, response, specs=None):
        return super()._parseYoutoChiiki(response, specs)

    def _parseCurrentStatus(self, response, specs=None):
        return super()._parseCurrentStatus(response, specs)


    def _parseFloor(self, response, specs=None) -> str:
        target_specs = specs or self._get_specs(response)
        return target_specs.get("階数", "") or target_specs.get("所在階", "") or super()._parseFloor(response, target_specs)

    def _parseSouKosu(self, response, specs=None):
        target_specs = specs or self._get_specs(response)
        val = target_specs.get("総戸数", "")
        if val:
            m = re.search(REGEX_DIGITS, val)
            return int(m.group(1)) if m else None
        return super()._parseSouKosu(response, target_specs)

    def _parseManagementFee(self, response, specs=None):
        target_specs = specs or self._get_specs(response)
        val = target_specs.get("管理費", "") or target_specs.get("管理費等", "")
        return converter.parse_yen(val) if val and 'converter' in globals() else super()._parseManagementFee(response, target_specs)

    def _parseReserveFund(self, response, specs=None):
        target_specs = specs or self._get_specs(response)
        val = target_specs.get(RESERVE_FUND_KEY, "")
        return converter.parse_yen(val) if val and 'converter' in globals() else super()._parseReserveFund(response, target_specs)

    def _parseKenpei(self, response, specs=None):
        return super()._parseKenpei(response, specs)

    def _parseYouseki(self, response, specs=None):
        return super()._parseYouseki(response, specs)

    property_type = 'mansion'

    def createEntity(self):
        return  MitsuiMansion()
    
    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        page_url = str(getattr(item, "pageUrl", "") or "").lower()
        if not getattr(item, "_switched_from_property_type", None) and any(p in page_url for p in (self._MITSUI_TOCHI_PATH, self._MITSUI_KODATE_PATH)):
            raise SkipPropertyException(f"Non-mansion URL in MitsuiMansionParser: {page_url}")
        item = super()._parsePropertyDetailPage(item, response)

        item.madori = self.get_madori(response)
        item.senyuMensekiStr = self.get_senyu_menseki_str(response) or self._parseSenyuMensekiStr(response)
        item.senyuMenseki = self.get_senyu_menseki(response) or self._parseSenyuMenseki(response)
        if not item.senyuMenseki or item.senyuMenseki <= 0:
            raise SkipPropertyException(f"MitsuiMansion missing senyuMenseki: {page_url}")
        item.kaisuStr = self._parseKaisuStr(response)
        item.kaisu = self._parseKaisu(response)
        item.kouzou = self.get_kouzou(response)

        item.kyutaishin = self._parseKyutaishin(response)

        item.balconyMensekiStr = self.get_balcony_menseki_str(response)
        item.balconyMenseki = self.get_balcony_menseki(response)
        
        item.saikou = self._parseSaikou(response)
        item.soukosuStr = self.get_soukosu_str(response)
        item.soukosu = self.get_soukosu(response)
        
        item.kanriKaisya = self._parseKanriKaisya(response)
        item.kanriKeitai = self._parseKanriKeitai(response)
        item.kanriKeitaiKaisya = self._parseKanriKeitaiKaisya(response)
        
        item.kanrihiStr = self._parseKanrihiStr(response)
        item.kanrihi = self.get_management_fee(response)
        
        item.syuzenTsumitateStr = self._parseSyuzenTsumitateStr(response)
        item.syuzenTsumitate = self.get_reserve_fund(response)

        item.tyusyajo = self._parseTyusyajo(response)
        item.bunjoKaisya = self._parseBunjoKaisya(response)
        item.sekouKaisya = self._parseSekouKaisya(response)
        
        # Derived fields from kaisu
        item.floorType_kai = self._parseFloorTypeKai(response)
        item.floorType_chijo = self._parseFloorTypeChijo(response)
        item.floorType_chika = self._parseFloorTypeChika(response)
        
        # Derived fields from kouzou
        item.floorType_kouzou = self._parseFloorTypeKouzou(response)
        
        # Others
        item.saikouKadobeya = self._parseSaikouKadobeya(response)
        item.kadobeya = item.saikouKadobeya
        item.senyouNiwaMenseki = self._parseSenyouNiwaMenseki(response)
        item.roofBalconyMenseki = self._parseRoofBalconyMenseki(response)
        
        # Derived metrics
        item.kanrihi_p_heibei = self._parseKanrihiPerHeibei(response)
        item.syuzenTsumitate_p_heibei = self._parseSyuzenPerHeibei(response)

        return item

    def _parseKouzou(self, response, specs=None):
        target_specs = specs or self._get_specs(response)
        return target_specs.get("建物構造", "") or target_specs.get("構造", "")

    def get_kaisu_str(self, response: BeautifulSoup) -> str:
        return self._parseKaisuStr(response)

    def get_floor(self, response: BeautifulSoup) -> int:
        return self._parseKaisu(response)

    _KAISU_CANDIDATE_LABELS = (
        "所在階",
        "所在階 / 階建",
        "所在階/階建",
        "所在階・階建",
        "階数",
        "階数 / 階建",
        "所在階/階数",
        "所在階・階数",
        "階",
    )

    def _parseKaisuStr(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        for label in self._KAISU_CANDIDATE_LABELS:
            val = target_specs.get(label)
            if val:
                return val

        if hasattr(self, "_getValueByLabel"):
            for label in self._KAISU_CANDIDATE_LABELS:
                tag = self._getValueByLabel(response, label)
                if tag:
                    return tag.get_text(strip=True) if hasattr(tag, "get_text") else str(tag)
        return ""

    def _parseKaisu(self, response, _specs=None):
        val = self._parseKaisuStr(response, specs=_specs)
        if val:
            try:
                m = re.search(REGEX_DIGITS, val)
                if m:
                    return int(m.group(1))
            except Exception: pass
        return 0

    def _convert_price_string(self, price_str):
        if not price_str: return 0
        if "万" in price_str or "億" in price_str: return converter.parse_price(price_str)
        return converter.parse_yen(price_str)


    def _parseMadori(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get("間取り", "")

    def _parseSenyuMensekiStr(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get("専有面積", "")

    def _parseSenyuMenseki(self, response, _specs=None):
        menseki_str = self._parseSenyuMensekiStr(response)
        return converter.parse_menseki(menseki_str) if menseki_str else Decimal(0)

    def _parseKyutaishin(self, response, _specs=None):
        dt = self._parseChikunengetsu(response)
        try:
            if dt and dt < datetime.date(1982, 1, 1):
                return 1
        except Exception: pass
        return 0

    def _parseBalconyMensekiStr(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get("バルコニー", "")
    
    def _parseBalconyMenseki(self, response, _specs=None):
         menseki_str = self._parseBalconyMensekiStr(response)
         return converter.parse_menseki(menseki_str) if menseki_str else None

    def _parseSaikou(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get("向き", "")

    def _parseSoukosuStr(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get("総戸数", "")

    def _parseChikunengetsu(self, response, _specs=None):
        chikunengetsu_str = self._parseChikunengetsuStr(response)
        return converter.parse_chikunengetsu(chikunengetsu_str) if chikunengetsu_str else None


    def _parseKanriKaisya(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get("管理会社", "")

    def _parseKanriKeitai(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get("管理形態(方式)", target_specs.get("管理形態", ""))

    def _parseKanriKeitaiKaisya(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get("管理員の勤務形態", "")

    def _parseKanrihiStr(self, response, _specs=None):
        if _specs is not None:
            return _specs.get("管理費", "") or _specs.get("管理費等", "")
        return self.get_management_fee_str(response)

    def _parseKanrihi(self, response, _specs=None):
        kanrihi_str = self._parseKanrihiStr(response, _specs)
        if kanrihi_str and "-" not in kanrihi_str:
            try:
                return int(str(kanrihi_str).replace(",", "").replace("円", "").split("/")[0].strip())
            except Exception:
                pass
        return 0

    def _parseSyuzenTsumitateStr(self, response, _specs=None):
        if _specs is not None:
            return _specs.get("修繕積立金", "") or _specs.get("修繕積立金等", "")
        return self.get_reserve_fund_str(response)

    def _parseSyuzenTsumitate(self, response, _specs=None):
        syuzen_str = self._parseSyuzenTsumitateStr(response, _specs)
        if syuzen_str and "-" not in syuzen_str:
            try:
                return int(str(syuzen_str).replace(",", "").replace("円", "").split("/")[0].strip())
            except Exception:
                pass
        return 0

    def _parseTyusyajo(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get("駐車場", "")

    def _parseBunjoKaisya(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get("分譲会社", "").replace(" (新築分譲時における売主)", "")

    def _parseSekouKaisya(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get("施工会社", "")



    def _parseFloorTypeKai(self, response, _specs=None):
        return self._parseKaisu(response)

    def _parseFloorTypeChijo(self, response, _specs=None):
        kaisu = self._parseKaisuStr(response)
        if not kaisu or " / 地上" not in kaisu: return None
        try: return int(kaisu.split(" / 地上")[1].split(" 地下")[0].replace("階", "").replace("建", ""))
        except Exception: return None

    def _parseFloorTypeChika(self, response, _specs=None):
        kaisu = self._parseKaisuStr(response)
        if not kaisu or " 地下" not in kaisu: return 0
        try: return int(kaisu.split(" 地下")[1].replace("階", "").replace("建", ""))
        except Exception: return 0

    def _parseFloorTypeKouzou(self, response, specs=None):
        kouzou = self._parseKouzou(response, specs)
        if not kouzou:
            return ""
        if "鉄骨鉄筋コンクリート" in kouzou: return "ＳＲＣ造"
        if "鉄筋コンクリート" in kouzou: return "ＲＣ造"
        if "鉄骨" in kouzou: return "Ｓ造"
        if "木造" in kouzou: return "木造"
        # Standard fallback mappings
        if "SRC" in kouzou or "ＳＲＣ" in kouzou: return "ＳＲＣ造"
        if "RC" in kouzou or "ＲＣ" in kouzou: return "ＲＣ造"
        if "S" in kouzou or "Ｓ" in kouzou: return "Ｓ造"
        return ""

    def _parseSaikouKadobeya(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get("角部屋", "")

    def _parseSenyouNiwaMenseki(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        s = target_specs.get("専用庭", "")
        if s:
            try: return converter.parse_menseki(s)
            except Exception: pass
        return Decimal(0)

    def _parseRoofBalconyMenseki(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        s = target_specs.get("ルーフバルコニー", "")
        if s:
            try: return converter.parse_menseki(s)
            except Exception: pass
        return Decimal(0)

    def _parseKanrihiPerHeibei(self, response, _specs=None):
        kanrihi = self.get_management_fee(response)
        menseki = self.get_senyu_menseki(response)
        if kanrihi and menseki:
            raw_val = kanrihi / menseki
            return round(Decimal(str(raw_val)), 3) if raw_val < 10000000 else None
        return None

    def _parseSyuzenPerHeibei(self, response, _specs=None):
        syuzen = self.get_reserve_fund(response)
        menseki = self.get_senyu_menseki(response)
        if syuzen and menseki:
            raw_val = syuzen / menseki
            return round(Decimal(str(raw_val)), 3) if raw_val < 10000000 else None
        return None

class MitsuiTochiParser(MitsuiParser, TochiParserBase):
    def _parsePropertyName(self, response, specs=None):
        return super()._parsePropertyName(response, specs)

    def _parseMaguchi(self, response, specs=None):
        return super()._parseMaguchi(response, specs)

    def _parseCurrentStatus(self, response, specs=None):
        return super()._parseCurrentStatus(response, specs)


    def _parseRights(self, response, specs=None) -> str:
        target_specs = specs or self._get_specs(response)
        return target_specs.get("権利", "") or target_specs.get("土地権利", "") or super()._parseRights(response, target_specs)

    property_type = 'tochi'
    def createEntity(self):
        return  MitsuiTochi()

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        page_url = str(getattr(item, "pageUrl", "") or "").lower()
        if (
            not getattr(item, "_switched_from_property_type", None)
            and any(p in page_url for p in (self._MITSUI_MANSION_PATH, self._MITSUI_KODATE_PATH))
            and not self._is_matching_html_property_type(response, self.property_type)
        ):
            raise SkipPropertyException(f"Non-tochi URL in MitsuiTochiParser: {page_url}")
        item = super()._parsePropertyDetailPage(item, response)

        item.tochiMensekiStr = self._parseTochiMensekiStr(response)
        item.tochiMenseki = self._parseTochiMenseki(response)
        if not item.tochiMenseki or item.tochiMenseki <= 0:
            raise SkipPropertyException(f"MitsuiTochi missing tochiMenseki: {page_url}")
        item.kenchikuJoken = self._parseKenchikuJoken(response)
        item.chimoku = self._parseChimoku(response)
        
        item.setsudou = self._parseSetsudou(response)
        item.douroHaba = self._parseDouroHaba(response)
        item.douroKubun = self._parseDouroKubun(response)
        item.douroMuki = self._parseDouroMuki(response)
        item.setsumen = self._parseSetsumen(response)
        
        item.kenpeiStr = self._parseKenpeiStr(response)
        item.kenpei = self._parseKenpei(response)
        
        item.yousekiStr = self._parseYousekiStr(response)
        item.youseki = self._parseYouseki(response)
        
        item.youtoChiiki = self._parseYoutoChiiki(response)
        item.kuiki = self._parseKuiki(response)
        item.kokudoHou = self._parseKokudoHou(response)

        self._apply_tochi_road_eval_fields(item, response)
        return item

    def _apply_tochi_road_eval_fields(self, item, response: BeautifulSoup) -> None:
        """統一土地評価フィールドのパース ＆ 代入"""
        self._apply_maguchi_from_setsumen(item)
        self._apply_road_width_from_douro_haba(item)
        full_text = response.get_text()
        self._fallback_maguchi_from_text(item, full_text)
        self._fallback_road_width_from_text(item, full_text)
        self._apply_road_direction_and_type(item, full_text)
        self._apply_road_structure_and_okuyuki(item)

    @staticmethod
    def _apply_maguchi_from_setsumen(item) -> None:
        if item.setsumen is None:
            return
        item.maguchiStr = item.setsumen
        m = re.search(REGEX_DECIMAL_GROUP, str(item.maguchiStr))
        if m:
            item.maguchi = Decimal(m.group(1))

    @staticmethod
    def _apply_road_width_from_douro_haba(item) -> None:
        if item.douroHaba is None:
            return
        item.roadWidthStr = item.douroHaba
        m = re.search(REGEX_DECIMAL_GROUP, str(item.roadWidthStr))
        if m:
            item.roadWidth = Decimal(m.group(1))

    @staticmethod
    def _fallback_maguchi_from_text(item, full_text: str) -> None:
        if getattr(item, "maguchi", None) is not None and item.maguchi != 0:
            return
        if getattr(item, "setsudou", None):
            m_maguchi = re.search(r"(?:約\s*)?([0-9.]{1,10})\s*[mｍ]", item.setsudou)
            if m_maguchi:
                item.maguchi = Decimal(m_maguchi.group(1))
                item.maguchiStr = f"{m_maguchi.group(1)}m"
                return
        if not full_text:
            return
        if getattr(item, "maguchi", None) is not None and item.maguchi != 0:
            return
        m_maguchi = re.search(
            r"(?:接道間口|接面|間口)[：:]?\s*(?:約\s*)?([0-9.]{1,10})\s*[mｍ]", full_text
        )
        if m_maguchi:
            item.maguchi = Decimal(m_maguchi.group(1))
            item.maguchiStr = f"{m_maguchi.group(1)}m"

    @staticmethod
    def _fallback_road_width_from_text(item, full_text: str) -> None:
        if getattr(item, "roadWidth", None) is not None and item.roadWidth != 0:
            return
        if not full_text:
            return
        m_width = re.search(r"幅員[：:]?\s*(?:約\s*)?([0-9.]{1,10})\s*[mｍ]", full_text) or re.search(
            r"接道[：:]?[^\n\r\t]{0,100}?(?:約\s*)?([0-9.]{1,10})\s*[mｍ]", full_text
        )
        if m_width:
            try:
                width_val = Decimal(m_width.group(1))
                if 0 < width_val <= 50:
                    item.roadWidth = width_val
                    item.roadWidthStr = f"{width_val}m"
            except Exception:
                pass

    @staticmethod
    def _apply_road_direction_and_type(item, full_text: str) -> None:
        if not getattr(item, "roadDirection", None) and full_text:
            m_dir = re.search(r"接道[：:][^\n\r\t北東西南]*?([北東西南]+側)", full_text)
            if m_dir:
                item.roadDirection = m_dir.group(1).replace("側", "")
        if item.douroMuki and not item.roadDirection:
            item.roadDirection = item.douroMuki
        if item.douroKubun and not item.roadType:
            item.roadType = item.douroKubun

    @staticmethod
    def _apply_road_structure_and_okuyuki(item) -> None:
        if item.setsudou:
            structure_match = re.search(
                r"(角地|二方|三方|四方|敷延|袋小路|中間地|両面道路)", str(item.setsudou)
            )
            item.roadStructure = structure_match.group(1) if structure_match else "中間地"
        else:
            item.roadStructure = "中間地"
        if item.tochiMenseki and item.maguchi and item.maguchi > 0:
            item.okuyuki = round(item.tochiMenseki / item.maguchi, 2)
            item.okuyukiStr = f"{item.okuyuki}m"

    def _parseTochiMenseki(self, response, _specs=None):
        tochi_menseki_str = self._parseTochiMensekiStr(response)
        return converter.parse_menseki(tochi_menseki_str) if tochi_menseki_str else Decimal(0)

    def _parseTochiMensekiStr(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get("土地面積", "")

    def _parseKenchikuJoken(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get("建築条件", "")

    def _parseChimoku(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get("地目", "")

    def _parseSetsudou(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get("接道状況", "")

    def _parseDouroHaba(self, response, _specs=None):
        return self._parseSetudouDetails(self._parseSetsudou(response))['douroHaba']

    def _parseDouroKubun(self, response, _specs=None):
        return self._parseSetudouDetails(self._parseSetsudou(response))['douroKubun']

    def _parseDouroMuki(self, response, _specs=None):
        return self._parseSetudouDetails(self._parseSetsudou(response))['douroMuki']

    def _parseSetsumen(self, response, _specs=None):
        return self._parseSetudouDetails(self._parseSetsudou(response))['setsumen']

    def _parseKenpeiStr(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get("建ぺい率", "")

    def _parseKenpei(self, response, _specs=None):
        return self._parseKenpeiDetails(self._parseKenpeiStr(response))

    def _parseYousekiStr(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get("容積率", "")

    def _parseYouseki(self, response, _specs=None):
        return self._parseYousekiDetails(self._parseYousekiStr(response))

    def _parseYoutoChiiki(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get("用途地域", "")

    def _parseKuiki(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get("都市計画", "")

    def _parseKokudoHou(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get("国土法", "")

    def _parseSetudouDetails(self, value):
        res = {'douroHaba': "0", 'douroKubun': "", 'douroMuki': "", 'setsumen': "0"}
        if not value:
            return res
        kubun, muki = self._extract_road_kubun_and_muki(value, "")
        res['douroKubun'] = kubun
        res['douroMuki'] = muki
        haba_str, setsumen_str = self._extract_road_haba_and_setsumen(value)
        if haba_str:
            res['douroHaba'] = haba_str
        if setsumen_str:
            res['setsumen'] = setsumen_str
        return res

    def _parseKenpeiDetails(self, value):
        if not value: return 0
        return converter.parse_numeric(value) or 0

    def _parseYousekiDetails(self, value):
        return self._parseKenpeiDetails(value)

class MitsuiKodateParser(MitsuiParser, KodateParserBase):
    def _parsePropertyName(self, response, specs=None):
        return super()._parsePropertyName(response, specs)

    def _parseCurrentStatus(self, response, specs=None):
        return super()._parseCurrentStatus(response, specs)


    def _parseMadori(self, response, specs=None) -> str:
        target_specs = specs or self._get_specs(response)
        return target_specs.get("間取り", "") or target_specs.get("間取", "") or super()._parseMadori(response, target_specs)

    def _parseChikunengetsu(self, response, specs=None):
        return super()._parseChikunengetsu(response, specs)

    def _parseRights(self, response, specs=None) -> str:
        target_specs = specs or self._get_specs(response)
        return target_specs.get("権利", "") or target_specs.get("土地権利", "") or super()._parseRights(response, target_specs)

    property_type = 'kodate'
    def createEntity(self):
        return  MitsuiKodate()

    def get_table_value_sub(self, tr):
        val = tr.select_one('.table-data')
        if val: return val.get_text(strip=True)
        tds = tr.select('td')
        return tds[1].get_text(strip=True) if len(tds) > 1 else ""

    @staticmethod
    def _is_non_residential_without_madori(item) -> bool:
        if getattr(item, "madori", ""):
            return False
        prop_name = str(getattr(item, "propertyName", "") or "")
        non_residential_kw = ("工場", "倉庫", "事務所", "店舗")
        residential_kw = ("住宅", "戸建", "居宅", "住居", "マンション")
        return any(k in prop_name for k in non_residential_kw) and not any(
            k in prop_name for k in residential_kw
        )

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        page_url = str(getattr(item, "pageUrl", "") or "").lower().split("?", 1)[0]
        if (
            not getattr(item, "_switched_from_property_type", None)
            and any(p in page_url for p in (self._MITSUI_MANSION_PATH, self._MITSUI_TOCHI_PATH))
            and not self._is_matching_html_property_type(response, self.property_type)
        ):
            raise SkipPropertyException(f"Non-kodate URL in MitsuiKodateParser: {page_url}")
        item = super()._parsePropertyDetailPage(item, response)

        item.madori = self.get_madori(response) or self._parseMadori(response)
        if self._is_non_residential_without_madori(item):
            raise SkipPropertyException(
                f"Non-residential property without madori in MitsuiKodateParser: {item.propertyName} ({page_url})"
            )

        item.tatemonoMensekiStr = self._parseTatemonoMensekiStr(response)
        item.tatemonoMenseki = self._parseTatemonoMenseki(response)
        
        item.tochiMensekiStr = self._parseTochiMensekiStr(response)
        item.tochiMenseki = self._parseTochiMenseki(response)
        if (not item.tatemonoMenseki or item.tatemonoMenseki <= 0) and (
            not item.tochiMenseki or item.tochiMenseki <= 0
        ):
            raise SkipPropertyException(f"MitsuiKodate missing both areas: {page_url}")
        if getattr(item, "price", None) is not None and 0 < float(item.price) < 1_000_000:
            raise SkipPropertyException(f"MitsuiKodate anomalous low price ({item.price}): {page_url}")
        
        item.kaisuKouzou = self._parseKaisuKouzou(response)
        item.kouzou = self._parseKouzou(response)
        item.kaisu = self._parseKaisu(response)
        item.kaisuStr = self._parseKaisuStr(response)
        
        item.tyusyajo = self._parseTyusyajo(response)
        item.chimoku = self._parseChimoku(response)
        
        item.setsudou = self._parseSetsudou(response)
        item.douroHaba = self._parseDouroHaba(response)
        item.douroKubun = self._parseDouroKubun(response)
        item.douroMuki = self._parseDouroMuki(response)
        item.setsumen = self._parseSetsumen(response)
        
        item.kenpeiStr = self._parseKenpeiStr(response)
        item.kenpei = self._parseKenpei(response)
        
        item.yousekiStr = self._parseYousekiStr(response)
        item.youseki = self._parseYouseki(response)
        
        item.youtoChiiki = self._parseYoutoChiiki(response)
        item.kuiki = self._parseKuiki(response)

        return item

    def _parseTatemonoMensekiStr(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get("建物面積", target_specs.get("延床面積", ""))

    def _parseTatemonoMenseki(self, response, _specs=None):
        tatemono_menseki_str = self._parseTatemonoMensekiStr(response)
        return converter.parse_menseki(tatemono_menseki_str) if tatemono_menseki_str else Decimal(0)

    def _parseTochiMensekiStr(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get("土地面積", "")

    def _parseTochiMenseki(self, response, _specs=None):
        tochi_menseki_str = self._parseTochiMensekiStr(response)
        return converter.parse_menseki(tochi_menseki_str) if tochi_menseki_str else Decimal(0)

    def _parseKaisuKouzou(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get("建物構造", "")

    def _parseKouzouFromKaisuKouzou(self, value):
        if not value: return ""
        if "その他" in value: return "その他"
        if "-" in value: return ""
        try: return value.split("造")[0].strip() + "造"
        except Exception: return value

    def _parseKaisuFromKaisuKouzou(self, value):
        if not value: return ""
        if "その他" in value:
            try: return value.split("その他")[1].strip()
            except Exception: return ""
        if "-" in value: return ""
        try: return value.split("造")[1].strip()
        except Exception: return value

    def _parseKaisuStrFromKaisuKouzou(self, value):
        if not value: return None
        stories_match = re.search(r'(\d{1,5})階建', value)
        return str(stories_match.group(1)) if stories_match else None

    def _parseKouzou(self, response, _specs=None):
        value = self._parseKaisuKouzou(response)
        return self._parseKouzouFromKaisuKouzou(value)

    def _parseKaisu(self, response, _specs=None):
        value = self._parseKaisuKouzou(response)
        return self._parseKaisuFromKaisuKouzou(value)

    def _parseKaisuStr(self, response, _specs=None):
        value = self._parseKaisuKouzou(response)
        return self._parseKaisuStrFromKaisuKouzou(value)

    def _parseTyusyajo(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get("駐車場", "")

    def _parseChimoku(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get("地目", "")

    def _parseSetsudou(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get("接道状況", "") or target_specs.get("道路状況", "") or super()._parseSetsudou(response, target_specs)

    def _parseDouroHaba(self, response, _specs=None):
        return self._parseSetudouDetails(response)['douroHaba']

    def _parseDouroKubun(self, response, _specs=None):
        return self._parseSetudouDetails(response)['douroKubun']

    def _parseDouroMuki(self, response, _specs=None):
        return self._parseSetudouDetails(response)['douroMuki']

    def _parseSetsumen(self, response, _specs=None):
        return self._parseSetudouDetails(response)['setsumen']

    def _parseKenpeiStr(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get("建ぺい率", "")

    def _parseKenpei(self, response, _specs=None):
        return self._parseKenpeiDetails(response)

    def _parseYousekiStr(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get("容積率", "")

    def _parseYouseki(self, response, _specs=None):
        return self._parseYousekiDetails(response)

    def _parseYoutoChiiki(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get("用途地域", "")

    def _parseKuiki(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get("都市計画", "")

    def _parseSetudouDetails(self, response, _specs=None):
        value = self._parseSetsudou(response)
        res = {'douroHaba': "0", 'douroKubun': "-", 'douroMuki': "-", 'setsumen': "0"}
        if not value:
            return res
        kubun, muki = self._extract_road_kubun_and_muki(value, "-")
        res['douroKubun'] = kubun
        res['douroMuki'] = muki
        haba_str, setsumen_str = self._extract_road_haba_and_setsumen(value)
        if haba_str:
            res['douroHaba'] = haba_str
        if setsumen_str:
            res['setsumen'] = setsumen_str
        return res

    def _parseKenpeiDetails(self, response, _specs=None):
        value = self._parseKenpeiStr(response)
        if not value: return 0
        return converter.parse_numeric(value) or 0

    def _parseYousekiDetails(self, response, _specs=None):
        value = self._parseYousekiStr(response)
        if not value: return 0
        return converter.parse_numeric(value) or 0


class MitsuiInvestmentParser(MitsuiParser, InvestmentParserBase):
    def _parsePropertyName(self, response, specs=None):
        return super()._parsePropertyName(response, specs)

    def _parseRights(self, response, specs=None):
        return super()._parseRights(response, specs)


    property_type = 'investment'
    _is_delegating: bool = False

    
    def getRootDestUrl(self, link_url):
        # 投資用トップからのリンクは相対パス(prefecture/13/)なので、プレフィックスを調整
        if link_url.startswith('prefecture/'):
            return self.BASE_URL + "/buy/tohshi/" + link_url
        return self.BASE_URL + link_url

    def createEntity(self):
        # Abstract or default to Kodate if instantiated directly (should not happen for scraping)
        from package.models.mitsui import MitsuiInvestmentKodate
        return MitsuiInvestmentKodate()

    def _get_specs(self, soup: BeautifulSoup):
        data = super()._get_specs(soup)
        if not soup:
            return data
        # Fallback for tables where headers are td (not th).
        # Store plain text (not Tags) so Decimal/str parsers never see Tag.replace failures.
        self._merge_td_header_specs(soup, data)
        return data

    @staticmethod
    def _merge_td_header_specs(soup: BeautifulSoup, data: dict) -> None:
        for tr in soup.find_all("tr"):
            cells = tr.find_all(["th", "td"])
            if len(cells) >= 2:
                MitsuiInvestmentParser._merge_cell_pairs(cells, data)

    @staticmethod
    def _merge_cell_pairs(cells, data: dict) -> None:
        for i in range(0, len(cells), 2):
            if i + 1 >= len(cells):
                continue
            key = re.sub(r"\s+", "", cells[i].get_text(strip=True))
            val = cells[i + 1].get_text(strip=True)
            if key and key not in data:
                data[key] = val
            # Also keep spaced form for legacy lookups.
            key_spaced = cells[i].get_text(" ", strip=True)
            if key_spaced and key_spaced not in data:
                data[key_spaced] = val

    @staticmethod
    def _check_land_exclusion(page_url: str, shumoku: str) -> None:
        """非投資用土地物件の除外判定"""
        is_bldg = any(b in shumoku for b in ("アパート", MANSION_KEYWORD, "ビル", "一棟", "戸建", "テラス"))
        if "/tochi/" in page_url or ("土地" in shumoku and not is_bldg):
            raise SkipPropertyException(f"Mitsui investment skipped non-investment land property: {page_url} (種別: {shumoku})")

    def _delegate_shumoku_parser(self, item, response: BeautifulSoup):
        """物件種目の動的判定と委譲処理 (Dynamic Dispatch)"""
        if getattr(self, '_is_delegating', False):
            return None
        specs = self._get_specs(response)
        shumoku = specs.get("物件種目") or specs.get("物件種別") or specs.get("種別") or ""
        page_url = getattr(item, "pageUrl", "") or ""
        self._check_land_exclusion(page_url, shumoku)

        if not shumoku:
            return None

        is_apartment_parser = self.__class__.__name__ == "MitsuiInvestmentApartmentParser"
        is_apt_building = "アパート" in shumoku or MANSION_KEYWORD in shumoku or "ビル" in shumoku

        target_cls: type[MitsuiInvestmentParser] | None = None
        if is_apt_building and not is_apartment_parser:
            target_cls = MitsuiInvestmentApartmentParser
        elif not is_apt_building and is_apartment_parser:
            target_cls = MitsuiInvestmentKodateParser

        if target_cls:
            parser = target_cls()
            parser._is_delegating = True
            new_item = parser.createEntity()
            new_item.pageUrl = item.pageUrl
            if hasattr(item, "_switched_from_property_type"):
                new_item._switched_from_property_type = item._switched_from_property_type
            return parser._parsePropertyDetailPage(new_item, response)
        return None

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        delegated_item = self._delegate_shumoku_parser(item, response)
        if delegated_item is not None:
            return delegated_item

        item = super()._parsePropertyDetailPage(item, response)
        
        item.grossYield = self._parseGrossYield(response)
        item.annualRent = self._parseAnnualRent(response)
        item.monthlyRent = self._parseMonthlyRent(response)
        item.currentStatus = self._parseCurrentStatus(response)
        item.kouzou = self._parseKouzou(response)
        item.chikunengetsuStr = self._parseChikunengetsuStr(response)
        item.chikunengetsu = self._parseChikunengetsu(response)
        item.kenpeiStr = self._parseKenpeiStr(response)
        item.kenpei = self._parseKenpei(response)
        item.yousekiStr = self._parseYousekiStr(response)
        item.youseki = self._parseYouseki(response)
        item.tochiMensekiStr = self._parseTochiMensekiStr(response)
        item.tochiMenseki = self._parseTochiMenseki(response)
        item.tatemonoMensekiStr = self._parseTatemonoMensekiStr(response)
        item.tatemonoMenseki = self._parseTatemonoMenseki(response)
        item.kaisuStr = self._parseKaisuStr(response)
        item.madori = self._parseMadori(response)
        item.youtoChiiki = self._parseYoutoChiiki(response)
        item.setsudou = self._parseSetsudou(response)
        item.tochikenri = self._parseTochikenri(response)
        item.chimoku = self._parseChimoku(response)

        return item

    def _parseGrossYield(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        yield_val = (
            target_specs.get("想定利回り")
            or target_specs.get("表面利回り")
            or target_specs.get("利回り")
            or target_specs.get("現行利回り")
            or ""
        )
        if not yield_val:
            for k, v in target_specs.items():
                if "利回" in str(k) and v:
                    yield_val = v
                    break
        text = str(yield_val).replace("%", "").replace("％", "").strip()
        if not text:
            return Decimal(0)
        m = re.search(REGEX_DECIMAL_GROUP, text)
        if not m:
            return Decimal(0)
        try:
            return Decimal(m.group(1))
        except (InvalidOperation, ValueError, TypeError):
            return Decimal(0)

    def _parseAnnualRent(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        rent_val = self._lookup_annual_rent_value(target_specs)
        if not rent_val:
            return 0
        return self._convert_annual_rent(str(rent_val))

    _ANNUAL_RENT_EXACT_KEYS = (
        "想定年収",
        "年間想定賃料",
        "想定賃料(年間)",
        "想定賃料（年間）",
        "想定賃料",
        "想定年額",
        "現行賃料(年間)",
        "現行賃料（年間）",
        "現行賃料 (年間)",
        "現行賃料",
    )

    @classmethod
    def _lookup_annual_rent_value(cls, specs: dict):
        for key in cls._ANNUAL_RENT_EXACT_KEYS:
            if specs.get(key):
                return specs[key]
        for k, v in specs.items():
            ks = re.sub(r"\s+", "", str(k))
            if ("想定" in ks or "現行" in ks) and ("賃料" in ks or "年収" in ks):
                return v
        return ""

    @staticmethod
    def _convert_annual_rent(rent_val: str):
        if "円" in rent_val and "万" not in rent_val:
            try:
                val = rent_val.replace(",", "").replace("円", "")
                val = re.sub(r"[（\(][^）\)]*[）\)]", "", val)
                return int(val)
            except (ValueError, TypeError):
                return 0
        return converter.parse_price(rent_val)

    def _parseMonthlyRent(self, response, _specs=None):
        annual_rent = self._parseAnnualRent(response)
        return (annual_rent // 12) if annual_rent else 0

    def _parseCurrentStatus(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get("現況", target_specs.get("賃貸状況", ""))


    def _parseKouzou(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get("構造", target_specs.get("建物構造", ""))

    def _parseChikunengetsuStr(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get("築年月", "")

    def _parseChikunengetsu(self, response, _specs=None):
        s = self._parseChikunengetsuStr(response)
        return converter.parse_chikunengetsu(s) if s else None

    def _parseTochiMensekiStr(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get("土地面積", "")

    def _parseTochiMenseki(self, response, _specs=None):
        land_area = self._parseTochiMensekiStr(response)
        if land_area:
             try: return Decimal(str(converter.parse_menseki(land_area)))
             except Exception: pass
        return Decimal(0)

    def _parseTatemonoMensekiStr(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get("建物面積", target_specs.get("専有面積", target_specs.get("延床面積", "")))

    def _parseTatemonoMenseki(self, response, _specs=None):
        bldg_area = self._parseTatemonoMensekiStr(response)
        if bldg_area:
             try: return Decimal(str(converter.parse_menseki(bldg_area)))
             except Exception: pass
        return Decimal(0)

    def _parseKaisuStr(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        kaisu = target_specs.get("階数", "")
        if kaisu: return kaisu
        kouzou = self._parseKouzou(response)
        if kouzou:
            stories_match = re.search(r'(\d{1,5})階', kouzou)
            if stories_match: return str(stories_match.group(1))
        return None

    def _parseMadori(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get("間取り", "")

    def _parseYoutoChiiki(self, response, specs=None): # Renamed from _parseZoning
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get("用途地域", "")

    def _parseSetsudou(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get("接道状況", "")

    def _parseTochikenri(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get("土地権利", "")

    def _parseChimoku(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get("地目", "")

    def _parseKenpeiStr(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get("建ぺい率", "")

    def _parseKenpei(self, response, _specs=None):
        return self._parseKenpeiDetails(self._parseKenpeiStr(response))

    def _parseYousekiStr(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get("容積率", "")

    def _parseYouseki(self, response, _specs=None):
        return self._parseYousekiDetails(self._parseYousekiStr(response))


# ========== Investment Kodate & Apartment Parsers ==========
# API endpoint separation: dedicated parsers for each property type

class MitsuiInvestmentKodateParser(MitsuiInvestmentParser, KodateParserBase):
    def _parsePropertyName(self, response, specs=None):
        return super()._parsePropertyName(response, specs)


    def _parseTochiMenseki(self, response, specs=None):
        return super()._parseTochiMenseki(response, specs)

    def _parseTatemonoMenseki(self, response, specs=None):
        return super()._parseTatemonoMenseki(response, specs)

    def _parseMadori(self, response, specs=None) -> str:
        target_specs = specs or self._get_specs(response)
        return target_specs.get("間取り", "") or target_specs.get("間取", "") or super()._parseMadori(response, target_specs)

    def _parseChikunengetsu(self, response, specs=None):
        return super()._parseChikunengetsu(response, specs)

    def _parseKouzou(self, response, specs=None):
        target_specs = specs or self._get_specs(response)
        return target_specs.get("建物構造", "") or target_specs.get("構造", "") or super()._parseKouzou(response, target_specs)

    def _parseKenpei(self, response, specs=None):
        return super()._parseKenpei(response, specs)

    def _parseYouseki(self, response, specs=None):
        return super()._parseYouseki(response, specs)

    def _parseRights(self, response, specs=None) -> str:
        target_specs = specs or self._get_specs(response)
        return target_specs.get("権利", "") or target_specs.get("土地権利", "") or super()._parseRights(response, target_specs)

    def _parseYoutoChiiki(self, response, specs=None) -> str:
        target_specs = specs or self._get_specs(response)
        return target_specs.get("用途地域", "") or super()._parseYoutoChiiki(response, target_specs)

    """
    Kodate (戸建て賃貸) 専用パーサー
    MitsuiInvestmentKodate モデルに保存
    一棟物件のみを対象（buildingTypes=1,2,3）
    """
    def createEntity(self):
        from package.models.mitsui import MitsuiInvestmentKodate
        return MitsuiInvestmentKodate()
    
    async def parseAreaPage(self, response):
        """
        一棟物件用のフィルタリング: buildingTypes=4 を付与 (戸建)
        4: 戸建
        """
        building_types = [4]
        
        async for base_url in self._parsePageCore(response, self.getAreaXpath, self.getAreaDestUrl):
            # Each area URL gets variant with buildingTypes=4
            for building_type in building_types:
                # Add buildingTypes parameter to existing URL
                separator = '&' if '?' in base_url else '?'
                filtered_url = f"{base_url}{separator}buildingTypes={building_type}"
                logging.debug(f"[Kodate] Generated URL with buildingTypes={building_type}: {filtered_url}")
                yield filtered_url
    
    def _delegate_mansion_url_if_apartment(self, item, page_url: str, response: BeautifulSoup):
        specs = self._get_specs(response)
        shumoku = specs.get("物件種目") or specs.get("物件種別") or specs.get("種別") or ""
        apt_keywords = (MANSION_KEYWORD, "アパート", "ビル", "区分所有", "店舗", "事務所")
        if any(kw in shumoku for kw in apt_keywords):
            parser = MitsuiInvestmentApartmentParser()
            parser._is_delegating = True
            new_item = parser.createEntity()
            new_item.pageUrl = page_url
            if hasattr(item, "_switched_from_property_type"):
                new_item._switched_from_property_type = item._switched_from_property_type
            return parser._parsePropertyDetailPage(new_item, response)
        raise SkipPropertyException(f"Mansion URL skipped in MitsuiInvestmentKodateParser: {page_url}")

    def _parsePropertyDetailPage(self, item, response:BeautifulSoup):
        page_url = getattr(item, "pageUrl", "") or ""
        if self._MITSUI_MANSION_PATH in page_url:
            return self._delegate_mansion_url_if_apartment(item, page_url, response)
        item = super()._parsePropertyDetailPage(item, response)
        if item.__class__ != self.createEntity().__class__:
            return item
        if (
            not getattr(item, "price", None)
            and not getattr(item, "tochiMenseki", None)
            and not getattr(item, "tatemonoMenseki", None)
        ):
            raise SkipPropertyException(f"MitsuiInvestmentKodate listing ended or empty: {page_url}")
        item.propertyType = "Kodate"
        return item


class MitsuiInvestmentApartmentParser(MitsuiInvestmentParser, InvestmentParserBase):
    def _parsePropertyName(self, response, specs=None):
        return super()._parsePropertyName(response, specs)

    def _parseRights(self, response, specs=None):
        return super()._parseRights(response, specs)


    def _parseGrossYield(self, response, specs=None):
        return super()._parseGrossYield(response, specs)

    def _parseAnnualRent(self, response, specs=None):
        return super()._parseAnnualRent(response, specs)

    def _parseChikunengetsu(self, response, specs=None):
        return super()._parseChikunengetsu(response, specs)

    def _parseKouzou(self, response, specs=None):
        return super()._parseKouzou(response, specs)

    def _parseTochiMenseki(self, response, specs=None):
        return super()._parseTochiMenseki(response, specs)

    def _parseTatemonoMenseki(self, response, specs=None):
        return super()._parseTatemonoMenseki(response, specs)

    """
    Apartment (アパート) 専用パーサー
    MitsuiInvestmentApartment モデルに保存
    区分所有物件のみを対象（/mansion/ パス）
    """
    def createEntity(self):
        from package.models.mitsui import MitsuiInvestmentApartment
        return MitsuiInvestmentApartment()

    async def parseAreaPage(self, response):
        """
        一棟物件用のフィルタリング: buildingTypes=2 を付与 (アパート)
        2: 一棟アパート
        """
        building_types = [2]
        
        async for base_url in self._parsePageCore(response, self.getAreaXpath, self.getAreaDestUrl):
            # Each area URL gets variant with buildingTypes=2
            for building_type in building_types:
                # Add buildingTypes parameter to existing URL
                separator = '&' if '?' in base_url else '?'
                filtered_url = f"{base_url}{separator}buildingTypes={building_type}"
                logging.debug(f"[Apartment] Generated URL with buildingTypes={building_type}: {filtered_url}")
                yield filtered_url

    async def parsePropertyListPage(self, response):
        """
        すべての中身を取得（一棟アパートとしてフィルタリング済みのため）
        """
        async for item in self._parsePageCore(response, self.getPropertyListXpath, self.getPropertyListDestUrl):
            yield item

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        # 掲載終了・成約済物件の早期検出 (Issue #1255)
        page_url = getattr(item, "pageUrl", "")
        self._raise_if_listing_ended(response, page_url)

        item = super()._parsePropertyDetailPage(item, response)
        if item.__class__ != self.createEntity().__class__:
            return item
        item.propertyType = "Apartment"
        
        item.soukosuStr = self._parseSoukosuStr(response)
        item.soukosu = self._parseSouKosu(response)
        item.kanrihi = self._parseKanrihi(response)
        item.syuzenTsumitate = self._parseSyuzenTsumitate(response)

        return item

    def _parseKanrihi(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return converter.parse_yen(target_specs["管理費"]) if "管理費" in target_specs else 0
    
    def _parseSyuzenTsumitate(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return converter.parse_yen(target_specs[RESERVE_FUND_KEY]) if RESERVE_FUND_KEY in target_specs else 0

    def _parseSoukosuStr(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        val = target_specs.get("総戸数", "")
        if val: return val
        
        # Fallback: Extract from "賃貸状況" (Rental Status) if available
        # Example value: "総戸数7戸、稼働戸数4戸"
        status = target_specs.get("賃貸状況", target_specs.get("現況", ""))
        if status:
            # Look for pattern like "総戸数X戸"
            match = re.search(r'総戸数\s*(\d+戸?)', status)
            if match:
                return f"総戸数{match.group(1)}"
        
        return ""

    def _parseSouKosu(self, response, _specs=None):
        self._get_specs(response)
        soukosu = 0
        total_units = self._parseSoukosuStr(response)
        if total_units:
             match = re.search(REGEX_DIGITS, total_units)
             if match: soukosu = int(match.group(1))

        if not soukosu:
             # Fallback logic to other fields if necessary, but keep it minimal
             pass
        return soukosu
