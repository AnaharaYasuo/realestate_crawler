from typing import Optional

from bs4 import BeautifulSoup
from package.models.misawa import MisawaMansion, MisawaKodate, MisawaTochi, MisawaInvestmentApartment, MisawaInvestmentKodate
from package.parser.baseParser import InvestmentParserBase, KodateParserBase, ListingEndedException, MansionParserBase, ParserBase, SkipPropertyException, TochiParserBase, ServerBusyException
import re
import datetime
import logging
from package.utils import converter
from package.utils.selector_loader import SelectorLoader
from package.api.differential import ListItem
from decimal import Decimal, ROUND_HALF_UP

logger = logging.getLogger(__name__)
_DETAIL_LINK_SELECTOR = 'a[href*="detail_"]'
_TOCHI_MENSEKI_SPEC_KEYS = (
    '土地面積',
    '敷地面積',
    '土地面積（公簿）',
    '土地面積(公簿)',
    '土地面積（実測）',
    '面積',
)

_MISAWA_MAGUCHI_RE = (
    r'(?:間口|接面|接す|接道)\s*[：:]?\s*(?:約\s*)?(\d{1,5}(?:\.\d{1,3})?)\s*[m米]?'
)
_MISAWA_MAGUCHI_ALT_RE = r'(\d{1,5}(?:\.\d{1,3})?)\s*[m米](?:接面|接す|間口|接道)'
_MISAWA_WIDTH_RE = r'(?:幅員|幅|道路|前面)\s*(?:約\s*)?(\d{1,5}(?:\.\d{1,3})?)\s*[m米]?'
_MISAWA_DIR_WIDTH_RE = (
    r'(?:北東|北西|南東|南西|北|南|東|西)\s*(?:約\s*)?(\d{1,5}(?:\.\d{1,3})?)\s*[m米]'
)
_MISAWA_DIRECTION_RE = r'(北東|北西|南東|南西|北|南|東|西)'
_MISAWA_ROAD_TYPE_RE = r'(公道|私道)'
_MISAWA_ROAD_STRUCT_RE = r'(角地|二方|三方|四方|敷延|袋小路|中間地|両面道路)'


class MisawaParser(ParserBase):
    """Misawa共通基底クラス"""
    BASE_URL = 'https://realestate.misawa.co.jp'
    property_type = None  # Subclasses must define

    def __init__(self, params=None):
        super().__init__()
        self._is_delegating = False
        if self.property_type:
            self.selectors = SelectorLoader.load('misawa', self.property_type)

    def getCharset(self):
        return None  # Auto-detect

    @staticmethod
    def _misawa_apply_setsudou_details(item) -> None:
        """統一土地評価フィールドのパース ＆ 代入 (setsudouテキストから切り出し)."""
        if not getattr(item, "setsudou", None):
            item.roadStructure = "中間地"
            return
        mag_match = re.search(_MISAWA_MAGUCHI_RE, item.setsudou)
        if mag_match:
            item.maguchiStr = mag_match.group(0)
            item.maguchi = Decimal(mag_match.group(1))
        else:
            m = re.search(_MISAWA_MAGUCHI_ALT_RE, item.setsudou)
            if m:
                item.maguchiStr = m.group(0)
                item.maguchi = Decimal(m.group(1))

        width_match = re.search(_MISAWA_WIDTH_RE, item.setsudou)
        if width_match:
            item.roadWidthStr = width_match.group(0)
            item.roadWidth = Decimal(width_match.group(1))
        else:
            dir_width_match = re.search(_MISAWA_DIR_WIDTH_RE, item.setsudou)
            if dir_width_match:
                item.roadWidthStr = dir_width_match.group(0)
                item.roadWidth = Decimal(dir_width_match.group(1))

        direction_match = re.search(_MISAWA_DIRECTION_RE, item.setsudou)
        item.roadDirection = direction_match.group(1) if direction_match else ""
        type_match = re.search(_MISAWA_ROAD_TYPE_RE, item.setsudou)
        item.roadType = type_match.group(1) if type_match else ""
        structure_match = re.search(_MISAWA_ROAD_STRUCT_RE, item.setsudou)
        item.roadStructure = (
            structure_match.group(1) if structure_match else "中間地"
        )

    def _parsePropertyName(self, response, specs=None):
        # Prefer configured title selector (h2.title); site-wide <h1> is branding only.
        if response and getattr(self, "selectors", None):
            for key in ("title", "title_fallback", "title_fallback_2"):
                sel = self.selectors.get(key)
                if not sel:
                    continue
                el = response.select_one(sel)
                if el:
                    text = el.get_text(strip=True)
                    if text and "不動産検索" not in text:
                        return text
        return super()._parsePropertyName(response, specs)

    def _parseTransport1(self, response: BeautifulSoup, specs=None) -> str:
        return super()._parseTransport1(response, specs)

    def _check_misawa_maintenance(self, response: BeautifulSoup):
        title_text = response.title.get_text().strip() if response.title else ""
        body_text = response.body.get_text() if response.body else ""
        all_text = f"{title_text} {body_text}"
        if any(msg in all_text for msg in ["システムメンテナンス中", "現在システムメンテナンスを実施しております", "ただいまメンテナンス中"]):
            raise ServerBusyException("Misawa system maintenance in progress")

    def _check_misawa_listing_ended(self, response: BeautifulSoup):
        body_text = response.body.get_text() if response.body else response.get_text()
        ended_markers = (
            "現在、こちらの物件は掲載を停止しております",
            "こちらの物件は掲載を終了",
            "掲載を終了しました",
            "掲載を終了いたしました",
            "お探しの物件は見つかりませんでした",
        )
        if any(msg in body_text for msg in ended_markers):
            raise ListingEndedException("Misawa listing ended")

    async def parsePropertyListPage(self, response: BeautifulSoup):
        self._check_misawa_maintenance(response)
        sections = response.select('div.searchList div.section')
        
        if not sections:
             links = response.select(_DETAIL_LINK_SELECTOR)
             for link in links:
                 p = self._extract_card_price(link)
                 yield ListItem(url=self.getRootDestUrl(link.get('href')), price=p)
             return

        for section in sections:
            a_tag = section.select_one('h3 a')
            if a_tag is None:
                continue
            href = a_tag.get('href')
            if not href:
                continue
            full_url = self.getRootDestUrl(href)
            price = self._extract_card_price(section)
            yield ListItem(url=full_url, price=price)

    @staticmethod
    def _find_next_page_href_by_text(response: BeautifulSoup) -> str:
        for a in response.select('.pager a, .pagination a, ul.paging a'):
            text = a.get_text().strip()
            if "次" in text or "next" in text.lower() or text in (">", "»", "＞"):
                href = a.get('href')
                if href:
                    return href
        return ""

    @staticmethod
    def _has_search_list_items(response: BeautifulSoup) -> bool:
        search_list = response.select_one('div.searchList')
        if search_list is None:
            return True
        return bool(search_list.select('div.section') or search_list.select(_DETAIL_LINK_SELECTOR))

    async def parseNextPage(self, response: BeautifulSoup):
        # 検索結果（物件一覧）が空の場合は次ページが存在しても探索を打ち切る (無限ループ防止 Issue #1092)
        if not self._has_search_list_items(response):
            return ""

        # 多重セレクターおよびテキスト・属性探索によるフォールバック
        for sel in ('li.next a', '.pager .next a', '.pagination .next a', 'a[rel="next"]', 'a.next'):
            next_tag = response.select_one(sel)
            if next_tag is not None:
                href = next_tag.get('href')
                if href:
                    return self.getRootDestUrl(href)

        fallback_href = self._find_next_page_href_by_text(response)
        return self.getRootDestUrl(fallback_href) if fallback_href else ""

    def getRootXpath(self):
        return self.selectors.get('root_xpath', "//ul[contains(@class, 'bukken-list')]/li/a/@href")

    def getRootDestUrl(self, link_url):
        if link_url.startswith("http"):
            return link_url
        return self.BASE_URL + link_url

    def _get_specs(self, response: BeautifulSoup):
        if not hasattr(self, '_specs_cache'):
             self._specs_cache = {}
        
        if getattr(self, '_last_response_id', None) != id(response):
             self._specs_cache = {}
             self._last_response_id = id(response)
             
        if not self._specs_cache:
             self._specs_cache = super()._get_specs(response)
             
        return self._specs_cache

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        self._check_misawa_maintenance(response)
        self._check_misawa_listing_ended(response)
        # Basic Info
        item.propertyName = self._parsePropertyName(response)
        item.priceStr = self._parsePriceStr(response)
        item.price = self._parsePrice(response)
        item.address = self._parseAddress(response)
        if item.address:
            item.address1, item.address2, item.address3 = self._split_address(item.address)

        # Traffic
        traffic_str = self._parseTrafficFull(response)
        if traffic_str:
            self._populateTraffic(item, traffic_str)
            self._apply_misawa_traffic_fields(item, response)

        # Common Fields
        item.tochikenri = self._parseTochikenri(response)
        item.kenpeiStr = self._parseKenpeiStr(response)
        item.kenpei = self._parseKenpei(response)
        item.yousekiStr = self._parseYousekiStr(response)
        item.youseki = self._parseYouseki(response)
        item.youtoChiiki = self._parseYoutoChiiki(response)
        item.deliveryDate = self._parseDeliveryDate(response)
        item.facilities = self._parseFacilities(response)
        item.neighborhood = self._parseNeighborhood(response)
        item.schoolDistrict = self._parseSchoolDistrict(response)
        item.transactionType = self._parseTransactionType(response)
        item.biko = self._parseBiko(response)
        item.kakuninBango = self._parseKakuninBango(response)
        item.setback = self._parseSetback(response)
        item.urbanPlanning = self._parseUrbanPlanning(response)
        item.privateRoadFee = self._parsePrivateRoadFee(response)
        item.infoUpdateDate = self._parseInfoUpdateDate(response)
        item.nextUpdateDate = self._parseNextUpdateDate(response)

        # Timestamps
        item.inputDate = datetime.date.today()
        item.inputDateTime = datetime.datetime.now()
        
        return item
    
    def _parsePriceStr(self, response, specs=None):
        target_specs = specs or self._get_specs(response)
        for key in ("価格", "販売価格", "物件価格"):
            spec_price = target_specs.get(key, "").strip()
            if spec_price and spec_price not in ("-", "－", "―", "—") and converter.parse_price(spec_price):
                return spec_price
        price_selector = self.selectors.get('price', '.detail-price .num')
        if price_selector:
            for price_tag in response.select(price_selector):
                if self._is_valid_selling_price_element(price_tag):
                    return price_tag.get_text(strip=True)
        return super()._parsePriceStr(response, target_specs)

    def _parsePrice(self, response, _specs=None):
        price_str = self._parsePriceStr(response)
        return converter.parse_price(price_str)

    def _parseAddress(self, response, specs=None):
        address_selector = self.selectors.get('address', '.detail-address')
        if address_selector:
            address_tag = response.select_one(address_selector)
            if address_tag:
                return address_tag.get_text(strip=True)
        target_specs = specs or self._get_specs(response)
        return target_specs.get("所在地", "") or target_specs.get("住所", "") or super()._parseAddress(response, target_specs)

    def _split_address(self, address):
        return super()._split_address(address)

    def _parseTrafficFull(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        traffic_key = self.selectors.get('traffic_key', '交通')
        traffic_fallback = self.selectors.get('traffic_fallback_key', '沿線・駅')
        return target_specs.get(traffic_key) or target_specs.get(traffic_fallback)

    def _parseTrafficMatches(self, response, _specs=None):
        traffic = self._parseTrafficFull(response)
        if not traffic: return []
        
        norm_traffic = traffic.replace("・", " ").replace("　", " ")
        # 沿線名、駅名、徒歩分数の直後にスペースがない場合、スペースを強制挿入して誤判定を防止
        norm_traffic = re.sub(r'([^\s線]{1,30}(?:線|ライン|ライナー|鉄道|地下鉄|JR|つくばエクスプレス|モノレール))\s*(?=\S)', r'\1 ', norm_traffic)
        norm_traffic = re.sub(r'([^駅\s]{1,30}駅)\s*(?=\S)', r'\1 ', norm_traffic)
        norm_traffic = re.sub(r'((?:徒歩|停歩|バス)\s*\d{1,4}\s*分)\s*(?=\S)', r'\1 ', norm_traffic)
        
        # Try various patterns (ReDoS-safe: no nested .*? / (a+)* forms)
        # 1. Standard pattern: 線駅 徒歩/バス分 (バス停下車徒歩分も含む)
        matches = re.findall(
            r"(\S+(?:線|ライン|ライナー|鉄道|地下鉄|JR|つくばエクスプレス|モノレール|電気鉄道|急行)?)\s+(\S+駅)\s*"
            r"((?:(?:徒歩|停歩|バス)\s*\d{1,4}\s*分\s*(?:[^\s]+(?:停|停留所|バス停)下車)?\s*)*(?:徒歩|停歩|バス)\s*\d{1,4}\s*分)",
            norm_traffic,
        )

        if not matches:
            # 2. Bracketed station name: 線 「駅」 徒歩/バス分
            matches = re.findall(
                r'([^「」\s]+(?:線|ライン|ライナー|鉄道)?)\s*「([^「」]+)」\s*'
                r'((?:徒歩|停歩|バス)\s*\d{1,4}\s*分(?:\s*停歩\s*\d{1,4}\s*分)?)',
                norm_traffic,
            )
        if not matches:
             # 3. Simple sequence: 沿線 駅 徒歩分
             matches = re.findall(r'(\S{1,30})\s+([^駅\s]{1,30}駅)\s*(?:徒歩|停歩|バス)\s*(\d{1,4})\s*分', norm_traffic)
             if matches:
                 # Standardize to (railway, station, access)
                 matches = [(m[0], m[1], f"{m[2]}{m[3]}分") for m in matches]

        return matches

    def _parseRailwayCount(self, response, _specs=None):
        return len(self._parseTrafficMatches(response))

    @staticmethod
    def _extract_bus_stop_name(walk_access: str, default: str) -> str:
        m_bracket = re.search(r'「([^」]+)」', walk_access)
        if m_bracket:
            return m_bracket.group(1).strip()
        parts = walk_access.split("下車", 1)[0].split()
        last_word = parts[-1] if parts else ""
        for suffix in ("停留所", "バス停", "停"):
            if last_word.endswith(suffix):
                return last_word[:-len(suffix)].strip()
        return default

    def _extract_bus_field(self, field_to_get: str, walk_access: str, default):
        if field_to_get in ('busWalkMinuteStr', 'busWalkMinute'):
            m_bus = re.search(r'バス\s*(\d+)\s*分', walk_access)
            if field_to_get == 'busWalkMinuteStr':
                return str(m_bus.group(1)) if m_bus else default
            return int(m_bus.group(1)) if m_bus else 0
        if field_to_get == 'busStation':
            return self._extract_bus_stop_name(walk_access, default)
        if field_to_get == 'busUse':
            return 1 if "バス" in walk_access else 0
        return default

    def _getTrafficField(self, response, index, field_to_get, default):
        matches = self._parseTrafficMatches(response)
        if index > len(matches):
            return default

        match = matches[index - 1]
        railway, station, walk_access = match[0].strip(), match[1].strip(), match[2].strip()

        if field_to_get == 'transfer':
            return f"{railway}「{station}」{walk_access}"
        if field_to_get == 'railway':
            return railway
        if field_to_get == 'station':
            return station
        if field_to_get == 'railwayWalkMinuteStr':
            m_walk = re.search(r'(?:徒歩|停歩)\s*(\d+)\s*分', walk_access)
            return str(m_walk.group(1)) if m_walk else default
        if field_to_get == 'railwayWalkMinute':
            m_walk = re.search(r'(?:徒歩|停歩)\s*(\d+)\s*分', walk_access)
            return int(m_walk.group(1)) if m_walk else 0

        return self._extract_bus_field(field_to_get, walk_access, default)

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

    def _apply_misawa_walk_fields(self, item, idx: int, w_val: int, ws_val: str, b_val: int) -> None:
        w_field = f"railwayWalkMinute{idx}"
        ws_field = f"railwayWalkMinute{idx}Str"
        if hasattr(item, w_field):
            if w_val:
                setattr(item, w_field, w_val)
            elif b_val and getattr(item, w_field, None) == b_val:
                setattr(item, w_field, None)
        if hasattr(item, ws_field):
            if ws_val:
                setattr(item, ws_field, ws_val)
            elif b_val and getattr(item, w_field, None) is None:
                setattr(item, ws_field, "")

    def _apply_misawa_bus_fields(self, item, idx: int, b_val: int, bs_val: str, bst_val: str, bu_val: int) -> None:
        if b_val and getattr(item, f"busWalkMinute{idx}", None) in (None, 0):
            setattr(item, f"busWalkMinute{idx}", b_val)
        if bs_val and not getattr(item, f"busWalkMinute{idx}Str", None):
            setattr(item, f"busWalkMinute{idx}Str", bs_val)
        if bst_val and not getattr(item, f"busStation{idx}", None):
            setattr(item, f"busStation{idx}", bst_val)
        if bu_val and not getattr(item, f"busUse{idx}", None):
            setattr(item, f"busUse{idx}", bu_val)

    def _apply_misawa_single_traffic(self, item, response, idx: int) -> None:
        r_val = getattr(self, f"_parseRailway{idx}", lambda r: "")(response)
        s_val = getattr(self, f"_parseStation{idx}", lambda r: "")(response)
        w_val = getattr(self, f"_parseRailwayWalkMinute{idx}", lambda r: 0)(response)
        ws_val = getattr(self, f"_parseRailwayWalkMinute{idx}Str", lambda r: "")(response)
        b_val = getattr(self, f"_parseBusWalkMinute{idx}", lambda r: 0)(response)
        bs_val = getattr(self, f"_parseBusWalkMinute{idx}Str", lambda r: "")(response)
        bst_val = getattr(self, f"_parseBusStation{idx}", lambda r: "")(response)
        bu_val = getattr(self, f"_parseBusUse{idx}", lambda r: 0)(response)

        if r_val and not getattr(item, f"railway{idx}", None):
            setattr(item, f"railway{idx}", r_val)
        if s_val and not getattr(item, f"station{idx}", None):
            setattr(item, f"station{idx}", s_val)

        self._apply_misawa_walk_fields(item, idx, w_val, ws_val, b_val)
        self._apply_misawa_bus_fields(item, idx, b_val, bs_val, bst_val, bu_val)

    def _apply_misawa_traffic_fields(self, item, response) -> None:
        """ミサワホーム詳細パース時の交通フィールド反映（個別メソッドから確実に取得）"""
        for idx in range(1, 6):
            self._apply_misawa_single_traffic(item, response, idx)

    def _parseTochikenri(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('kenri_key', '権利')) or target_specs.get(self.selectors.get('kenri_fallback_key', '土地権利'), '')

    def _parseKenpeiStr(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('kenpei_key', '建ぺい率/容積率'), '')

    def _parseKenpei(self, response, _specs=None):
        kenpei_str = self._parseKenpeiStr(response)
        if not kenpei_str:
            return None
        # Handle "60% / 150%" format
        parts = kenpei_str.split('/')
        if parts:
             val = parts[0].strip()
             try:
                 # Model expects Int, not Decimal
                 return int(Decimal(val.replace('%', '').strip()))
             except Exception:
                 return None
        return None

    def _parseYousekiStr(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('youseki_key', '建ぺい率/容積率'), '')

    def _parseYouseki(self, response, _specs=None):
        youseki_str = self._parseYousekiStr(response)
        if not youseki_str:
            return None
        # Handle "60% / 150%" format
        parts = youseki_str.split('/')
        if len(parts) > 1:
             val = parts[1].strip()
             try:
                 # Model expects Int, not Decimal
                 return int(Decimal(val.replace('%', '').strip()))
             except Exception:
                 return None
        return None

    def _parseYoutoChiiki(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('youto_chiiki_key', '用途地域'), '')

    def _parseDeliveryDate(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('hikiwatashi_key', '引渡'), '')

    def _parseFacilities(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('setsubi_key', '設備'), '')

    def _parseNeighborhood(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('neighborhood_key', '周辺施設')) or ""

    def _parseSchoolDistrict(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('school_district_key', '学区')) or ""

    def _parseTransactionType(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('transaction_type_key', '取引態様')) or ""
    
    def _parseUrbanPlanning(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('urban_planning_key', '都市計画')) or ""

    def _parseKakuninBango(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('kakunin_bango_key', '建築確認番号')) or ""
        
    def _parseSetback(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('setback_key', 'セットバック')) or ""

    def _parseBiko(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('biko_key', '備考')) or ""

    def _parsePrivateRoadFee(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('shido_futan_key', '私道負担面積')) or ""

    def _parseInfoUpdateDate(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('info_update_date_key', '情報更新日'), '')

    def _parseNextUpdateDate(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('next_update_date_key', '次回更新予定日'), '')

    def _parseImageUrls(self, response: BeautifulSoup, page_url: str = "") -> list[dict[str, str]]:
        """物件詳細 HTML から画像 URL 候補配列を抽出する。"""
        return self._extract_default_image_urls(response, page_url)


# ========== Mansion Parser ==========
class MisawaMansionParser(MisawaParser, MansionParserBase):
    def _parseRights(self, response, specs=None):
        return super()._parseRights(response, specs)

    def _parseHikiwatashi(self, response, specs=None):
        return super()._parseHikiwatashi(response, specs)

    def _parseGenkyo(self, response, specs=None):
        return super()._parseGenkyo(response, specs)

    def _parsePropertyName(self, response, specs=None):
        return super()._parsePropertyName(response, specs)

    def _parseCurrentStatus(self, response, specs=None):
        return super()._parseCurrentStatus(response, specs)


    def _parseChikunengetsu(self, response, specs=None):
        return super()._parseChikunengetsu(response, specs)

    def _parseFloor(self, response, specs=None) -> str:
        target_specs = specs or self._get_specs(response)
        return target_specs.get("階数", "") or target_specs.get("所在階", "") or super()._parseFloor(response, target_specs)

    def _parseSouKosu(self, response, specs=None):
        target_specs = specs or self._get_specs(response)
        val = target_specs.get("総戸数", "")
        if val:
            m = re.search(r'(\d+)', val)
            return int(m.group(1)) if m else None
        return super()._parseSouKosu(response, target_specs)

    def _parseReserveFund(self, response, specs=None):
        target_specs = specs or self._get_specs(response)
        val = target_specs.get("修繕積立金", "")
        return converter.parse_yen(val) if val and 'converter' in globals() else super()._parseReserveFund(response, target_specs)

    def _parseKenpei(self, response, specs=None):
        return super()._parseKenpei(response, specs)

    def _parseYouseki(self, response, specs=None):
        return super()._parseYouseki(response, specs)

    property_type = 'mansion'
    
    def createEntity(self):
        return MisawaMansion()
        
    def _parsePropertyDetailPage(self, item, response):
        item = super()._parsePropertyDetailPage(item, response)
        from package.parser.baseParser import SkipPropertyException

        specs = self._get_specs(response)
        prop_type_str = str(specs.get("物件種別", "") or "")
        prop_name = str(getattr(item, "propertyName", "") or "")
        non_mansion_keywords = (
            "戸建",
            "売地",
            "土地",
            "一棟",
            "アパート",
            "店舗",
            "事務所",
            "倉庫",
            "工場",
            "事業用",
            "収益",
        )
        if any(kw in prop_type_str for kw in non_mansion_keywords) or any(
            kw in prop_name for kw in ("一棟", "中古戸建", "新築戸建", "売地", "アパート")
        ):
            raise SkipPropertyException(
                f"MisawaMansion: Non-kubun mansion property skipped ({prop_type_str} / {prop_name[:40]})",
                permanent=True,
            )

        item.senyuMensekiStr = self._parseSenyuMensekiStr(response)
        item.senyuMenseki = self._parseSenyuMenseki(response)
        if (
            (not item.senyuMenseki or float(item.senyuMenseki) <= 1.0)
            and (specs.get("土地面積") or specs.get("建物面積"))
        ):
            raise SkipPropertyException(
                f"MisawaMansion: Whole-building/non-kubun property without valid senyuMenseki ({item.senyuMenseki}) skipped.",
                permanent=True,
            )
        item.balconyMensekiStr = self._parseBalconyMensekiStr(response)
        item.balconyMenseki = self._parseBalconyMenseki(response)
        item.madori = self._parseMadori(response)
        if not getattr(item, "price", None) and not item.senyuMenseki and not item.madori:
            raise SkipPropertyException("MisawaMansion: Listing ended or empty detail page.")
        item.kaisu = self._parseKaisu(response)
        item.kouzou = self._parseKouzou(response)
        item.chikunengetsuStr = self._parseChikunengetsuStr(response)
        item.soukosuStr = self._parseTotalUnitsStr(response)
        item.soukosu = self._parseTotalUnits(response)
        item.kanriKeitai = self._parseManagementType(response)
        item.kanriKaisya = self._parseManagementCompany(response)
        item.kanrihiStr = self._parseManagementFeeStr(response)
        item.kanrihi = self._parseManagementFee(response)
        item.syuzenTsumitateStr = self._parseRepairReserveStr(response)
        item.syuzenTsumitate = self._parseRepairReserve(response)
        item.tyusyajo = self._parseParkingStatus(response)
        
        return item

    def _parseSenyuMensekiStr(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        key = self.selectors.get("senyu_menseki_key", "専有面積")
        val = target_specs.get(key, "") or target_specs.get("専有面積", "") or target_specs.get("壁芯面積", "")
        if not val:
            for k, v in target_specs.items():
                if ("専有" in str(k) and "面積" in str(k)) or "壁芯" in str(k):
                    val = v
                    break
        return val or ""

    def _parseBalconyMensekiStr(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get("balcony_key", "バルコニー面積"), "")

    def _misawa_senyu_from_outline(self, response) -> Optional[Decimal]:
        """Fallback: scan outline table / body text for 専有面積 / 壁芯."""
        for el in response.select("th, dt, td, dd, li, p, span"):
            txt = el.get_text(" ", strip=True)
            if "専有面積" not in txt and "壁芯" not in txt:
                continue
            m = re.search(r"([0-9.]{1,10})\s*m", txt, re.I)
            if m:
                return Decimal(m.group(1))
            sib = el.find_next(["td", "dd", "span"])
            if not sib:
                continue
            m = re.search(r"([\d.]+)", sib.get_text())
            if m:
                return Decimal(m.group(1))
        return None

    def _misawa_senyu_from_alt_specs(self, response, specs=None) -> Optional[Decimal]:
        """アパート/一棟: 建物面積・延床を専有の代用."""
        target_specs = specs or self._get_specs(response)
        for key in ("建物面積", "延床面積", "専有・建物面積"):
            alt = target_specs.get(key, "")
            if not alt:
                continue
            parsed = converter.parse_menseki(alt)
            if parsed:
                return parsed
        return None

    def _parseSenyuMenseki(self, response, specs=None):
        raw = self._parseSenyuMensekiStr(response, specs)
        parsed = converter.parse_menseki(raw) if raw else None
        if parsed:
            return parsed
        outline = self._misawa_senyu_from_outline(response)
        if outline is not None:
            return outline
        alt = self._misawa_senyu_from_alt_specs(response, specs)
        if alt is not None:
            return alt
        return parsed

    def _parseBalconyMenseki(self, response, _specs=None):
        return converter.parse_menseki(self._parseBalconyMensekiStr(response))

    def _parseMadori(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('madori_key', '間取り'), '')

    def _parseKaisu(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('floor_key', '所在階'), '')

    def _parseKouzou(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('structure_key', '建物構造'), '')

    def _parseChikunengetsuStr(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('chikunengetsu_key')) or target_specs.get(self.selectors.get('kansei_key', '完成時期'), '')

    def _parseTotalUnitsStr(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('soukosu_key', '総戸数'), '')

    def _parseTotalUnits(self, response, _specs=None):
        return converter.parse_numeric(self._parseTotalUnitsStr(response))

    def _parseManagementType(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('kanri_keitai_key', '管理形態'), '')

    def _parseManagementCompany(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('kanri_kaisya_key', '管理会社'), '')

    def _parseManagementFeeStr(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('kanrihi_key', '管理費'), '')

    def _parseManagementFee(self, response, _specs=None):
        val = self._parseManagementFeeStr(response)
        if not val:
            return None
        # if ends with '円' and doesn't contain '万', it's likely just Yen.
        # converter.parse_price adds *10000 at the end if no '万'/'億'
        # Wait, converter.parse_price(val) for "8,680円" -> 8680 * 10000 = 86,800,000
        # This is because it assumes the input is always in "Man-Yen" if no unit.
        if '円' in val and '万' not in val and '億' not in val:
            num_val = re.search(r'(\d[\d,]*)', val)
            if num_val:
                return int(num_val.group(1).replace(',', ''))
        return converter.parse_price(val)

    def _parseRepairReserveStr(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('syuzen_tsumitate_key', '修繕積立金'), '')

    def _parseRepairReserve(self, response, _specs=None):
        val = self._parseRepairReserveStr(response)
        if not val:
            return None
        if '円' in val and '万' not in val and '億' not in val:
            num_val = re.search(r'(\d[\d,]*)', val)
            if num_val:
                return int(num_val.group(1).replace(',', ''))
        return converter.parse_price(val)

    def _parseParkingStatus(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('parking_key', '駐車場'), '')


# ========== Kodate Parser ==========
class MisawaKodateParser(MisawaParser, KodateParserBase):
    def _parseGenkyo(self, response, specs=None):
        return super()._parseGenkyo(response, specs)

    def _parseCurrentStatus(self, response, specs=None):
        return super()._parseCurrentStatus(response, specs)

    def _parsePropertyName(self, response, specs=None):
        return super()._parsePropertyName(response, specs)

    def _parseHikiwatashi(self, response, specs=None):
        return super()._parseHikiwatashi(response, specs)


    def _parseChikunengetsu(self, response, specs=None):
        return super()._parseChikunengetsu(response, specs)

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

    property_type = 'kodate'
    
    def createEntity(self):
        return MisawaKodate()
        
    def _parsePropertyDetailPage(self, item, response):
        item = super()._parsePropertyDetailPage(item, response)
        
        item.tochiMensekiStr = self._parseTochiMensekiStr(response)
        item.tochiMenseki = self._parseTochiMenseki(response)
        item.tatemonoMensekiStr = self._parseTatemonoMensekiStr(response)
        item.tatemonoMenseki = self._parseTatemonoMenseki(response)
        item.madori = self._parseMadori(response)
        item.kouzou = self._parseKouzou(response)
        item.chikunengetsuStr = self._parseChikunengetsuStr(response)
        item.setsudou = self._parseSetsudou(response)
        item.tyusyajo = self._parseParkingCount(response)
        
        self._misawa_apply_setsudou_details(item)
            
        if item.tochiMenseki and getattr(item, 'maguchi', None) and item.maguchi > 0:
            calc_okuyuki = round(item.tochiMenseki / item.maguchi, 2)
            if Decimal(0) < calc_okuyuki <= Decimal("9999.99"):
                item.okuyuki = calc_okuyuki
                item.okuyukiStr = f"{item.okuyuki}m"

        if getattr(item, "traffic", None):
            from package.parser.baseParser import SkipPropertyException
            from package.utils.data_validator import PropertyDataValidator
            if not PropertyDataValidator._has_traffic_minutes(item):
                raise SkipPropertyException(
                    f"Misawa kodate missing source traffic minutes: {item.traffic}",
                    permanent=True,
                )

        return item

    def _parseTochiMensekiStr(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        primary_key = self.selectors.get('tochi_menseki_key', '土地面積')
        for key in (primary_key, *_TOCHI_MENSEKI_SPEC_KEYS):
            val = target_specs.get(key, '')
            if val:
                return val
        return ''

    def _parseTatemonoMensekiStr(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('tatemono_menseki_key', '建物面積'), '')

    def _parseTochiMenseki(self, response, _specs=None):
        return converter.parse_menseki(self._parseTochiMensekiStr(response))

    def _parseTatemonoMenseki(self, response, _specs=None):
        return converter.parse_menseki(self._parseTatemonoMensekiStr(response))

    def _parseMadori(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('madori_key', '間取り'), '')

    def _parseKouzou(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('structure_key', '建物構造'), '')

    def _parseChikunengetsuStr(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('chikunengetsu_key')) or target_specs.get(self.selectors.get('kansei_key', '完成時期'), '')

    def _parseSetsudou(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('setsudou_key', '接道状況'), '')

    def _parseParkingCount(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('parking_key', '駐車場'), '')


# ========== Tochi Parser ==========
class MisawaTochiParser(MisawaParser, TochiParserBase):
    def _parseGenkyo(self, response, specs=None):
        return super()._parseGenkyo(response, specs)

    def _parsePropertyName(self, response, specs=None):
        return super()._parsePropertyName(response, specs)

    def _parseMaguchi(self, response, specs=None):
        return super()._parseMaguchi(response, specs)

    def _parseHikiwatashi(self, response, specs=None):
        return super()._parseHikiwatashi(response, specs)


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

    property_type = 'tochi'
    
    def createEntity(self):
        return MisawaTochi()
        
    def _parsePropertyDetailPage(self, item, response):
        item = super()._parsePropertyDetailPage(item, response)
        
        item.tochiMensekiStr = self._parseTochiMensekiStr(response)
        item.tochiMenseki = self._parseTochiMenseki(response)
        if not item.tochiMenseki or item.tochiMenseki <= 0:
            raise SkipPropertyException(
                f"Misawa tochi listing missing positive tochiMenseki: {item.tochiMensekiStr!r}",
                permanent=True,
            )
        item.chimoku = self._parseChimoku(response)
        item.setsudou = self._parseSetsudou(response)
        item.buildingCondition = self._parseBuildingCondition(response)
        item.currentStatus = self._parseCurrentStatus(response)
        
        self._misawa_apply_setsudou_details(item)
            
        if item.tochiMenseki and item.maguchi and item.maguchi > 0:
            calc_okuyuki = round(item.tochiMenseki / item.maguchi, 2)
            if Decimal(0) < calc_okuyuki <= Decimal("9999.99"):
                item.okuyuki = calc_okuyuki
                item.okuyukiStr = f"{item.okuyuki}m"

        return item

    def _parseTochiMensekiStr(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        primary_key = self.selectors.get('tochi_menseki_key', '土地面積')
        for key in (primary_key, *_TOCHI_MENSEKI_SPEC_KEYS):
            val = target_specs.get(key, '')
            if val:
                return val
        return ''

    def _parseTochiMenseki(self, response, specs=None):
        val = converter.parse_menseki(self._parseTochiMensekiStr(response, specs))
        return val if val is not None else Decimal(0)

    def _parseChimoku(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('chimoku_key', '地目'), '')

    def _parseSetsudou(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('setsudou_key', '接道状況'), '')

    def _parseBuildingCondition(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('kenchiku_joken_key', '建築条件'), '')

    def _parseCurrentStatus(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('genkyo_key', '現況'), '')


# ========== Investment Base Parser ==========
class MisawaInvestmentParser(MisawaParser, InvestmentParserBase):
    """投資用物件共通パーサー"""

    def _parseCurrentStatus(self, response, specs=None):
        target_specs = specs or self._get_specs(response)
        return target_specs.get("現況", "") or target_specs.get("現況状況", "")

    def _parseRights(self, response, specs=None):
        target_specs = specs or self._get_specs(response)
        return target_specs.get("権利", "") or target_specs.get("土地権利", "")

    def _parsePropertyName(self, response, specs=None):
        return super()._parsePropertyName(response, specs)

    property_type = 'investment'

    def _misawa_delegate_invest_parser(self, item, response, shumoku: str):
        """Route apartment vs kodate investment parsers when not already delegating."""
        is_apartment_parser = self.__class__.__name__ == "MisawaInvestmentApartmentParser"
        is_apartment_shumoku = any(tok in shumoku for tok in ("アパート", "マンション", "ビル"))
        if is_apartment_shumoku and not is_apartment_parser:
            parser = MisawaInvestmentApartmentParser()
        elif (not is_apartment_shumoku) and is_apartment_parser:
            parser = MisawaInvestmentKodateParser()
        else:
            return None
        parser._is_delegating = True
        new_item = parser.createEntity()
        new_item.pageUrl = item.pageUrl
        return parser._parsePropertyDetailPage(new_item, response)

    def _misawa_apply_invest_setsudou_details(self, item) -> None:
        self._misawa_apply_setsudou_details(item)

    def _misawa_fill_invest_common_fields(self, item, response) -> None:
        item.grossYield = self._parseGrossYield(response)
        item.annualRent = self._parseAnnualRent(response)
        item.monthlyRent = self._parseMonthlyRent(response)
        item.currentStatus = self._parseCurrentStatus(response)
        item.tochikenri = self._parseTochikenri_I(response)
        item.youtoChiiki = self._parseYoutoChiiki_I(response)
        item.deliveryDate = self._parseDeliveryDate_I(response)
        item.facilities = self._parseFacilities_I(response)
        item.neighborhood = self._parseNeighborhood_I(response)
        item.schoolDistrict = self._parseSchoolDistrict_I(response)
        item.transactionType = self._parseTransactionType_I(response)
        item.biko = self._parseBiko_I(response)
        item.kenpeiStr = self._parseKenpeiStr(response)
        item.kenpei = self._parseKenpei(response)
        item.yousekiStr = self._parseYousekiStr(response)
        item.youseki = self._parseYouseki(response)
        item.kouzou = self._parseKouzou(response)
        item.chikunengetsuStr = self._parseChikunengetsuStr(response)
        item.chikunengetsu = self._parseChikunengetsu(response)
        item.tochiMensekiStr = self._parseTochiMensekiStr(response)
        item.tochiMenseki = self._parseTochiMenseki(response)
        item.tatemonoMensekiStr = self._parseTatemonoMensekiStr(response)
        item.tatemonoMenseki = self._parseTatemonoMenseki(response)

    def _parsePropertyDetailPage(self, item, response):
        if not getattr(self, '_is_delegating', False):
            specs = self._get_specs(response)
            shumoku = specs.get(
                "物件種別", specs.get("物件種目", specs.get("種別", ""))
            )
            if shumoku:
                delegated = self._misawa_delegate_invest_parser(item, response, shumoku)
                if delegated is not None:
                    return delegated

        item = super()._parsePropertyDetailPage(item, response)
        self._misawa_fill_invest_common_fields(item, response)

        specs = self._get_specs(response)
        item.setsudou = self._parseSetsudou(response, specs)
        self._misawa_apply_invest_setsudou_details(item)

        if item.tochiMenseki and getattr(item, 'maguchi', None) and item.maguchi > 0:
            calc_okuyuki = round(item.tochiMenseki / item.maguchi, 2)
            if Decimal(0) < calc_okuyuki <= Decimal("9999.99"):
                item.okuyuki = calc_okuyuki
                item.okuyukiStr = f"{item.okuyuki}m"

        return item

    def _parseGrossYield(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        yield_str = target_specs.get(self.selectors.get('yield_key', '利回り'), '')
        if yield_str:
            match = re.search(r'(\d+(?:\.\d+)?)', yield_str)
            if match:
                return Decimal(match.group(1)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            else:
                logging.warning(f"Could not parse yield number from: {yield_str}")
                return None
        return None

    def _parseAnnualRent(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        val = target_specs.get(self.selectors.get('income_key', '年間予定賃料収入')) or \
              target_specs.get('年間想定賃料収入') or \
              target_specs.get('年間収入')
        return converter.parse_price(val)

    def _parseMonthlyRent(self, response, _specs=None):
        annual_rent = self._parseAnnualRent(response)
        return (annual_rent // 12) if annual_rent else None

    def _parseCurrentStatus(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('status_key', '現況'), '') or target_specs.get('賃貸状況', '')

    def _parseTochikenri_I(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('tochikenri_key', '土地権利'), '')

    def _parseYoutoChiiki_I(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('youto_chiiki_key', '用途地域'), '')

    def _parseDeliveryDate_I(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('delivery_key', '引渡時期'), '')

    def _parseFacilities_I(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('facilities_key', '設備'), '')

    def _parseNeighborhood_I(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('neighborhood_key', '周辺施設'), '')

    def _parseSchoolDistrict_I(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('school_key', '学区'), '')

    def _parseTransactionType_I(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('transaction_key', '取引態様'), '')

    def _parseBiko_I(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('remarks_key', '備考'), '')

    def _parseKouzou(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('structure_key', '建物構造'), '')

    def _parseChikunengetsuStr(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('chikunengetsu_key')) or target_specs.get(self.selectors.get('kansei_key', '完成時期'), '')

    def _parseChikunengetsu(self, response, _specs=None):
        chikunengetsu_str = self._parseChikunengetsuStr(response)
        return converter.parse_chikunengetsu(chikunengetsu_str) if chikunengetsu_str else None

    def _parseTochiMensekiStr(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        primary_key = self.selectors.get('tochi_menseki_key', '土地面積')
        for key in (primary_key, *_TOCHI_MENSEKI_SPEC_KEYS):
            val = target_specs.get(key, '')
            if val:
                return val
        return ''

    def _parseTochiMenseki(self, response, _specs=None):
        return converter.parse_menseki(self._parseTochiMensekiStr(response))

    def _parseTatemonoMensekiStr(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('tatemono_menseki_key', '建物面積'), '') or \
               target_specs.get('延床面積') or target_specs.get('専有面積', '')

    def _parseTatemonoMenseki(self, response, _specs=None):
        return converter.parse_menseki(self._parseTatemonoMensekiStr(response))


# ========== Investment Kodate Parser ==========
class MisawaInvestmentKodateParser(MisawaInvestmentParser, KodateParserBase):
    def _parseGenkyo(self, response, specs=None):
        return super()._parseGenkyo(response, specs)

    def _parsePropertyName(self, response, specs=None):
        return super()._parsePropertyName(response, specs)

    def _parseHikiwatashi(self, response, specs=None):
        return super()._parseHikiwatashi(response, specs)


    def _parseTochiMenseki(self, response, specs=None):
        return super()._parseTochiMenseki(response, specs)

    def _parseTatemonoMenseki(self, response, specs=None):
        return super()._parseTatemonoMenseki(response, specs)

    def _parseMadori(self, response, specs=None) -> str:
        target_specs = specs or self._get_specs(response)
        return target_specs.get("間取り", "") or target_specs.get("間取", "") or super()._parseMadori(response, target_specs)

    def _parseChikunengetsu(self, response, specs=None):
        return super()._parseChikunengetsu(response, specs)

    def _parseKouzou(self, response, specs=None) -> str:
        target_specs = specs or self._get_specs(response)
        return target_specs.get("構造", "") or super()._parseKouzou(response, target_specs)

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

    def createEntity(self):
        return MisawaInvestmentKodate()
    
    def _parsePropertyDetailPage(self, item, response):
        item = super()._parsePropertyDetailPage(item, response)
        if item.__class__ != self.createEntity().__class__:
            return item
        
        # 委譲処理中の場合はSkipPropertyExceptionをバイパス
        if getattr(self, '_is_delegating', False):
            item.propertyType = "Kodate"
            item.setsudou = self._parseSetsudou(response)
            item.chimoku = self._parseChimoku(response)
            return item
            
        # 動的判定: サイトは「物件種別」（旧キー「物件種目」も許容）
        specs = self._get_specs(response)
        syumoku = (
            specs.get("物件種別", "")
            or specs.get("物件種目", "")
            or specs.get("種別", "")
            or (item.propertyName or "")
        )

        if not any(x in syumoku for x in ["戸建", "一戸建て", "借地権付建物"]):
             logging.debug(f"[MisawaKodate] Skipping non-kodate property: {syumoku} at {item.pageUrl}")
             from package.parser.baseParser import SkipPropertyException
             raise SkipPropertyException()

        item.propertyType = "Kodate"
        
        item.setsudou = self._parseSetsudou(response)
        item.chimoku = self._parseChimoku(response)
        
        return item

    def _parseSetsudou(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('setsudou_key', '接道状況'), '')

    def _parseChimoku(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('chimoku_key', '地目'), '')


# ========== Investment Apartment Parser ==========
class MisawaInvestmentApartmentParser(MisawaInvestmentParser, InvestmentParserBase):
    def _parseGenkyo(self, response, specs=None):
        return super()._parseGenkyo(response, specs)

    def _parsePropertyName(self, response, specs=None):
        return super()._parsePropertyName(response, specs)

    def _parseRights(self, response, specs=None):
        return super()._parseRights(response, specs)

    def _parseHikiwatashi(self, response, specs=None):
        return super()._parseHikiwatashi(response, specs)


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

    def createEntity(self):
        return MisawaInvestmentApartment()
    
    def _parsePropertyDetailPage(self, item, response):
        item = super()._parsePropertyDetailPage(item, response)
        if item.__class__ != self.createEntity().__class__:
            return item
        
        # 委譲処理中の場合はSkipPropertyExceptionをバイパス
        if getattr(self, '_is_delegating', False):
            item.propertyType = "Apartment"
            item.soukosuStr = self._parseSoukosuStr(response)
            item.soukosu = self._parseSoukosu(response)
            item.setsudou = self._parseSetsudou(response)
            item.chimoku = self._parseChimoku(response)
            return item
            
        # 動的判定: サイトは「物件種別」（旧キー「物件種目」も許容）
        specs = self._get_specs(response)
        syumoku = (
            specs.get("物件種別", "")
            or specs.get("物件種目", "")
            or specs.get("種別", "")
            or (item.propertyName or "")
        )

        if not any(x in syumoku for x in ["アパート", "一棟アパート", "一棟マンション", "マンション", "ビル", "店舗"]):
             logging.debug(f"[MisawaApartment] Skipping non-apartment property: {syumoku} at {item.pageUrl}")
             from package.parser.baseParser import SkipPropertyException
             raise SkipPropertyException()

        item.propertyType = "Apartment"
        
        item.soukosuStr = self._parseSoukosuStr(response)
        item.soukosu = self._parseSoukosu(response)
        item.setsudou = self._parseSetsudou(response)
        item.chimoku = self._parseChimoku(response)
        
        return item

    def _parseSoukosuStr(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('soukosu_key', '総戸数'), '')

    def _parseSoukosu(self, response, _specs=None):
        return converter.parse_numeric(self._parseSoukosuStr(response))

    def _parseSetsudou(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('setsudou_key', '接道状況'), '')

    def _parseChimoku(self, response, specs=None):
        target_specs = specs if specs is not None else self._get_specs(response)
        return target_specs.get(self.selectors.get('chimoku_key', '地目'), '')
    def _parseRights(self, response, specs=None):
        return super()._parseRights(response, specs)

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