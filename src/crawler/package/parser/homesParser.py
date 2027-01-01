from decimal import Decimal, InvalidOperation
# -*- coding: utf-8 -*-
from bs4 import BeautifulSoup
from package.parser.baseParser import (
    InvestmentParserBase,
    KodateParserBase,
    ListingEndedException,
    MansionParserBase,
    ParserBase,
    SkipPropertyException,
    TochiParserBase,
)
from package.models.homes import HomesMansion, HomesKodate, HomesInvestmentApartment, HomesTochi
from package.utils.selector_loader import SelectorLoader
from package.utils import converter
from package.api.differential import ListItem
import logging
import re

logger = logging.getLogger(__name__)

CSS_HOUSE_AREA = "td.prg-houseAreaTableItem"
CSS_LAND_AREA = "td.prg-landAreaTableItem"
CSS_ROAD_TABLE = "td.prg-roadTableItem"
CSS_FLOOR_AREA_RATIO = "td.prg-floorAreaRatioTableItem"
CSS_BUILDING_COVERAGE = "td.prg-buildingCoverageTableItem"
CSS_LAND_CATEGORY = "td.prg-landCategoryTableItem"
CSS_RIGHT_TABLE = "td.prg-rightTableItem"
CSS_CHIMOKU_SELECTORS = ("td.prg-chimokuTableItem", CSS_LAND_CATEGORY)
CSS_RIGHT_SELECTORS = (CSS_RIGHT_TABLE,)
CSS_YOUTO_SELECTORS = ("td.prg-areaTableItem", "td.prg-useDistrictTableItem")
LABEL_KENPEI_YOUSEKI_FULL = "建ぺい率／容積率"
LABEL_KENPEI_YOUSEKI_HALF = "建ぺい率/容積率"
LABEL_KENPEI_KANJI_FULL = "建蔽率／容積率"
LABEL_KENPEI_KANJI_HALF = "建蔽率/容積率"

_HOMES_RATIO_SPLIT_RE = re.compile(r"[／/・]")
_HOMES_DIRECTION_RE = r'(北東|北西|南東|南西|[北南東西])'
_HOMES_MAGUCHI_RE = (
    r'(?:間口|接面|接す)[\s：:約]{0,8}(\d{1,5}(?:\.\d{1,3})?)\s{0,3}[mｍ米]?'
)
_HOMES_MAGUCHI_SUFFIX_RE = r'(\d{1,5}(?:\.\d{1,3})?)\s{0,3}[mｍ米]\s{0,3}接[す面]'
_HOMES_WIDTH_RE = r'(?:道路幅員|幅員|前面道路|前面|幅)[\s：:約]{0,8}(\d{1,4}(?:\.\d{1,3})?)\s{0,3}[mｍ米]?'
_HOMES_DIR_WIDTH_RE = (
    r'(?:北東|北西|南東|南西|[北南東西])側?[\s：:約公私道]{0,10}(\d{1,4}(?:\.\d{1,3})?)\s{0,3}[mｍ米]'
)
_HOMES_SETSUDOU_WIDTH_RE = r'接道[\s：:約]{0,8}(\d{1,4}(?:\.\d{1,3})?)\s{0,3}[mｍ米]'
_HOMES_ROAD_TYPE_RE = r'([公私]道)'
_HOMES_ROAD_STRUCT_RE = r'(角地|[二三四]方|敷延|袋小路|中間地|両面道路)'


class HomesParser(ParserBase):

    def _parseHikiwatashi(self, response, specs=None):
        specs = specs or self._get_specs(response)
        return specs.get("引渡", "") or specs.get("引渡時期", "") or specs.get("引き渡し", "")

    def _parseYoutoChiiki(self, response, specs=None):
        specs = specs or self._get_specs(response)
        return specs.get("用途地域", "")

    def _parseCurrentStatus(self, response, specs=None):
        specs = specs or self._get_specs(response)
        return specs.get("現況", "") or specs.get("現況状況", "")

    @staticmethod
    def _extract_line_station(line: str):
        if "/" in line:
            parts = line.split("/", 1)
            left = parts[0].strip()
            right = parts[1].strip()
            if "駅" in right:
                station_name = right.split("駅", 1)[0].split()[-1].strip()
                if left and station_name:
                    return left, station_name
        parts = line.split()
        if len(parts) >= 2 and "駅" in parts[1]:
            station_name = parts[1].split("駅", 1)[0].strip()
            if station_name:
                return parts[0].strip(), station_name
        return None, None

    @staticmethod
    def _extract_walk_minutes(text: str):
        m_m = re.search(r"徒歩\s*(\d{1,6})\s*[ｍm]", text)
        if m_m:
            return (int(m_m.group(1)) + 79) // 80
        m_w = re.search(r"徒歩\s*(\d{1,3})\s*分", text)
        return int(m_w.group(1)) if m_w else None

    @classmethod
    def _apply_walk_minutes_to_item(cls, item, line: str, idx: int) -> None:
        w_val = cls._extract_walk_minutes(line)
        if w_val is not None:
            if getattr(item, f"railwayWalkMinute{idx}", None) in (None, 0):
                setattr(item, f"railwayWalkMinute{idx}", w_val)
            if not getattr(item, f"railwayWalkMinute{idx}Str", None):
                setattr(item, f"railwayWalkMinute{idx}Str", f"{w_val}分")

    @classmethod
    def _apply_bus_minutes_to_item(cls, item, line: str, idx: int) -> None:
        m_bus = re.search(r"バス\s*(\d{1,3})\s*分", line)
        if m_bus:
            b_val = int(m_bus.group(1))
            if getattr(item, f"busWalkMinute{idx}", None) in (None, 0):
                setattr(item, f"busWalkMinute{idx}", b_val)
            if not getattr(item, f"busWalkMinute{idx}Str", None):
                setattr(item, f"busWalkMinute{idx}Str", f"{b_val}分")
            if hasattr(item, f"busUse{idx}"):
                setattr(item, f"busUse{idx}", 1)

    @classmethod
    def _apply_single_access_line(cls, item, line: str, idx: int) -> None:
        r_name, s_name = cls._extract_line_station(line)
        if r_name and not getattr(item, f"railway{idx}", None):
            setattr(item, f"railway{idx}", r_name)
        if s_name and not getattr(item, f"station{idx}", None):
            setattr(item, f"station{idx}", s_name)

        cls._apply_walk_minutes_to_item(item, line, idx)
        cls._apply_bus_minutes_to_item(item, line, idx)

    @classmethod
    def _apply_homes_access_minutes(cls, item, traffic_str: str) -> None:
        """LIFULL HOME'S の交通文字列から徒歩・バス分数を安全に個別補完"""
        if not traffic_str:
            return
        lines = [l.strip() for l in re.split(r"[\r\n]+|\s{2,}", traffic_str) if l.strip()]
        if not lines:
            lines = [traffic_str.strip()]

        for idx, line in enumerate(lines[:5], start=1):
            cls._apply_single_access_line(item, line, idx)

        # 第1路線フォールバック
        if hasattr(item, "railwayWalkMinute1") and getattr(item, "railwayWalkMinute1", None) in (None, 0):
            first_w = cls._extract_walk_minutes(traffic_str)
            if first_w is not None:
                item.railwayWalkMinute1 = first_w
                if hasattr(item, "railwayWalkMinute1Str") and not getattr(item, "railwayWalkMinute1Str", None):
                    item.railwayWalkMinute1Str = f"{first_w}分"

    def _parseRights(self, response, specs=None):
        specs = specs or self._get_specs(response)
        return specs.get("権利", "") or specs.get("土地権利", "")

    def _parsePropertyName(self, response, specs=None):
        return super()._parsePropertyName(response, specs)

    BASE_URL = 'https://toushi.homes.co.jp'
    property_type = ''  # Default for type checker

    def __init__(self, params=None):
        super().__init__()
        self.selectors = SelectorLoader.load('homes', self.property_type or 'mansion')

    def getCharset(self):
        return "utf-8"

    def _parsePriceStr(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        price_str = specs.get("価格", "") or specs.get("販売価格", "")
        if not price_str and response:
            el = response.select_one(".price, .mod-price, span.priceNum")
            if el:
                price_str = el.get_text(strip=True)
        return price_str

    def _parsePrice(self, response: BeautifulSoup, specs=None):
        price_str = self._parsePriceStr(response, specs)
        return converter.parse_price(price_str)

    def _parseAddress(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        addr = specs.get("所在地", "") or specs.get("住所", "")
        if not addr and response:
            el = response.select_one(".address, .mod-address")
            if el:
                addr = el.get_text(strip=True)
        return addr

    def _parseTransport1(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("交通", "") or specs.get("最寄り駅", "")



    def getRootDestUrl(self, link_url):
        if not link_url:
            return ""
        if link_url.startswith('http'):
            return link_url
        if not link_url.startswith('/'):
            link_url = '/' + link_url
        return self.BASE_URL + link_url


    async def parseNextPage(self, response: BeautifulSoup):
        """
        一覧ページから「次へ」のページリンクを抽出し、絶対URLとして返す
        """
        response = self._homes_ensure_soup(response)
        next_url = self._homes_find_next_anchor_url(response)
        if next_url:
            return next_url
        return self._homes_increment_canonical_page(response)

    @staticmethod
    def _homes_ensure_soup(response):
        if isinstance(response, BeautifulSoup):
            return response
        import lxml.etree
        html_str = lxml.etree.tostring(response, encoding='utf-8').decode('utf-8')
        return BeautifulSoup(html_str, "html.parser")

    @staticmethod
    def _is_valid_next_href(href: str) -> bool:
        h = (href or "").strip()
        if not h or h.startswith("javascript:") or h == "#":
            return False
        return "/bukkendetail/" not in h

    @classmethod
    def _is_next_page_anchor(cls, anchor) -> bool:
        href_cand = (anchor.get("href") or "").strip()
        if not cls._is_valid_next_href(href_cand):
            return False
        if "bukkensearch" not in href_cand and "page=" not in href_cand:
            return False
        text = anchor.get_text().strip()
        return text in ("次へ", "次のページ", "次ページ", ">", "»") or text.startswith("次へ")

    def _homes_find_next_anchor_url(self, response: BeautifulSoup) -> str:
        next_tag = (
            response.select_one("a.next")
            or response.select_one(".page-next a")
            or response.select_one("a[rel='next']")
        )
        if not next_tag:
            next_tag = next(
                (a for a in response.find_all("a", href=True) if self._is_next_page_anchor(a)),
                None,
            )
        if not next_tag:
            return ""
        href = (next_tag.get("href") or "").strip()
        return self.getRootDestUrl(href) if self._is_valid_next_href(href) else ""

    def _homes_increment_canonical_page(self, response: BeautifulSoup) -> str:
        # フォールバック: canonical URLをベースに page パラメータをインクリメント
        canonical = response.find("link", rel="canonical")
        if not canonical:
            return ""
        raw_url = canonical.get("href", "")
        current_url = raw_url[0] if isinstance(raw_url, list) else str(raw_url or "")
        if not current_url:
            return ""

        import urllib.parse
        parsed = urllib.parse.urlparse(current_url)
        query = urllib.parse.parse_qs(parsed.query)

        page_list = query.get("page", [])
        try:
            current_page = int(page_list[0]) if page_list else 1
        except ValueError:
            current_page = 1

        query["page"] = [str(current_page + 1)]
        new_query = urllib.parse.urlencode(query, doseq=True)
        return urllib.parse.urlunparse((
            parsed.scheme,
            parsed.netloc,
            parsed.path,
            parsed.params,
            new_query,
            parsed.fragment,
        ))


    @staticmethod
    def _is_yield_indicated(tag) -> bool:
        """Check if parent row/card text specifies yield percentage."""
        parent = (
            tag.find_parent("tr")
            or tag.find_parent("li")
            or tag.find_parent("div", class_="bukkenBlock")
        )
        txt = parent.get_text() if parent else ""
        return "%" in txt or "％" in txt

    async def parseRootPage(self, response):
        """
        検索結果一覧ページ（BeautifulSoup）から詳細物件ページのURLを抽出する
        投資物件などで利回り・想定年収が明記されている物件を優先的に処理する
        """
        import urllib.parse
        detail_links = set()
        yield_links = []
        other_links = []
        detail_selectors = (
            "a[href*='/bukkendetail/'], "
            "a[href*='/mansion/b-'], "
            "a[href*='/kodate/b-'], "
            "a[href*='/tochi/b-'], "
            "a[href*='/bldg/b-']"
        )
        for a in response.select(detail_selectors):
            href = a.get("href")
            if not href:
                continue
            full_url = self.getRootDestUrl(href)
            parsed = urllib.parse.urlparse(full_url)
            normalized = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
            if normalized in detail_links:
                continue
            detail_links.add(normalized)
            price = self._extract_card_price(a)
            item = ListItem(url=normalized, price=price)
            if self._is_yield_indicated(a):
                yield_links.append(item)
            else:
                other_links.append(item)

        for item in yield_links + other_links:
            yield item

    def _find_by_table_header(self, response: BeautifulSoup, headers):
        """thタグのテキストに含まれるキーワードから、対応するtdタグのテキストを抽出する。
        headers: 探索するキーワードのリスト
        """
        if isinstance(headers, str):
            headers = [headers]
        for tr in response.select("table tr"):
            th = tr.find("th")
            td = tr.find("td")
            if th and td:
                th_text = th.get_text(strip=True)
                if any(h in th_text for h in headers):
                    return td
        return None

    @staticmethod
    def _clean_text(tag, first_line_only=False):
        """タグからテキストを取得し、改行・余分な空白を正規化する。
        first_line_only=True の場合、最初の有効な行のみ返す。
        """
        if not tag:
            return ""
        import re
        text = tag.get_text(separator="\n").strip()
        # 「地図を見る」「積算価格を試算する」等のリンクテキストを除去
        text = re.sub(r'地図を見る.*$', '', text, flags=re.MULTILINE).strip()
        text = re.sub(r'積算価格を試算する.*$', '', text, flags=re.MULTILINE).strip()
        if first_line_only:
            # 最初の空でない行を返す
            for line in text.split('\n'):
                line = line.strip()
                if line:
                    return line
            return ""
        # 複数行を半角スペースで連結して返す
        return re.sub(r'\s+', ' ', text).strip()

    def _homes_apply_setsudou_details(self, item, setsudou_info: str) -> None:
        """接道状況テキストから間口・道路幅・方位等を抽出する。"""
        if not setsudou_info:
            item.roadStructure = getattr(item, "roadStructure", None) or "中間地"
            return

        mag_match = re.search(_HOMES_MAGUCHI_RE, setsudou_info) or re.search(
            _HOMES_MAGUCHI_SUFFIX_RE, setsudou_info
        )
        if mag_match:
            item.maguchiStr = mag_match.group(0)
            item.maguchi = Decimal(mag_match.group(1))

        width_match = (
            re.search(_HOMES_WIDTH_RE, setsudou_info)
            or re.search(_HOMES_DIR_WIDTH_RE, setsudou_info)
            or re.search(_HOMES_SETSUDOU_WIDTH_RE, setsudou_info)
        )
        if width_match:
            item.roadWidthStr = width_match.group(0)
            item.roadWidth = Decimal(width_match.group(1))

        direction_match = re.search(_HOMES_DIRECTION_RE, setsudou_info)
        item.roadDirection = direction_match.group(1) if direction_match else ""

        type_match = re.search(_HOMES_ROAD_TYPE_RE, setsudou_info)
        item.roadType = type_match.group(1) if type_match else ""

        struct_match = re.search(_HOMES_ROAD_STRUCT_RE, setsudou_info)
        item.roadStructure = struct_match.group(1) if struct_match else "中間地"

    @staticmethod
    def _split_combined_kenpei_youseki(kenpei_text: str, youseki_text: str) -> tuple[str, str]:
        if youseki_text and _HOMES_RATIO_SPLIT_RE.search(youseki_text):
            parts = _HOMES_RATIO_SPLIT_RE.split(youseki_text)
            if len(parts) >= 2:
                if not kenpei_text or kenpei_text == youseki_text or _HOMES_RATIO_SPLIT_RE.search(kenpei_text):
                    kenpei_text = parts[0].strip()
                youseki_text = parts[1].strip()
        elif kenpei_text and _HOMES_RATIO_SPLIT_RE.search(kenpei_text):
            parts = _HOMES_RATIO_SPLIT_RE.split(kenpei_text)
            kenpei_text = parts[0].strip()
            if not youseki_text and len(parts) >= 2:
                youseki_text = parts[1].strip()
        return kenpei_text, youseki_text

    def _homes_apply_kenpei_youseki(
        self, item, kenpei_text: str, youseki_text: str
    ) -> None:
        kenpei_text, youseki_text = self._split_combined_kenpei_youseki(kenpei_text, youseki_text)
        item.kenpeiStr = kenpei_text
        item.kenpei = converter.parse_ratio(kenpei_text)
        item.yousekiStr = youseki_text
        item.youseki = converter.parse_ratio(youseki_text)

    def _homes_apply_okuyuki(self, item) -> None:
        if item.tochiMenseki and getattr(item, 'maguchi', None) and item.maguchi > 0:
            item.okuyuki = round(item.tochiMenseki / item.maguchi, 2)
            item.okuyukiStr = f"{item.okuyuki}m"

    def _homes_text_from_selectors(self, response, css_selectors, headers) -> str:
        tag = None
        for sel in css_selectors:
            tag = response.select_one(sel)
            if tag:
                break
        if not tag:
            tag = self._find_by_table_header(response, headers)
        return tag.get_text().strip() if tag else ""

    def _apply_homes_unit_mansion_override(self, item, response: BeautifulSoup) -> None:
        senyu_tag = self._find_by_table_header(response, ["専有面積", "壁芯面積"])
        senyu_text = senyu_tag.get_text().strip() if senyu_tag else ""
        is_range_senyu = bool(senyu_text and ("～" in senyu_text or "〜" in senyu_text))
        parsed_senyu = converter.parse_menseki(senyu_text) if (senyu_text and not is_range_senyu) else None

        kaisu_tag = self._find_by_table_header(response, ["所在階"])
        kaisu_text = kaisu_tag.get_text() if kaisu_tag else ""
        has_kaisu = bool(kaisu_text and "階" in kaisu_text and "階建" not in kaisu_text)
        if (senyu_tag and parsed_senyu is not None) or has_kaisu or "区分" in str(getattr(item, "propertyName", "")):
            item.propertyType = "Mansion"
            final_senyu_text = senyu_text if parsed_senyu is not None else item.tatemonoMensekiStr
            setattr(item, "senyuMensekiStr", final_senyu_text)
            setattr(item, "senyuMenseki", parsed_senyu if parsed_senyu is not None else item.tatemonoMenseki)
            item.tochiMenseki = None
            item.tochiMensekiStr = ""

    @staticmethod
    def _ensure_homes_invest_area(item) -> None:
        for attr in ("tochiMenseki", "tatemonoMenseki", "senyuMenseki"):
            val = getattr(item, attr, None)
            if val and float(val) > 5.0:
                return
        raise SkipPropertyException(f"Homes investment listing missing valid area: {getattr(item, 'pageUrl', '')}")

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        title_str = response.title.get_text(strip=True) if response.title else ""
        if "マイページログイン" in title_str:
            raise ListingEndedException(
                f"Homes listing requires member login (delisted from public): {getattr(item, 'pageUrl', '')}"
            )
        item = super()._parsePropertyDetailPage(item, response)
        
        # タイトル・物件名
        title_tag = response.select_one("td.prg-nameTableItem") or self._find_by_table_header(response, ["物件名", "名称", "建物名"])
        item.propertyName = self._clean_text(title_tag, first_line_only=True)
        
        # 1. 住所（「地図を見る」等を除去し、最初の行のみ取得）
        addr_tag = response.select_one("td.prg-addressTableItem") or self._find_by_table_header(response, ["住所", "所在地"])
        item.address = self._clean_text(addr_tag, first_line_only=True)
        if item.address:
            item.address1, item.address2, item.address3 = self._split_address(item.address)

        
        # 2. 価格（「積算価格を試算する」等を除去）
        price_tag = response.select_one("td.prg-priceTableItem") or self._find_by_table_header(response, ["価格", "販売価格"])
        item.priceStr = self._clean_text(price_tag, first_line_only=False)
        item.price = converter.parse_price(item.priceStr)
        self._validate_homes_price_sanity(item)
        
        # 3. 交通
        traffic_tag = response.select_one("td.prg-accessTableItem") or self._find_by_table_header(response, ["交通", "アクセス"])
        item.traffic = self._clean_text(traffic_tag, first_line_only=False)
        self._populateTraffic(item, item.traffic)
        self._apply_homes_access_minutes(item, item.traffic)
        
        # 4. 構造（「（軽量鉄骨造）」等の括弧補足を含めて1行にまとめる）
        struct_tag = response.select_one("td.prg-structureTableItem")
        item.kouzou = self._clean_text(struct_tag)
        
        # 5. 築年月（「(築42年)」等の括弧補足を除去し、年月部分のみ取得）
        period_tag = response.select_one("td.prg-periodTableItem")
        item.chikunengetsuStr = self._clean_text(period_tag, first_line_only=True)
        if item.chikunengetsuStr:
            item.chikunengetsu = converter.parse_chikunengetsu(item.chikunengetsuStr)

        # 6. 共通スペック（権利、引渡、現況、用途地域）
        specs = self._get_specs(response)
        item.tochikenri = self._parseRights(response, specs)
        item.hikiwatashi = self._parseHikiwatashi(response, specs)
        item.genkyo = self._parseCurrentStatus(response, specs)
        item.youtoChiiki = self._parseYoutoChiiki(response, specs)
            
        return item

    @staticmethod
    def _validate_homes_price_sanity(item, area_m2=None) -> None:
        price = getattr(item, "price", None)
        if price is None:
            return
        try:
            price_val = float(price)
        except (TypeError, ValueError):
            return
        if 0 <= price_val < 10_000:
            raise SkipPropertyException(
                f"Homes: Placeholder/invalid price listing (price < 10,000 JPY): {getattr(item, 'pageUrl', '')}"
            )
        if area_m2 is not None:
            try:
                area_val = float(area_m2)
            except (TypeError, ValueError):
                return
            if area_val > 0 and (price_val / area_val) < 10.0:
                raise SkipPropertyException(
                    f"Homes: Ultra-low unit price listing ({price_val / area_val:.2f} JPY/m2 < 10): {getattr(item, 'pageUrl', '')}"
                )

    def _parseImageUrls(self, response: BeautifulSoup, page_url: str = "") -> list[dict[str, str]]:
        """物件詳細 HTML から画像 URL 候補配列を抽出する。"""
        return self._extract_default_image_urls(response, page_url)


class HomesMansionParser(HomesParser, MansionParserBase):
    def _parseRights(self, response, specs=None):
        return super()._parseRights(response, specs)

    def _parseHikiwatashi(self, response, specs=None):
        return super()._parseHikiwatashi(response, specs)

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
        return HomesMansion()

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        item = super()._parsePropertyDetailPage(item, response)
        
        madori_tag = response.select_one("td.prg-madoriTableItem") or self._find_by_table_header(response, ["間取り"])
        item.madori = madori_tag.get_text().strip() if madori_tag else ""
        
        area_tag = response.select_one("td.prg-senyuAreaTableItem") or response.select_one(CSS_HOUSE_AREA) or self._find_by_table_header(response, ["専有面積", "建物面積", "延床面積"])
        item.senyuMensekiStr = area_tag.get_text().strip() if area_tag else ""
        if item.senyuMensekiStr:
            item.senyuMenseki = converter.parse_menseki(item.senyuMensekiStr)
            
        kaisu_tag = response.select_one("td.prg-floorTableItem") or self._find_by_table_header(response, ["所在階", "階数", "階建"])
        item.kaisuStr = kaisu_tag.get_text().strip() if kaisu_tag else ""
        
        kosu_tag = response.select_one("td.prg-allNumberTableItem") or self._find_by_table_header(response, ["総戸数", "戸数", "総区画"])
        item.soukosuStr = kosu_tag.get_text().strip() if kosu_tag else ""
        item.soukosu = converter.parse_number(item.soukosuStr)

        # 管理費・修繕積立金
        specs = self._get_specs(response)
        kanrihi_val = specs.get("管理費", "") or specs.get("管理費等", "")
        if kanrihi_val:
            item.kanrihiStr = kanrihi_val
            item.kanrihi = converter.parse_yen(kanrihi_val)
        syuzen_val = specs.get("修繕積立金", "") or specs.get("修繕積立金等", "")
        if syuzen_val:
            item.syuzenTsumitateStr = syuzen_val
            item.syuzenTsumitate = converter.parse_yen(syuzen_val)
        
        return item


class HomesKodateParser(HomesParser, KodateParserBase):
    def _parseHikiwatashi(self, response, specs=None):
        return super()._parseHikiwatashi(response, specs)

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
        return HomesKodate()

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        item = super()._parsePropertyDetailPage(item, response)

        land_tag = response.select_one(CSS_LAND_AREA) or self._find_by_table_header(response, ["土地面積", "敷地面積"])
        item.tochiMensekiStr = land_tag.get_text().strip() if land_tag else ""
        if item.tochiMensekiStr:
            item.tochiMenseki = converter.parse_menseki(item.tochiMensekiStr)

        house_tag = response.select_one(CSS_HOUSE_AREA) or self._find_by_table_header(response, ["建物面積", "延床面積"])
        item.tatemonoMensekiStr = house_tag.get_text().strip() if house_tag else ""
        if item.tatemonoMensekiStr:
            item.tatemonoMenseki = converter.parse_menseki(item.tatemonoMensekiStr)
        self._validate_homes_price_sanity(item, area_m2=item.tochiMenseki or item.tatemonoMenseki)

        setsudou_info = self._homes_text_from_selectors(
            response,
            ("td.prg-setsudouTableItem", CSS_ROAD_TABLE),
            ["接道状況", "接道"],
        )
        item.setsudou = setsudou_info
        self._homes_apply_setsudou_details(item, setsudou_info)

        ratio_tag = response.select_one(CSS_FLOOR_AREA_RATIO) or self._find_by_table_header(
            response,
            [LABEL_KENPEI_YOUSEKI_FULL, LABEL_KENPEI_YOUSEKI_HALF, LABEL_KENPEI_KANJI_FULL, LABEL_KENPEI_KANJI_HALF, "容積率"],
        )
        kenpei_tag = response.select_one(CSS_BUILDING_COVERAGE) or self._find_by_table_header(response, ["建ぺい率", "建蔽率"])
        kenpei_text = kenpei_tag.get_text().strip() if kenpei_tag else ""
        youseki_text = ratio_tag.get_text().strip() if ratio_tag else ""
        self._homes_apply_kenpei_youseki(item, kenpei_text, youseki_text)
        self._homes_apply_okuyuki(item)

        item.chimoku = getattr(item, "chimoku", "") or self._homes_text_from_selectors(
            response,
            CSS_CHIMOKU_SELECTORS,
            ["地目"],
        )
        item.tochikenri = getattr(item, "tochikenri", "") or self._homes_text_from_selectors(
            response,
            CSS_RIGHT_SELECTORS,
            ["土地権利", "敷地権利形態", "権利"],
        )
        item.youtoChiiki = getattr(item, "youtoChiiki", "") or self._homes_text_from_selectors(
            response,
            CSS_YOUTO_SELECTORS,
            ["用途地域"],
        )

        return item


class HomesInvestmentApartmentParser(HomesParser, InvestmentParserBase):
    def _parseRights(self, response, specs=None):
        return super()._parseRights(response, specs)

    def _parseMonthlyRent(self, response, specs=None):
        return super()._parseMonthlyRent(response, specs)

    def _parseHikiwatashi(self, response, specs=None):
        return super()._parseHikiwatashi(response, specs)

    def _parseGenkyo(self, response, specs=None):
        return super()._parseGenkyo(response, specs)

    def _parsePropertyName(self, response, specs=None):
        return super()._parsePropertyName(response, specs)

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

    property_type = 'apartment'

    def createEntity(self):
        return HomesInvestmentApartment()

    def _homes_parse_invest_rent(self, item, response: BeautifulSoup) -> None:
        income_tag = response.select_one("td.prg-annualIncomeTableItem") or self._find_by_table_header(response, ["満室想定年収", "想定年収", "想定賃料"])
        income_str = income_tag.get_text().strip() if income_tag else ""
        item.annualRent = converter.parse_price(income_str)
        item.monthlyRent = int(item.annualRent / 12) if item.annualRent else 0
        if not item.annualRent and item.grossYield and getattr(item, "price", None):
            try:
                price_dec = Decimal(str(item.price))
                gy_dec = Decimal(str(item.grossYield))
                if gy_dec > 0:
                    rent_val = int(price_dec * gy_dec / Decimal(100))
                    if rent_val > 0:
                        item.annualRent = rent_val
                        item.monthlyRent = rent_val // 12
            except (TypeError, ValueError, InvalidOperation):
                pass

    def _get_table_text(self, response: BeautifulSoup, selector: str, headers: list) -> str:
        tag = response.select_one(selector) or self._find_by_table_header(response, headers)
        return tag.get_text().strip() if tag else ""

    @staticmethod
    def _is_land_only_investment_listing(item, response: BeautifulSoup) -> bool:
        status_txt = str(getattr(item, "currentStatus", "") or getattr(item, "genkyo", "") or "").strip()
        if status_txt == "更地":
            return True
        tatemono = getattr(item, "tatemonoMenseki", None)
        tochi = getattr(item, "tochiMenseki", None)
        kouzou_txt = str(getattr(item, "kouzou", "") or "").strip()
        has_no_building = not tatemono or (tochi is not None and tatemono == tochi and kouzou_txt in ("", "-", "－"))
        if not has_no_building:
            return False
        title_txt = response.title.get_text(strip=True) if response and response.title else ""
        pname_txt = str(getattr(item, "propertyName", "") or "").strip()
        return pname_txt.endswith("土地") or any(kw in f"{title_txt} {pname_txt}" for kw in ("投資用土地", "事業用土地", "売地"))

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        item = super()._parsePropertyDetailPage(item, response)

        # 利回り
        yield_str = self._get_table_text(response, "span.prg-rimawariTableItem", ["利回り"])
        parsed_yield = converter.parse_ratio(yield_str)
        if parsed_yield is not None and (parsed_yield >= Decimal(1000) or parsed_yield < Decimal(0)):
            parsed_yield = None
        item.grossYield = parsed_yield
        self._homes_parse_invest_rent(item, response)

        item.currentStatus = self._get_table_text(response, "td.prg-statusTableItem", ["現況", "入居状況"])

        item.tochiMensekiStr = self._get_table_text(response, CSS_LAND_AREA, ["土地面積", "敷地面積"])
        if item.tochiMensekiStr:
            item.tochiMenseki = converter.parse_menseki(item.tochiMensekiStr)

        item.tatemonoMensekiStr = self._get_table_text(response, CSS_HOUSE_AREA, ["建物面積", "延床面積", "専有面積"])
        if item.tatemonoMensekiStr:
            item.tatemonoMenseki = converter.parse_menseki(item.tatemonoMensekiStr)

        kenpei_text = self._get_table_text(response, CSS_BUILDING_COVERAGE, ["建ぺい率"])
        youseki_text = self._get_table_text(response, CSS_FLOOR_AREA_RATIO, [LABEL_KENPEI_YOUSEKI_FULL, LABEL_KENPEI_YOUSEKI_HALF])
        self._homes_apply_kenpei_youseki(item, kenpei_text, youseki_text)

        item.setsudou = self._get_table_text(response, CSS_ROAD_TABLE, ["接道状況", "接道"])
        item.chimoku = self._get_table_text(response, CSS_LAND_CATEGORY, ["地目"])
        item.tochikenri = self._get_table_text(response, CSS_RIGHT_TABLE, ["土地権利", "権利"])
        item.hikiwatashi = self._get_table_text(response, "td.prg-deliveryTableItem", ["引渡", "引渡し", "引渡時期"])
        item.youtoChiiki = self._get_table_text(response, "td.prg-useAreaTableItem", ["用途地域"])
        item.soukosuStr = self._get_table_text(response, "td.prg-allNumberTableItem", ["総戸数", "戸数", "総区画"])
        if item.soukosuStr:
            item.soukosu = converter.parse_number(item.soukosuStr)

        self._apply_homes_unit_mansion_override(item, response)
        if self._is_land_only_investment_listing(item, response):
            raise SkipPropertyException(
                f"HomesInvestmentApartment: Land-only investment listing skipped: {getattr(item, 'pageUrl', '')}"
            )
        self._ensure_homes_invest_area(item)

        return item


class HomesTochiParser(HomesParser, TochiParserBase):
    def _parseHikiwatashi(self, response, specs=None):
        return super()._parseHikiwatashi(response, specs)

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
        return HomesTochi()

    def _homes_apply_tochi_kenpei_youseki(self, item, response: BeautifulSoup) -> None:
        ratio_tag = response.select_one(CSS_FLOOR_AREA_RATIO) or self._find_by_table_header(
            response,
            [LABEL_KENPEI_YOUSEKI_FULL, LABEL_KENPEI_YOUSEKI_HALF, LABEL_KENPEI_KANJI_FULL, LABEL_KENPEI_KANJI_HALF, "容積率"],
        )
        kenpei_tag = response.select_one(CSS_BUILDING_COVERAGE) or self._find_by_table_header(
            response, ["建ぺい率", "建蔽率"]
        )
        kenpei_text = kenpei_tag.get_text().strip() if kenpei_tag else ""
        youseki_text = ratio_tag.get_text().strip() if ratio_tag else ""
        self._homes_apply_kenpei_youseki(item, kenpei_text, youseki_text)

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        item = super()._parsePropertyDetailPage(item, response)

        land_tag = (
            response.select_one(CSS_LAND_AREA)
            or response.select_one(CSS_HOUSE_AREA)
            or self._find_by_table_header(response, ["土地面積", "敷地面積", "実測面積", "公簿面積"])
        )
        item.tochiMensekiStr = land_tag.get_text().strip() if land_tag else ""
        if item.tochiMensekiStr:
            item.tochiMenseki = converter.parse_menseki(item.tochiMensekiStr)
        if not item.tochiMenseki or float(item.tochiMenseki) <= 0:
            raise SkipPropertyException(f"HomesTochi missing land area skipped: {getattr(item, 'pageUrl', '')}")
        self._validate_homes_price_sanity(item, area_m2=item.tochiMenseki)

        self._homes_apply_tochi_kenpei_youseki(item, response)

        setsudou_info = self._homes_text_from_selectors(
            response,
            ("td.prg-setsudouTableItem", CSS_ROAD_TABLE),
            ["接道状況", "接道"],
        )
        item.setsudou = setsudou_info

        item.chimoku = self._homes_text_from_selectors(
            response,
            CSS_CHIMOKU_SELECTORS,
            ["地目"],
        )
        item.tochikenri = self._homes_text_from_selectors(
            response,
            CSS_RIGHT_SELECTORS,
            ["土地権利", "権利"],
        )
        item.youtoChiiki = self._homes_text_from_selectors(
            response,
            CSS_YOUTO_SELECTORS,
            ["用途地域"],
        )
        self._homes_apply_setsudou_details(item, setsudou_info)

        return item
