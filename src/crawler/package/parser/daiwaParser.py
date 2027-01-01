from package.utils.road_parser import apply_road_details_to_item
from decimal import Decimal
# -*- coding: utf-8 -*-
from bs4 import BeautifulSoup
from package.parser.baseParser import KodateParserBase, MansionParserBase, ParserBase, TochiParserBase
from package.models.daiwa import DaiwaMansion, DaiwaKodate, DaiwaTochi
from package.utils.selector_loader import SelectorLoader
from package.utils import converter
import re
import urllib.parse

LABEL_KOZO_KAIKEN = "構造/階建"

class DaiwaParser(ParserBase):

    def _parseCurrentStatus(self, response, specs=None):
        specs = specs or self._get_specs(response)
        return specs.get("現況", "") or specs.get("現況状況", "")

    def _parseRights(self, response, specs=None):
        specs = specs or self._get_specs(response)
        return specs.get("権利", "") or specs.get("土地権利", "")

    def _parseTransport1(self, response, specs=None):
        return super()._parseTransport1(response, specs)

    BASE_URL = 'https://www.dh-realestate.co.jp'
    property_type = ''

    def __init__(self, params=None):
        super().__init__()
        self.selectors = SelectorLoader.load('daiwa', self.property_type or 'mansion')

    def getCharset(self):
        return "utf-8"

    def getRootDestUrl(self, link_url):
        if link_url.startswith('http'):
            return link_url
        if link_url.startswith('/'):
            return self.BASE_URL + link_url
        return self.BASE_URL + '/' + link_url

    def _find_conventional_next_page(self, response: BeautifulSoup) -> str:
        for a in response.select(".pagination a, .pager a, .paging a"):
            text = a.get_text()
            if "次" in text or "next" in text.lower() or ">" in text:
                href = a.get("href")
                if href:
                    return self.getRootDestUrl(href)
        return ""

    def _extract_page_links(self, response: BeautifulSoup) -> list:
        page_links = []
        for a in response.find_all("a", href=re.compile(r'[?&]page=\d+')):
            href = a.get("href")
            if not href:
                continue
            m = re.search(r'[?&]page=(\d+)', href)
            if m:
                page_links.append((int(m.group(1)), href, a))
        return page_links

    def _find_current_page(self, response: BeautifulSoup) -> int | None:
        curr_el = response.find(attrs={"aria-current": ["page", "true"]})
        if curr_el:
            m_curr = re.search(r'\d+', curr_el.get_text())
            if m_curr:
                return int(m_curr.group(0))

        for el in response.select(".pagination .active, .pagination .current, .pager .active, [class*='active'], [class*='current']"):
            m_curr = re.search(r'^\s*(\d+)\s*$', el.get_text())
            if m_curr:
                return int(m_curr.group(1))
        return None

    def _find_next_by_page_number(self, page_links, response: BeautifulSoup) -> str:
        current_page = self._find_current_page(response)
        if current_page is None:
            page_nums = [p for p, _, _ in page_links if p is not None]
            if page_nums and min(page_nums) == 2:
                current_page = 1

        if current_page is not None:
            for p_num, href, _ in page_links:
                if p_num == current_page + 1:
                    return self.getRootDestUrl(href)
        return ""

    def _find_next_by_link_tags(self, page_links) -> str:
        for _, href, a_tag in page_links:
            text = a_tag.get_text().strip()
            aria_label = a_tag.get("aria-label", "")
            classes = " ".join(a_tag.get("class", [])) if isinstance(a_tag.get("class"), list) else (a_tag.get("class") or "")
            if any(k in text or k in aria_label or k in classes for k in ["前", "<", "«", "prev"]):
                continue
            if a_tag.find("svg") or any(k in text or k in aria_label or k in classes for k in ["次", ">", "»", "next"]):
                return self.getRootDestUrl(href)
        return ""

    async def parseNextPage(self, response: BeautifulSoup):
        conventional = self._find_conventional_next_page(response)
        if conventional:
            return conventional

        page_links = self._extract_page_links(response)
        if not page_links:
            return ""

        by_number = self._find_next_by_page_number(page_links, response)
        if by_number:
            return by_number

        return self._find_next_by_link_tags(page_links)

    def _extract_daiwa_item(self, a, detail_links: set):
        from package.api.differential import ListItem
        href = a.get("href")
        if not href:
            return None
        full_url = self.getRootDestUrl(href)
        parsed = urllib.parse.urlparse(full_url)
        normalized = f"{self.BASE_URL}{parsed.path}"
        if normalized in detail_links:
            return None
        detail_links.add(normalized)

        price_val = None
        card = a.find_parent(class_=re.compile(r'item|box|card|cassette', re.I)) or a.parent
        if card:
            p_elem = card.find(class_=re.compile(r'price', re.I)) or card.find(string=re.compile(r'[0-9,.]+\s*万円'))
            if p_elem:
                text = p_elem.get_text(strip=True) if hasattr(p_elem, "get_text") else str(p_elem).strip()
                price_val = converter.parse_price(text)
        return ListItem(url=normalized, price=price_val)

    async def parseRootPage(self, response: BeautifulSoup):
        detail_links = set()
        target_mapping = {"kodate": "house|kodate", "tochi": "land|tochi"}
        target_type = target_mapping.get(self.property_type, self.property_type or "mansion")
        pattern = re.compile(rf'/buy/(?:{target_type})/[\w\d-]+')
        for a in response.find_all("a", href=pattern):
            item = self._extract_daiwa_item(a, detail_links)
            if item:
                yield item

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        for btn in response.find_all(class_=re.compile(r'btn|button|map', re.I)):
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

        # 共通スペック
        specs = self._get_specs(response)
        item.biko = specs.get("備考", "") or specs.get("その他", "")
        item.genkyo = self._parseCurrentStatus(response, specs)
        item.hikiwatashi = specs.get("引渡時期", "") or specs.get("引渡", "") or specs.get("引渡時期（予定）", "")
        item.tochikenri = self._parseRights(response, specs)
        item.torihiki = specs.get("取引態様", "")

        return item

    def _parsePropertyName(self, response: BeautifulSoup, _specs=None):
        title_el = response.find("h1") or response.select_one(".boxtitle h2")
        if title_el:
            name = title_el.get_text(" ", strip=True)
            if name:
                return name
        # Land pages often render an empty <h1>; fall back to og/title/address.
        og = response.select_one("meta[property='og:title']")
        if og is None:
            og_content = None
        else:
            attrs = getattr(og, "attrs", None) or {}
            og_content = attrs.get("content")
        if og_content:
            raw = str(og_content).strip()
            # "東京都…｜土地購入｜Livness｜…" → keep address-like head.
            head = re.split(r"[｜|]", raw)[0].strip()
            if head:
                return head
        if response.title and response.title.string:
            head = re.split(r"[｜|]", response.title.string.strip())[0].strip()
            if head:
                return head
        specs = self._get_specs(response)
        addr = specs.get("所在地", "")
        if addr:
            return addr.strip()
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
            parts = [p.strip() for p in re.split(r'[、\s]+', access_str) if p.strip()]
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
        for img in response.select(".splide__list .splide__slide img, #property-overview img"):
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

class DaiwaMansionParser(DaiwaParser, MansionParserBase):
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
            specs.get("建物構造", "")
            or specs.get("構造", "")
            or specs.get("構造・工法", "")
            or specs.get(LABEL_KOZO_KAIKEN, "")
            or super()._parseKouzou(response, specs)
        )
        if raw and "/" in str(raw):
            # e.g. "木造 / 3階建"
            raw = str(raw).split("/", 1)[0].strip()
        return raw or ""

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
        self.ModelClass = DaiwaMansion

    def createEntity(self):
        return DaiwaMansion()

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        item = super()._parsePropertyDetailPage(item, response)
        specs = self._get_specs(response)

        item.madori = self._parseMadori(response, specs)
        item.senyuMensekiStr = specs.get("専有面積", "")
        if item.senyuMensekiStr:
            item.senyuMenseki = converter.parse_menseki(item.senyuMensekiStr)

        item.kaisuStr = specs.get("階数/階", "") or specs.get("所在階", "") or specs.get("階数", "")
        item.soukosuStr = specs.get("総戸数", "")
        if item.soukosuStr:
            item.soukosu = converter.parse_numeric(item.soukosuStr)

        item.chikunengetsuStr = specs.get("築年月／完成予定年月", "") or specs.get("築年月", "")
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

class DaiwaKodateParser(DaiwaParser, KodateParserBase):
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
            specs.get("建物構造", "")
            or specs.get("構造", "")
            or specs.get("構造・工法", "")
            or specs.get(LABEL_KOZO_KAIKEN, "")
            or super()._parseKouzou(response, specs)
        )
        if raw and "/" in str(raw):
            raw = str(raw).split("/", 1)[0].strip()
        return raw or ""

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
        self.ModelClass = DaiwaKodate

    def createEntity(self):
        return DaiwaKodate()

    def _split_combined_ratios(self, item, specs: dict) -> None:
        comb = specs.get("建ぺい率/容積率", "") or specs.get("建ぺい率／容積率", "")
        if not comb:
            return
        parts = re.split(r'[/／]', comb)
        if len(parts) >= 2:
            item.kenpeiStr = item.kenpeiStr or parts[0].strip()
            item.yousekiStr = item.yousekiStr or parts[1].strip()

    def _apply_ratios_and_roads(self, item, response: BeautifulSoup, specs: dict) -> None:
        item.kenpeiStr = specs.get("建ぺい率", "")
        item.yousekiStr = specs.get("容積率", "")
        if not item.kenpeiStr or not item.yousekiStr:
            self._split_combined_ratios(item, specs)

        if item.kenpeiStr:
            item.kenpei = converter.parse_ratio(item.kenpeiStr)
        if item.yousekiStr:
            item.youseki = converter.parse_ratio(item.yousekiStr)

        item.youtoChiiki = self._parseYoutoChiiki(response, specs)
        item.kuiki = specs.get("都市計画", "")
        item.setsudou = self._parseSetsudou(response, specs)
        apply_road_details_to_item(item, item.setsudou)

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
        item.kaisuStr = specs.get("階数", "") or specs.get("階建", "")
        if not item.kaisuStr:
            kozo_raw = specs.get(LABEL_KOZO_KAIKEN, "") or specs.get("建物構造", "") or specs.get("構造", "")
            km = re.search(r'([0-9０-９]{1,3})階建', kozo_raw)
            if km:
                item.kaisuStr = km.group(0)
        if item.kaisuStr:
            item.kaisu = converter.parse_numeric(item.kaisuStr)

        item.madori = self._parseMadori(response, specs)
        item.chikunengetsuStr = specs.get("築年月／完成予定年月", "") or specs.get("築年月", "")
        if item.chikunengetsuStr:
            item.chikunengetsu = converter.parse_chikunengetsu(item.chikunengetsuStr)

        self._apply_ratios_and_roads(item, response, specs)

        return item

class DaiwaTochiParser(DaiwaParser, TochiParserBase):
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
        self.ModelClass = DaiwaTochi

    def createEntity(self):
        return DaiwaTochi()

    def _apply_tochi_ratios(self, item, specs: dict) -> None:
        item.kenpeiStr = specs.get("建ぺい率", "")
        item.yousekiStr = specs.get("容積率", "")
        if not item.kenpeiStr or not item.yousekiStr:
            comb = specs.get("建ぺい率/容積率", "") or specs.get("建ぺい率／容積率", "")
            if comb and ("/" in comb or "／" in comb):
                parts = re.split(r'[/／]', comb)
                item.kenpeiStr = item.kenpeiStr or parts[0].strip()
                item.yousekiStr = item.yousekiStr or (parts[1].strip() if len(parts) > 1 else "")

        if item.kenpeiStr:
            item.kenpei = converter.parse_ratio(item.kenpeiStr)
        if item.yousekiStr:
            item.youseki = converter.parse_ratio(item.yousekiStr)

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        item = super()._parsePropertyDetailPage(item, response)
        specs = self._get_specs(response)

        item.tochiMensekiStr = specs.get("土地面積", "")
        if item.tochiMensekiStr:
            item.tochiMenseki = converter.parse_menseki(item.tochiMensekiStr)

        self._apply_tochi_ratios(item, specs)

        item.youtoChiiki = self._parseYoutoChiiki(response, specs)
        item.kuiki = specs.get("都市計画", "")
        item.setsudou = self._parseSetsudou(response, specs)
        apply_road_details_to_item(item, item.setsudou)
        item.chimoku = self._parseChimoku(response, specs)
        item.kenchikuJoken = specs.get("建築条件", "")

        return item