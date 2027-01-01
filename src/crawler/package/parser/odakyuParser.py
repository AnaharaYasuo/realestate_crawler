from package.utils.road_parser import apply_road_details_to_item
import re
import urllib.parse
from decimal import Decimal
from typing import ClassVar

# -*- coding: utf-8 -*-
from bs4 import BeautifulSoup

from package.models.odakyu import (
    OdakyuInvestment,
    OdakyuKodate,
    OdakyuMansion,
    OdakyuTochi,
)
from package.parser.baseParser import (
    IncompatiblePropertyTypeException,
    InvestmentParserBase,
    KodateParserBase,
    ListingEndedException,
    ListItem,
    MansionParserBase,
    ParserBase,
    TochiParserBase,
)
from package.utils import converter
from package.utils.property_type_detector import PropertyTypeDetector
from package.utils.selector_loader import SelectorLoader


class OdakyuParser(ParserBase):

    def _parseCurrentStatus(self, response, specs=None):
        specs = specs or self._get_specs(response)
        return specs.get("現況", "") or specs.get("現況状況", "")

    def _parseRights(self, response, specs=None):
        specs = specs or self._get_specs(response)
        return specs.get("権利", "") or specs.get("土地権利", "")

    def _parseTransport1(self, response, specs=None):
        return super()._parseTransport1(response, specs)

    BASE_URL = 'https://www.odakyu-chukai.com'
    property_type = ''

    def __init__(self, params=None):
        super().__init__()
        self.selectors = SelectorLoader.load('odakyu', self.property_type or 'mansion')

    def getCharset(self):
        return "utf-8"

    def getRootDestUrl(self, link_url):
        if link_url.startswith('http'):
            return link_url
        if link_url.startswith('/'):
            return self.BASE_URL + link_url
        return self.BASE_URL + '/' + link_url

    async def parseNextPage(self, response: BeautifulSoup):
        # 1. ページャー内の直接タグ検索
        next_tag = (
            response.select_one(".paging li.next a")
            or response.select_one(".pagenation-block li.next a")
            or response.select_one(".pager li.next a")
            or response.select_one(".pagination li.next a")
            or response.select_one("a[rel='next']")
        )
        if next_tag:
            href = next_tag.get("href")
            if href:
                return self.getRootDestUrl(href)

        # 2. ページネーション内の「次へ」またはテキスト探索
        for a in response.select(".paging a, .pager a, .pagenation-block a, .pagination a, nav.pager a"):
            text = a.get_text().strip()
            if "次" in text or "next" in text.lower() or text in (">", "»", "＞"):
                href = a.get("href")
                if href:
                    return self.getRootDestUrl(href)
        return ""

    def _normalize_detail_url(self, href: str) -> str | None:
        if self.property_type == 'investment':
            # 投資一覧は /mansion/detail/ID/ 等を返す。/detail/ID/ へ潰すと 404 になる (Issue #317)
            legacy_base = "https://www.odakyu-chukai.com"
            if href.startswith("http"):
                full_url = href
            else:
                full_url = legacy_base + ("/" if not href.startswith("/") else "") + href
            m = re.search(
                r'/(?P<kind>mansion|house|kodate|land|tochi|invest)/detail/(?P<id>[A-Za-z0-9\-]+)',
                full_url,
            )
            if not m:
                return None
            return f"{legacy_base}/{m.group('kind')}/detail/{m.group('id')}/"
        full_url = self.getRootDestUrl(href)
        path = urllib.parse.urlparse(full_url).path
        if not path.endswith('/'):
            path += '/'
        return f"{self.BASE_URL}{path}"

    async def parseRootPage(self, response: BeautifulSoup):
        detail_links = set()
        # 投資用と居住用でパターン分岐 (/mansion/detail/, /house/detail/, /land/detail/, /detail/)
        if self.property_type == 'investment':
            pattern = re.compile(
                r'/(?:mansion|house|kodate|land|tochi|invest)/detail/[A-Za-z0-9\-]+'
            )
        else:
            pattern = re.compile(r'/(?:mansion|house|kodate|land|tochi)/detail/[A-Za-z0-9\-]+')

        for a in response.find_all("a", href=pattern):
            href = a.get("href")
            if not href:
                continue
            normalized = self._normalize_detail_url(href)
            if normalized and normalized not in detail_links:
                detail_links.add(normalized)
                price = self._extract_card_price(a)
                yield ListItem(url=normalized, price=price)

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        # 不要なマップ・ボタンなどを取り除く
        for btn in response.find_all(class_=re.compile(r'btn|button|map', re.IGNORECASE)):
            btn.decompose()
            
        item = super()._parsePropertyDetailPage(item, response)

        item.propertyName = self._parsePropertyName(response)
        item.priceStr = self._parsePriceStr(response)
        item.price = self._parsePrice(response)
        item.address = self._parseAddress(response)

        # 住所分割
        if item.address:
            item.address1, item.address2, item.address3 = self._split_address(item.address)

        # 交通
        traffic_lines = self._parseTrafficLines(response)
        self._populateTraffic(item, traffic_lines)
        self._apply_odakyu_access_routes(item, traffic_lines)
        self._apply_odakyu_distance_fallback(item, response)

        # 共通スペック
        specs = self._get_specs(response)
        item.biko = specs.get("備考", "") or specs.get("その他", "")
        item.genkyo = self._parseCurrentStatus(response, specs)
        item.hikiwatashi = specs.get("引渡時期", "") or specs.get("引渡", "")
        item.tochikenri = self._parseRights(response, specs)
        item.torihiki = specs.get("取引態様", "")

        return item

    def _parsePropertyName(self, response: BeautifulSoup, _specs=None):
        for h1 in response.find_all("h1"):
            text = h1.get_text(" ", strip=True)
            if text:
                return text
        title_el = response.select_one(".detailTitle h2")
        if title_el:
            return title_el.get_text(" ", strip=True)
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

    @staticmethod
    def _split_odakyu_traffic_text(access_str: str) -> list[str]:
        if not access_str:
            return []
        text = re.sub(r"((?:徒歩|停歩|歩)\s*[0-9０-９]{1,3}\s*分)(?=\S)", r"\1\n", access_str)
        raw_lines = [ln.strip() for ln in re.split(r"[\r\n]+", text) if ln.strip()]
        traffic_lines = []
        for raw_line in raw_lines:
            parts = [p.strip() for p in re.split(r"[、\s]+", raw_line) if p.strip()]
            current_line = []
            for part in parts:
                current_line.append(part)
                if ("徒歩" in part or "停歩" in part) and "分" in part:
                    traffic_lines.append(" ".join(current_line))
                    current_line = []
            if current_line:
                traffic_lines.append(" ".join(current_line))
        return traffic_lines

    @staticmethod
    def _extract_dd_lines(dd) -> list[str]:
        dd_copy = BeautifulSoup(str(dd), "html.parser")
        for br in dd_copy.find_all("br"):
            br.replace_with("\n")
        return [
            re.sub(r"\s+", " ", ln).strip()
            for ln in dd_copy.get_text().splitlines()
            if ln.strip()
        ]

    def _parseTrafficLines(self, response: BeautifulSoup):
        best_lines: list[str] = []
        for dl in response.find_all("dl"):
            if self._is_in_noise_container(dl):
                continue
            for dt, dd in zip(dl.find_all("dt"), dl.find_all("dd")):
                if dt.get_text(strip=True) != "交通":
                    continue
                lines: list[str] = []
                for rl in self._extract_dd_lines(dd):
                    lines.extend(self._split_odakyu_traffic_text(rl))
                if len(lines) >= len(best_lines):
                    best_lines = lines
        if best_lines:
            return best_lines
        specs = self._get_specs(response)
        return self._split_odakyu_traffic_text(specs.get("交通", ""))

    @classmethod
    def _apply_odakyu_station_from_brackets(cls, item, line: str, idx: int) -> None:
        if "「" not in line or "」" not in line:
            return
        left = line.find("「")
        right = line.find("」", left)
        if right <= left:
            return
        r_name = line[:left].strip()
        s_name = cls._normalize_station_name(line[left + 1 : right])
        if r_name and hasattr(item, f"railway{idx}"):
            setattr(item, f"railway{idx}", r_name)
        if s_name and hasattr(item, f"station{idx}"):
            setattr(item, f"station{idx}", s_name)

    @classmethod
    def _apply_odakyu_walk_for_route(cls, item, line: str, idx: int) -> None:
        walk_str = cls._extract_walk_minutes(line)
        if walk_str:
            if hasattr(item, f"railwayWalkMinute{idx}"):
                setattr(item, f"railwayWalkMinute{idx}", int(walk_str))
            if hasattr(item, f"railwayWalkMinute{idx}Str"):
                setattr(item, f"railwayWalkMinute{idx}Str", walk_str)
        elif "バス" in line and getattr(item, f"railwayWalkMinute{idx}", None):
            setattr(item, f"railwayWalkMinute{idx}", None)
            if hasattr(item, f"railwayWalkMinute{idx}Str"):
                setattr(item, f"railwayWalkMinute{idx}Str", "")

    @classmethod
    def _apply_odakyu_bus_for_route(cls, item, line: str, idx: int) -> None:
        if "バス" not in line:
            return
        m_bus = re.search(r"バス\s*([0-9０-９]{1,3})\s*分", line)
        if m_bus:
            b_str = m_bus.group(1).translate(cls._ZENKAKU_DIGIT_TRANS)
            if hasattr(item, f"busUse{idx}"):
                setattr(item, f"busUse{idx}", 1)
            if hasattr(item, f"busWalkMinute{idx}"):
                setattr(item, f"busWalkMinute{idx}", int(b_str))
            if hasattr(item, f"busWalkMinute{idx}Str"):
                setattr(item, f"busWalkMinute{idx}Str", b_str)
        stop = cls._extract_bus_stop_from_text(line)
        if stop and hasattr(item, f"busStation{idx}"):
            setattr(item, f"busStation{idx}", stop)

    @classmethod
    def _apply_odakyu_route(cls, item, line: str, idx: int) -> None:
        if hasattr(item, f"transfer{idx}"):
            setattr(item, f"transfer{idx}", line)
        cls._apply_odakyu_station_from_brackets(item, line, idx)
        cls._apply_odakyu_walk_for_route(item, line, idx)
        cls._apply_odakyu_bus_for_route(item, line, idx)

    @staticmethod
    def _apply_odakyu_distance_fallback(item, response: BeautifulSoup) -> None:
        if getattr(item, "railwayWalkMinute1", None) or getattr(item, "busTime1", None):
            return
        body_txt = response.get_text(" ", strip=True) if response else ""
        compact_txt = re.sub(r"\s+", "", body_txt)
        m_dist = re.search(r"駅約?(\d{2,5})m", compact_txt)
        if not m_dist:
            return
        dist_m = int(m_dist.group(1))
        if dist_m <= 0:
            return
        walk_min = (dist_m + 79) // 80
        if hasattr(item, "railwayWalkMinute1"):
            item.railwayWalkMinute1 = walk_min
        if hasattr(item, "railwayWalkMinute1Str"):
            item.railwayWalkMinute1Str = str(walk_min)
        if hasattr(item, "transport1") and item.transport1 and "徒歩" not in str(item.transport1):
            item.transport1 = f"{item.transport1} 徒歩{walk_min}分"

    @classmethod
    def _apply_odakyu_access_routes(cls, item, traffic_lines: list[str]) -> None:
        if not traffic_lines:
            return
        if hasattr(item, "railwayCount"):
            item.railwayCount = len(traffic_lines)
        for idx, line in enumerate(traffic_lines[:5], start=1):
            cls._apply_odakyu_route(item, line, idx)

    def _parseImages(self, response: BeautifulSoup):
        images = []
        for img in response.select(".photo img, .slideWrap img, .mainPhoto img"):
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

class OdakyuMansionParser(OdakyuParser, MansionParserBase):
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
        raw = (
            specs.get("構造", "")
            or specs.get("建物構造", "")
            or specs.get("建物構造・階数", "")
            or super()._parseKouzou(response, specs)
        )
        # "軽量鉄骨 2階建て" / "RC造2階建て" — keep structure token.
        return str(raw or "").strip()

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
        self.ModelClass = OdakyuMansion

    def createEntity(self):
        return OdakyuMansion()

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        page_url = getattr(item, "pageUrl", "") or getattr(self, "_last_url", "") or ""
        host = (urllib.parse.urlparse(page_url).hostname or "").lower()
        title_text = response.title.get_text(" ", strip=True) if response.title else ""
        if host == "ls1.odakyu-chukai.com" or any(
            kw in title_text for kw in ("売店舗", "売り店舗", "売事務所", "売り事務所", "一棟", "売ビル")
        ):
            raise IncompatiblePropertyTypeException(
                f"Non-mansion commercial/LS1 property on Odakyu mansion parser: {title_text or page_url}",
                permanent=True,
            )
        item = super()._parsePropertyDetailPage(item, response)
        specs = self._get_specs(response)

        item.madori = self._parseMadori(response, specs)
        item.senyuMensekiStr = specs.get("専有面積", "")
        if item.senyuMensekiStr:
            item.senyuMenseki = converter.parse_menseki(item.senyuMensekiStr)

        item.kaisuStr = specs.get("所在階", "") or specs.get("階数", "")
        item.soukosuStr = specs.get("総戸数", "")
        if item.soukosuStr:
            item.soukosu = converter.parse_numeric(item.soukosuStr)

        item.chikunengetsuStr = specs.get("築年月", "")
        if item.chikunengetsuStr:
            item.chikunengetsu = converter.parse_chikunengetsu(item.chikunengetsuStr)

        item.kanrihiStr = specs.get("管理費", "")
        if item.kanrihiStr:
            item.kanrihi = converter.parse_yen(item.kanrihiStr)
        item.syuzenTsumitateStr = specs.get("修繕積立金", "")
        if item.syuzenTsumitateStr:
            item.syuzenTsumitate = converter.parse_yen(item.syuzenTsumitateStr)

        item.kouzou = self._parseKouzou(response, specs)
        item.kanriKeitai = specs.get("管理形態", "")
        item.kanriKaisya = specs.get("管理会社", "")
        item.balconyMensekiStr = specs.get("バルコニー面積", "")
        item.saikou = specs.get("主要採光面", "")

        return item

class OdakyuKodateParser(OdakyuParser, KodateParserBase):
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
        raw = (
            specs.get("構造", "")
            or specs.get("建物構造", "")
            or specs.get("建物構造・階数", "")
            or super()._parseKouzou(response, specs)
        )
        # "軽量鉄骨 2階建て" / "RC造2階建て" — keep structure token.
        return str(raw or "").strip()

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
        self.ModelClass = OdakyuKodate

    def createEntity(self):
        return OdakyuKodate()

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        item = super()._parsePropertyDetailPage(item, response)
        specs = self._get_specs(response)

        item.tochiMensekiStr = specs.get("土地面積", "")
        if item.tochiMensekiStr:
            item.tochiMenseki = converter.parse_menseki(item.tochiMensekiStr)

        item.tatemonoMensekiStr = specs.get("建物面積", "")
        if item.tatemonoMensekiStr:
            item.tatemonoMenseki = converter.parse_menseki(item.tatemonoMensekiStr)

        item.kouzou = self._parseKouzou(response, specs)
        item.kaisuStr = specs.get("階数", "")
        if item.kaisuStr:
            item.kaisu = converter.parse_numeric(item.kaisuStr)

        item.madori = self._parseMadori(response, specs)
        item.chikunengetsuStr = specs.get("築年月", "")
        if item.chikunengetsuStr:
            item.chikunengetsu = converter.parse_chikunengetsu(item.chikunengetsuStr)

        item.kenpeiStr = specs.get("建ぺい率", "")
        if item.kenpeiStr:
            item.kenpei = converter.parse_ratio(item.kenpeiStr)
        item.yousekiStr = specs.get("容積率", "")
        if item.yousekiStr:
            item.youseki = converter.parse_ratio(item.yousekiStr)

        item.youtoChiiki = self._parseYoutoChiiki(response, specs)
        item.kuiki = specs.get("都市計画", "")
        item.setsudou = self._parseSetsudou(response, specs)
        apply_road_details_to_item(item, item.setsudou)

        return item

class OdakyuTochiParser(OdakyuParser, TochiParserBase):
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
        self.ModelClass = OdakyuTochi

    def createEntity(self):
        return OdakyuTochi()

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        item = super()._parsePropertyDetailPage(item, response)
        specs = self._get_specs(response)

        item.tochiMensekiStr = specs.get("土地面積", "")
        if item.tochiMensekiStr:
            item.tochiMenseki = converter.parse_menseki(item.tochiMensekiStr)

        item.kenpeiStr = specs.get("建ぺい率", "")
        if item.kenpeiStr:
            item.kenpei = converter.parse_ratio(item.kenpeiStr)
        item.yousekiStr = specs.get("容積率", "")
        if item.yousekiStr:
            item.youseki = converter.parse_ratio(item.yousekiStr)

        item.youtoChiiki = self._parseYoutoChiiki(response, specs)
        item.kuiki = specs.get("都市計画", "")
        item.setsudou = self._parseSetsudou(response, specs)
        apply_road_details_to_item(item, item.setsudou)
        item.chimoku = self._parseChimoku(response, specs)
        item.kenchikuJoken = specs.get("建築条件", "")

        return item


class OdakyuInvestmentParser(OdakyuParser, InvestmentParserBase):
    # Site bug (2026-09): invest cards use href="//detail/V…//" which resolves to
    # host "detail" and all /{kind}/detail/V…/ patterns 404. Yield is only on the
    # list card (estate-info-catch). List-card parse is the production path until
    # detail pages are restored. kouzou is rarely on the card → not required here.
    EXPECTED_SPEC_FIELDS_BY_TYPE: ClassVar[dict] = {
        **getattr(ParserBase, "EXPECTED_SPEC_FIELDS_BY_TYPE", {}),
        "investment": ["price", "address", "grossYield", "annualRent"],
    }

    def _parsePropertyName(self, response: BeautifulSoup, _specs=None):
        title_el = (
            response.select_one("h1.dF")
            or response.select_one(".dF.aisC")
            or response.select_one(".detailTitle h2")
            or response.find("h1")
        )
        if title_el:
            # Strip nested navigation button/link text if present
            el_copy = BeautifulSoup(str(title_el), "html.parser").find()
            if el_copy is not None:
                for unwanted in el_copy.select("a, button, nav"):
                    unwanted.decompose()
                text = ParserBase._element_text(el_copy)
                if text:
                    return text
            return ParserBase._element_text(title_el)
        return ""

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
    BASE_URL = 'https://ls1.odakyu-chukai.com'
    CB_SELECTOR = 'input[name="ids[]"]'

    def __init__(self, params=None):
        super().__init__(params)
        self.ModelClass = OdakyuInvestment

    def createEntity(self):
        return OdakyuInvestment()

    @staticmethod
    def _focus_id_from_url(url: str) -> str:
        if not url:
            return ""
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        vals = qs.get("focus") or []
        if not vals:
            return ""
        return (vals[0] or "").strip()

    def _estate_block_has_yield(self, block) -> bool:
        catch = block.select_one(".estate-info-catch")
        text = (catch.get_text(" ", strip=True) if catch else "") + " " + block.get_text(" ", strip=True)[:200]
        return any(k in text for k in ("利回", "オーナーチェンジ", "収益", "賃貸中"))

    async def parseRootPage(self, response: BeautifulSoup):
        """Yield detail property URLs from ls1.odakyu-chukai.com or odakyu-chukai.com."""
        detail_links = set()
        # 1. ls1.odakyu-chukai.com /properties/<id> pattern
        for a in response.find_all("a", href=re.compile(r"/properties/\d+")):
            href = a.get("href")
            if not href:
                continue
            if not href.startswith("http"):
                full_url = f"https://ls1.odakyu-chukai.com{href}"
            else:
                full_url = href
            # Strip query params or hash if any
            clean_url = full_url.split("?")[0].split("#")[0]
            if clean_url not in detail_links:
                detail_links.add(clean_url)
                yield clean_url

        # 2. Legacy fallback: odakyu-chukai.com invest list cards & typed links
        for url in self._iter_invest_list_focus_urls(response):
            if url not in detail_links:
                detail_links.add(url)
                yield url
        for url in self._iter_typed_detail_urls(response):
            if url not in detail_links:
                detail_links.add(url)
                yield url

    def _iter_invest_list_focus_urls(self, response: BeautifulSoup):
        for block in response.select(".estate-block"):
            cb = block.select_one(self.CB_SELECTOR)
            if cb is None:
                continue
            vid = (cb.get("value") or "").strip()
            if not vid or not self._estate_block_has_yield(block):
                continue
            yield f"https://www.odakyu-chukai.com/invest/list/?focus={urllib.parse.quote(vid)}"

    def _iter_typed_detail_urls(self, response: BeautifulSoup):
        # Fallback: typed detail links (often residential mixed into invest list).
        pattern = re.compile(
            r"/(?:mansion|house|kodate|land|tochi|invest)/detail/[A-Za-z0-9\-]+"
        )
        for a in response.find_all("a", href=pattern):
            href = a.get("href")
            if not href:
                continue
            normalized = self._normalize_detail_url(href)
            if normalized:
                yield normalized

    def _parse_invest_list_card(self, item, block, focus_id: str = ""):
        self._fill_invest_card_identity(item, block, focus_id)
        self._fill_invest_card_specs(item, block)
        catch_text = self._fill_invest_card_yield_rent(item, block)
        item.propertyType = PropertyTypeDetector.detect_investment_type(
            (item.propertyName or "") + " " + catch_text
        )
        if not item.grossYield or not getattr(item, "annualRent", None):
            raise IncompatiblePropertyTypeException(
                f"Odakyu invest list card missing yield/rent: {item.propertyName[:60]}"
            )
        return item

    def _fill_invest_card_identity(self, item, block, focus_id: str = "") -> None:
        name_el = block.select_one(".estate-block-name a, .estate-block-name")
        item.propertyName = name_el.get_text(" ", strip=True) if name_el else ""
        price_el = block.select_one(".estate-price-item")
        price_str = price_el.get_text(" ", strip=True) if price_el else ""
        item.priceStr = price_str
        item.price = converter.parse_price(price_str) or 0
        item.address = self._invest_card_address(block)
        if item.address:
            item.address1, item.address2, item.address3 = self._split_address(item.address)
        traffic_str = self._invest_card_traffic(block)
        if traffic_str:
            self._apply_invest_card_traffic(item, traffic_str)
        if not focus_id:
            cb = block.select_one(self.CB_SELECTOR)
            if cb:
                focus_id = (cb.get("value") or "").strip()
        if focus_id:
            item.pageUrl = f"{self.BASE_URL}/invest/list/?focus={urllib.parse.quote(focus_id)}"

    def _apply_invest_card_traffic(self, item, traffic_text: str) -> None:
        item.traffic = traffic_text
        lines = self._split_odakyu_traffic_text(traffic_text) or [traffic_text]
        self._populateTraffic(item, lines)
        self._apply_odakyu_access_routes(item, lines)

    def _fill_invest_card_specs(self, item, block) -> None:
        for dl in block.select(".estate-info-list dl"):
            dts = [dt.get_text(strip=True) for dt in dl.find_all("dt")]
            dds = [dd.get_text(" ", strip=True) for dd in dl.find_all("dd")]
            for dt_text, dd_text in zip(dts, dds):
                self._apply_invest_card_field(item, dt_text, dd_text)

    def _apply_invest_card_field(self, item, dt_text: str, dd_text: str) -> None:
        if not dt_text or not dd_text:
            return
        if self._apply_invest_card_area_field(item, dt_text, dd_text):
            return
        self._apply_invest_card_meta_field(item, dt_text, dd_text)

    @staticmethod
    def _apply_invest_card_area_field(item, dt_text: str, dd_text: str) -> bool:
        if "専有面積" in dt_text or "建物面積" in dt_text:
            if not getattr(item, "tatemonoMenseki", None):
                item.tatemonoMensekiStr = dd_text
                item.tatemonoMenseki = converter.parse_menseki(dd_text)
            return True
        if "土地面積" in dt_text:
            if not getattr(item, "tochiMenseki", None):
                item.tochiMensekiStr = dd_text
                item.tochiMenseki = converter.parse_menseki(dd_text)
            return True
        return False

    def _apply_invest_card_meta_field(self, item, dt_text: str, dd_text: str) -> None:
        if "交通" in dt_text and not getattr(item, "traffic", None):
            self._apply_invest_card_traffic(item, dd_text)
        elif "間取り" in dt_text and not getattr(item, "madori", None):
            item.madori = dd_text
        elif "階数" in dt_text and not getattr(item, "kaisuStr", None):
            item.kaisuStr = dd_text
        elif "築年月" in dt_text and not getattr(item, "chikunengetsuStr", None):
            item.chikunengetsuStr = dd_text
            item.chikunengetsu = converter.parse_chikunengetsu(dd_text)

    @staticmethod
    def _invest_card_address(block) -> str:
        for dl in block.select(".estate-info-list dl.address, .estate-info-list dl"):
            dt = dl.find("dt")
            if dt and "所在地" in dt.get_text():
                addr_dd = dl.find("dd")
                return addr_dd.get_text(" ", strip=True) if addr_dd else ""
        return ""

    @staticmethod
    def _invest_card_traffic(block) -> str:
        for dl in block.select(".estate-info-list dl.address, .estate-info-list dl"):
            dt = dl.find("dt")
            if dt and "交通" in dt.get_text():
                traf_dd = dl.find("dd")
                return traf_dd.get_text(" ", strip=True) if traf_dd else ""
        return ""

    def _fill_invest_card_yield_rent(self, item, block) -> str:
        catch = block.select_one(".estate-info-catch")
        catch_text = catch.get_text(" ", strip=True) if catch else ""
        gy_m = re.search(r"(\d{1,5}(?:\.\d{1,3})?)\s*％", catch_text)
        if not gy_m:
            gy_m = re.search(r"利回り[：:\s]*(?:約\s*)?(\d{1,5}(?:\.\d{1,3})?)", catch_text)
        if gy_m:
            item.grossYield = converter.parse_ratio(gy_m.group(1) + "%")
        self._derive_annual_rent_from_yield(item)
        return catch_text


    @staticmethod
    def _derive_annual_rent_from_yield(item) -> None:
        # Derive annual rent when listing publishes yield but not rent.
        if not item.grossYield or not item.price or getattr(item, "annualRent", None):
            return
        try:
            gy = float(item.grossYield)
            if gy <= 0:
                return
            rent_val = int(float(item.price) * gy / 100.0)
            if rent_val > 0:
                item.annualRent = rent_val
                item.monthlyRent = rent_val // 12
        except (TypeError, ValueError):
            pass

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        focus = self._focus_id_from_url(getattr(item, "pageUrl", "") or getattr(self, "_last_url", ""))
        card_item = self._try_parse_invest_list_blocks(item, response, focus)
        if card_item is not None:
            return card_item

        item = super()._parsePropertyDetailPage(item, response)
        specs = self._get_specs(response)
        self._apply_invest_yield_rent_from_specs(item, specs)
        self._apply_invest_building_specs(item, response, specs)
        item.propertyType = PropertyTypeDetector.detect_investment_type(item.propertyName or "")

        if not item.grossYield or not getattr(item, "annualRent", None):
            raise IncompatiblePropertyTypeException(
                f"Odakyu investment listing missing yield/rent: {(item.propertyName or '')[:60]}",
                permanent=True,
            )
        return item

    def _try_parse_invest_list_blocks(self, item, response: BeautifulSoup, focus: str):
        blocks = response.select(".estate-block")
        if not blocks:
            return None
        target = self._resolve_invest_list_block(blocks, focus)
        if target is None:
            return None
        return self._parse_invest_list_card(item, target, focus_id=focus)

    def _resolve_invest_list_block(self, blocks, focus: str):
        if focus:
            for block in blocks:
                cb = block.select_one(self.CB_SELECTOR)
                if cb and (cb.get("value") or "").strip() == focus:
                    return block
            raise ListingEndedException(
                f"Odakyu invest focus id not found on list page: {focus}"
            )
        for block in blocks:
            if self._estate_block_has_yield(block):
                return block
        return None

    def _apply_invest_yield_rent_from_specs(self, item, specs: dict) -> None:
        gross_yield_str = specs.get("想定利回り", "") or specs.get("利回り", "") or specs.get("表面利回り", "")
        if gross_yield_str:
            item.grossYield = converter.parse_ratio(gross_yield_str)
        annual_rent_str = specs.get("想定年間収入", "") or specs.get("年間想定収入", "")
        if annual_rent_str:
            rent_val = converter.parse_price(annual_rent_str)
            if rent_val:
                item.annualRent = rent_val
                item.monthlyRent = rent_val // 12
        self._derive_annual_rent_from_yield(item)

    def _apply_invest_building_specs(self, item, response, specs: dict) -> None:
        item.genkyo = self._parseCurrentStatus(response, specs)
        item.currentStatus = item.genkyo
        item.kouzou = (
            self._parseKouzou(response, specs)
            or specs.get("建物構造", "")
            or specs.get("構造", "")
        )
        item.chikunengetsuStr = specs.get("築年月", "")
        if item.chikunengetsuStr:
            item.chikunengetsu = converter.parse_chikunengetsu(item.chikunengetsuStr)
        item.soukosuStr = specs.get("総戸数", "")
        if item.soukosuStr:
            item.soukosu = converter.parse_numeric(item.soukosuStr)
        item.kaisuStr = specs.get("階数", "") or specs.get("建物階数", "")
        self._apply_invest_area_and_ratio_specs(item, specs)
        item.setsudou = self._parseSetsudou(response, specs)
        apply_road_details_to_item(item, item.setsudou)
        item.chimoku = self._parseChimoku(response, specs)
        item.youtoChiiki = self._parseYoutoChiiki(response, specs)

    @staticmethod
    def _apply_invest_area_and_ratio_specs(item, specs: dict) -> None:
        item.tochiMensekiStr = specs.get("土地面積", "")
        if item.tochiMensekiStr:
            item.tochiMenseki = converter.parse_menseki(item.tochiMensekiStr)
        item.tatemonoMensekiStr = (
            specs.get("建物(専有)面積", "")
            or specs.get("建物面積", "")
            or specs.get("専有面積", "")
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