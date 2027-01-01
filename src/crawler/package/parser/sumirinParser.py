from package.utils.road_parser import apply_road_details_to_item
from decimal import Decimal
# -*- coding: utf-8 -*-
from bs4 import BeautifulSoup
from package.parser.baseParser import (
    IncompatiblePropertyTypeException,
    InvestmentParserBase,
    KodateParserBase,
    ListItem,
    MansionParserBase,
    ParserBase,
    TochiParserBase,
)
from package.models.sumirin import SumirinMansion, SumirinKodate, SumirinTochi, SumirinInvestment
from package.utils import converter
from package.utils.property_type_detector import PropertyTypeDetector
import re
import urllib.parse

LABEL_KENPEI_YOUSEKI = "建ぺい率/容積率"
LABEL_SHOKAI_KAISU = "所在階/階数"


class SumirinParser(ParserBase):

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

    BASE_URL = 'https://www.suminavi.com'
    property_type = ''

    def __init__(self, params=None):
        super().__init__()
        # YAMLセレクタは使わないが、ダミーとして残す
        self.selectors = {}

    def getCharset(self):
        return "utf-8"

    @staticmethod
    def _is_excluded_spec_element(tag) -> bool:
        if not tag:
            return False
        classes = tag.get("class", [])
        class_str = " ".join(classes).lower() if isinstance(classes, list) else str(classes).lower()
        tag_id = str(tag.get("id", "")).lower()
        keywords = ('shp', 'shop', 'branch', 'store', 'tenpo', 'inquiry', 'contact', 'footer', 'aside')
        return any(k in class_str or k in tag_id for k in keywords)

    def _extract_container_specs(self, container) -> dict:
        if self._is_excluded_spec_element(container) or container.find_parent(self._is_excluded_spec_element):
            return {}
        result = {}
        dts = container.select('dt, th')
        dds = container.select('dd, td')
        for dt, dd in zip(dts, dds):
            if self._is_excluded_spec_element(dt) or self._is_excluded_spec_element(dd):
                continue
            k = dt.get_text(strip=True).rstrip("：:")
            v = dd.get_text(strip=True)
            if k:
                result[k] = v
        return result

    def _scrape_specs(self, response: BeautifulSoup) -> dict:
        """物件詳細スペックテーブルから主要項目（所在地、価格、面積等）を辞書として抽出する。

        店舗情報、問い合わせ先、フッターなどに含まれる補助テーブルは除外し、
        物件概要のスペックのみを対象とする。
        """
        resp_id = id(response)
        if not hasattr(self, '_scrape_specs_cache'):
            self._scrape_specs_cache = {}
        if resp_id in self._scrape_specs_cache:
            return self._scrape_specs_cache[resp_id]

        specs = {}
        for container in response.select('div.p-property-detail__table, table.p-property-detail__table, dl, table'):
            specs.update(self._extract_container_specs(container))

        self._scrape_specs_cache[resp_id] = specs
        return specs

    def _parsePrice(self, response: BeautifulSoup, specs=None):
        target_specs = specs if specs is not None else self._scrape_specs(response)
        price_str = target_specs.get("価格", "") or target_specs.get("販売価格", "")
        return converter.parse_price(price_str)

    def _parseAddress(self, response: BeautifulSoup, specs=None):
        target_specs = specs if specs is not None else self._scrape_specs(response)
        return target_specs.get("所在地", "")


    def getRootDestUrl(self, link_url):
        if link_url.startswith('http'):
            return link_url
        if link_url.startswith('/'):
            return self.BASE_URL + link_url
        return self.BASE_URL + '/' + link_url

    async def parseNextPage(self, response: BeautifulSoup):
        # ページネーションの「次へ」リンクを探す
        next_a = (
            response.select_one("li.next a")
            or response.select_one("a.next")
            or response.select_one(".pager .next a")
            or response.select_one(".pagination .next a")
            or response.select_one("a[rel='next']")
        )
        if next_a:
            href = next_a.get("href")
            if href:
                return self.getRootDestUrl(href)

        # テキスト・矢印探索
        for a in response.select(".pager a, .pagination a, nav.pagination a, ul.paging a"):
            text = a.get_text().strip()
            if "次" in text or "next" in text.lower() or text in (">", "»", "＞"):
                href = a.get("href")
                if href:
                    return self.getRootDestUrl(href)
        return ""

    async def parseRootPage(self, response: BeautifulSoup):
        detail_links = set()
        
        # 物件種別から実際のURLパス名へのマッピング
        type_map = {
            'mansion': 'mansion',
            'tochi': 'land',
            'kodate': 'house',
            'investment': 'business'
        }
        target_path = type_map.get(self.property_type, 'mansion')
        
        # 詳細ページのパターン (物件種別に応じて動的に絞り込み、末尾スラッシュは任意)
        pattern = re.compile(rf'/buy/estate/estateInfo/{target_path}/[a-z]+/(\d+)/?')
        for a in response.find_all("a", href=pattern):
            href = a.get("href")
            if href:
                full_url = self.getRootDestUrl(href)
                # パスパラメータの正規化 (クエリパラメータの除去)
                parsed = urllib.parse.urlparse(full_url)
                normalized = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
                if normalized not in detail_links:
                    detail_links.add(normalized)
                    price = self._extract_card_price(a)
                    yield ListItem(url=normalized, price=price)

    def _find_outline_section(self, response: BeautifulSoup):
        for sec in response.find_all("section"):
            h2 = sec.find("h2")
            if h2 and "物件概要" in h2.get_text():
                return sec
        return response.find(class_=re.compile(r'outline|summary|spec', re.I)) or response

    def _normalize_spec_key(self, raw: str) -> str:
        return raw.strip().replace('\n', '').replace(' ', '').replace('\u3000', '').replace("：", "")

    def _ingest_dl_inner_specs(self, outline_sec, specs: dict) -> None:
        for dl in outline_sec.find_all("dl", class_="inner"):
            dt = dl.find("dt", class_="hdg")
            dd = dl.find("dd", class_="dtl")
            if not dt or not dd:
                continue
            key = self._normalize_spec_key(dt.get_text())
            specs[key] = dd.get_text().strip().replace('\n', ' ')

    def _ingest_generic_dl_specs(self, outline_sec, specs: dict) -> None:
        for dl in outline_sec.select("dl"):
            for dt, dd in zip(dl.select("dt"), dl.select("dd")):
                key = self._normalize_spec_key(dt.get_text())
                if key and key not in specs:
                    specs[key] = dd.get_text().strip()

    def _ingest_table_specs(self, outline_sec, specs: dict) -> None:
        for table in outline_sec.select("table"):
            for tr in table.select("tr"):
                th = tr.find("th")
                td = tr.find("td")
                if not th or not td:
                    continue
                key = self._normalize_spec_key(th.get_text())
                if key and key not in specs:
                    specs[key] = td.get_text().strip()

    def _ingest_dl_table_specs(self, outline_sec, specs: dict) -> None:
        self._ingest_generic_dl_specs(outline_sec, specs)
        self._ingest_table_specs(outline_sec, specs)

    def _apply_spec_key_aliases(self, specs: dict) -> None:
        fallback_mappings = {
            "建ぺい率": ["建ペイ率"],
            "容積率": ["容積率"],
            LABEL_KENPEI_YOUSEKI: ["建ぺい・容積率", "建ペイ・容積率", "建ペイ率/容積率", "建ぺい率／容積率"],
            "想定年間収入": [
                "満室想定年収", "想定年収", "想定賃料(年間)", "想定年間賃料",
                "年間想定賃料", "年間想定収入", "想定収入",
            ],
            "想定利回り": ["表面利回り", "利回り", "グロス利回り", "想定グロス利回り"],
            "総戸数": ["戸数", "総区画", "総戸数/総区画"],
            "建物構造": ["構造", "構造・規模"],
            "築年月": ["完成時期", "築年"],
        }
        for std_key, alt_keys in fallback_mappings.items():
            for alt in alt_keys:
                if alt in specs and std_key not in specs:
                    specs[std_key] = specs[alt]
                if std_key in specs and alt not in specs:
                    specs[alt] = specs[std_key]

    def _get_specs(self, response: BeautifulSoup):
        specs = super()._get_specs(response)
        outline_sec = self._find_outline_section(response)
        self._ingest_dl_inner_specs(outline_sec, specs)
        self._ingest_dl_table_specs(outline_sec, specs)
        self._apply_spec_key_aliases(specs)
        return specs

    def _split_address(self, address):
        return super()._split_address(address)

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):

        # 共通部分のパース
        item = super()._parsePropertyDetailPage(item, response)
        
        # タイトル/物件名
        h1 = response.find("h1")
        if h1:
            item.propertyName = h1.get_text().strip()

        # 物件概要スペック表の取得
        specs = self._get_specs(response)
        
        # 価格
        price_str = specs.get("価格", "")
        # 不要な「ローンシミュレーション」などのテキストが入るためクリーンアップ
        if price_str:
            item.priceStr = price_str.split("ローン")[0].strip()
            item.price = converter.parse_price(item.priceStr)

        # 所在地
        item.address = self._parseAddress(response)
        if item.address:
            item.address1, item.address2, item.address3 = self._split_address(item.address)

        # 交通
        traffic_str = specs.get("交通", "")
        if traffic_str:
            # 住友林業の複数路線分割: 2つ以上の空白、改行、または「 路線・駅」の直前で分割
            traffic_lines = [
                t.strip()
                for t in re.split(r"[\r\n]+|\s{2,}|\s+(?=[^・\s]+・[^\s]+?駅)", traffic_str)
                if t.strip()
            ]
            if not traffic_lines:
                traffic_lines = [traffic_str.strip()]
            self._populateTraffic(item, traffic_lines)
            self._apply_sumirin_access_minutes(item, traffic_lines, traffic_str)

        item.biko = specs.get("備考", "")
        item.genkyo = self._parseCurrentStatus(response, specs)
        item.rights = self._parseRights(response, specs)
        item.torihiki = specs.get("取引態様", "")

        return item

    @staticmethod
    def _extract_sumirin_station(line: str):
        if "・" not in line:
            return None, None
        parts = line.split("・", 1)
        r_part = parts[0].strip()
        s_part = parts[1].split()[0].replace("駅", "").strip() if parts[1].strip() else ""
        if r_part and s_part:
            return r_part, s_part
        return None, None

    @classmethod
    def _apply_sumirin_bus_info(cls, item, line: str, idx: int) -> None:
        m_bus = re.search(r"バス\s*(\d{1,3})\s*分", line)
        if m_bus:
            bus_val = int(m_bus.group(1))
            if getattr(item, f"busWalkMinute{idx}", None) in (None, 0):
                setattr(item, f"busWalkMinute{idx}", bus_val)
            if not getattr(item, f"busWalkMinute{idx}Str", None):
                setattr(item, f"busWalkMinute{idx}Str", f"{bus_val}分")
            if hasattr(item, f"busUse{idx}"):
                setattr(item, f"busUse{idx}", 1)

        m_bus_st = re.search(r"バス\d+分\s+([^\s]+?)下車", line)
        if m_bus_st and not getattr(item, f"busStation{idx}", None):
            setattr(item, f"busStation{idx}", m_bus_st.group(1).strip())

    @classmethod
    def _apply_sumirin_single_line(cls, item, line: str, idx: int) -> None:
        r_name, s_name = cls._extract_sumirin_station(line)
        if r_name and not getattr(item, f"railway{idx}", None):
            setattr(item, f"railway{idx}", r_name)
        if s_name and not getattr(item, f"station{idx}", None):
            setattr(item, f"station{idx}", s_name)

        cls._apply_sumirin_bus_info(item, line, idx)

        # 徒歩情報
        m_walk = re.search(r"徒歩\s*(\d{1,3})\s*分", line)
        if m_walk:
            walk_val = int(m_walk.group(1))
            if getattr(item, f"railwayWalkMinute{idx}", None) in (None, 0):
                setattr(item, f"railwayWalkMinute{idx}", walk_val)
            if not getattr(item, f"railwayWalkMinute{idx}Str", None):
                setattr(item, f"railwayWalkMinute{idx}Str", f"{walk_val}分")

    @classmethod
    def _apply_sumirin_access_minutes(cls, item, lines: list, full_str: str) -> None:
        """住友林業の交通文字列から路線・駅・徒歩/バス分数を安全に補完"""
        for idx, line in enumerate(lines[:5], start=1):
            cls._apply_sumirin_single_line(item, line, idx)

        # 第1路線が未設定で全体から徒歩が取れる場合のフォールバック
        if hasattr(item, "railwayWalkMinute1") and getattr(item, "railwayWalkMinute1", None) in (None, 0):
            m_first_walk = re.search(r"徒歩\s*(\d{1,3})\s*分", full_str)
            if m_first_walk:
                val = int(m_first_walk.group(1))
                item.railwayWalkMinute1 = val
                if hasattr(item, "railwayWalkMinute1Str") and not getattr(item, "railwayWalkMinute1Str", None):
                    item.railwayWalkMinute1Str = f"{val}分"

    def _parse_kenpei_youseki(self, item, specs):
        kenpei_str = specs.get("建ぺい率", "") or specs.get(LABEL_KENPEI_YOUSEKI, "")
        youseki_str = specs.get("容積率", "") or specs.get(LABEL_KENPEI_YOUSEKI, "")
        
        if "／" in kenpei_str:
            parts = kenpei_str.split("／")
            if len(parts) >= 2:
                item.kenpeiStr = parts[0].strip()
                item.yousekiStr = parts[1].strip()
        elif "/" in kenpei_str:
            parts = kenpei_str.split("/")
            if len(parts) >= 2:
                item.kenpeiStr = parts[0].strip()
                item.yousekiStr = parts[1].strip()
        else:
            item.kenpeiStr = kenpei_str
            item.yousekiStr = youseki_str
            
        item.kenpei = converter.parse_ratio(item.kenpeiStr)
        item.youseki = converter.parse_ratio(item.yousekiStr)

    def _parseImageUrls(self, response: BeautifulSoup, page_url: str = "") -> list[dict[str, str]]:
        """物件詳細 HTML から画像 URL 候補配列を抽出する。"""
        return self._extract_default_image_urls(response, page_url)

class SumirinMansionParser(SumirinParser, MansionParserBase):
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
        return SumirinMansion()

    def _apply_mansion_floor_fields(self, item, specs):
        item.kaisuStr = (
            specs.get(LABEL_SHOKAI_KAISU, "")
            or specs.get("所在階", "")
            or specs.get("階数", "")
            or specs.get("階建", "")
        )
        if not item.kaisuStr:
            return
        m = re.search(r'(\d{1,5})階', item.kaisuStr)
        if m:
            item.floorType_kai = int(m.group(1))
        m = re.search(r'／(\d{1,5})階建', item.kaisuStr) or re.search(r'(\d{1,5})階建', item.kaisuStr)
        if m:
            item.floorType_chijo = int(m.group(1))
        m = re.search(r'地下(\d{1,5})階', item.kaisuStr)
        if m:
            item.floorType_chika = int(m.group(1))

    def _apply_mansion_menseki_fees(self, item, specs):
        item.senyuMensekiStr = specs.get("専有面積", "") or specs.get("面積", "")
        if item.senyuMensekiStr:
            item.senyuMenseki = converter.parse_menseki(item.senyuMensekiStr)

        item.balconyMensekiStr = specs.get("バルコニー面積", "") or specs.get("バルコニー", "")
        if item.balconyMensekiStr:
            item.balconyMenseki = converter.parse_menseki(item.balconyMensekiStr)

        item.soukosuStr = (
            specs.get("空き物件数/総戸数", "")
            or specs.get("総戸数", "")
            or specs.get("戸数", "")
        )
        if item.soukosuStr:
            m = re.search(r'／(\d+)戸', item.soukosuStr)
            if m:
                item.soukosu = int(m.group(1))
            else:
                item.soukosu = converter.parse_numeric(item.soukosuStr)

        item.kanrihiStr = specs.get("管理費", "") or specs.get("管理費等", "")
        if item.kanrihiStr:
            item.kanrihi = converter.parse_rent(item.kanrihiStr)

        item.syuzenTsumitateStr = specs.get("修繕積立金", "") or specs.get("修繕積立金等", "")
        if item.syuzenTsumitateStr:
            item.syuzenTsumitate = converter.parse_rent(item.syuzenTsumitateStr)

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        item = super()._parsePropertyDetailPage(item, response)
        specs = self._get_specs(response)

        item.madori = self._parseMadori(response, specs)
        self._apply_mansion_menseki_fees(item, specs)
        self._apply_mansion_floor_fields(item, specs)

        item.chikunengetsuStr = specs.get("築年月", "") or specs.get("完成時期", "")
        if item.chikunengetsuStr:
            item.chikunengetsu = converter.parse_chikunengetsu(item.chikunengetsuStr)

        item.kouzou = self._parseKouzou(response, specs)
        item.kanriKeitai = specs.get("管理", "") or specs.get("管理形態", "")

        return item

class SumirinTochiParser(SumirinParser, TochiParserBase):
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
        return SumirinTochi()

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        item = super()._parsePropertyDetailPage(item, response)
        specs = self._get_specs(response)

        item.tochiMensekiStr = specs.get("土地面積", "") or specs.get("敷地面積", "")
        if item.tochiMensekiStr:
            item.tochiMenseki = converter.parse_menseki(item.tochiMensekiStr)

        item.chimoku = self._parseChimoku(response, specs)
        
        self._parse_kenpei_youseki(item, specs)

        item.youtoChiiki = self._parseYoutoChiiki(response, specs)
        item.setsudou = self._parseSetsudou(response, specs)
        apply_road_details_to_item(item, item.setsudou)

        return item

class SumirinInvestmentParser(SumirinParser, InvestmentParserBase):
    def _parsePriceStr(self, response, specs=None):
        return super()._parsePriceStr(response, specs)

    def _parseMonthlyRent(self, response, specs=None):
        return super()._parseMonthlyRent(response, specs)

    def _parseHikiwatashi(self, response, specs=None):
        return super()._parseHikiwatashi(response, specs)

    def _parseRights(self, response, specs=None):
        return super()._parseRights(response, specs)

    def _parseTransport1(self, response, specs=None):
        return super()._parseTransport1(response, specs)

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

    property_type = 'investment'

    def createEntity(self):
        return SumirinInvestment()

    def _apply_invest_gross_yield(self, item, specs):
        gross_yield_str = (
            specs.get("想定利回り", "")
            or specs.get("表面利回り", "")
            or specs.get("利回り", "")
            or specs.get("グロス利回り", "")
        )
        if gross_yield_str and str(gross_yield_str).strip() not in ("-", "－", "―"):
            item.grossYield = converter.parse_ratio(str(gross_yield_str))

    def _apply_invest_annual_rent(self, item, specs):
        annual_rent_str = (
            specs.get("想定年間収入", "")
            or specs.get("年間想定収入", "")
            or specs.get("想定収入", "")
            or specs.get("年間収入", "")
        )
        if not annual_rent_str or str(annual_rent_str).strip() in ("-", "－", "―"):
            return
        rent_val = converter.parse_rent(str(annual_rent_str))
        if rent_val:
            item.annualRent = rent_val
            item.monthlyRent = rent_val // 12

    def _derive_annual_rent_from_yield(self, item):
        if getattr(item, "annualRent", None) or not item.grossYield or not getattr(item, "price", None):
            return
        try:
            gy = float(item.grossYield)
            price = float(item.price)
            if gy <= 0 or price <= 0:
                return
            rent_val = int(price * gy / 100.0)
            if rent_val > 0:
                item.annualRent = rent_val
                item.monthlyRent = rent_val // 12
        except (TypeError, ValueError):
            pass

    def _apply_invest_soukosu(self, item, specs):
        soukosu_str = (
            specs.get("空き物件数/総戸数", "")
            or specs.get("総戸数", "")
            or specs.get("戸数", "")
        )
        if not soukosu_str:
            return
        m = re.search(r'／(\d+)戸', soukosu_str)
        if m:
            item.soukosu = int(m.group(1))
        else:
            item.soukosu = converter.parse_numeric(soukosu_str)

    def _apply_invest_areas(self, item, specs):
        item.tochiMensekiStr = specs.get("土地面積", "") or specs.get("敷地面積", "")
        if item.tochiMensekiStr:
            item.tochiMenseki = converter.parse_menseki(item.tochiMensekiStr)

        item.tatemonoMensekiStr = (
            specs.get("建物面積", "")
            or specs.get("延床面積", "")
            or specs.get("専有面積", "")
        )
        if item.tatemonoMensekiStr:
            item.tatemonoMenseki = converter.parse_menseki(item.tatemonoMensekiStr)

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        item = super()._parsePropertyDetailPage(item, response)
        specs = self._get_specs(response)

        self._apply_invest_gross_yield(item, specs)
        self._apply_invest_annual_rent(item, specs)
        self._derive_annual_rent_from_yield(item)

        item.genkyo = self._parseCurrentStatus(response, specs)
        item.kouzou = (
            self._parseKouzou(response, specs)
            or specs.get("建物構造", "")
            or specs.get("構造", "")
            or specs.get("構造・規模", "")
        )

        item.chikunengetsuStr = specs.get("築年月", "") or specs.get("完成時期", "")
        if item.chikunengetsuStr:
            item.chikunengetsu = converter.parse_chikunengetsu(item.chikunengetsuStr)

        self._apply_invest_soukosu(item, specs)
        item.kaisuStr = (
            specs.get(LABEL_SHOKAI_KAISU, "")
            or specs.get("所在階", "")
            or specs.get("階数", "")
            or specs.get("階建", "")
        )
        self._apply_invest_areas(item, specs)
        self._parse_kenpei_youseki(item, specs)

        item.setsudou = self._parseSetsudou(response, specs)
        apply_road_details_to_item(item, item.setsudou)
        item.chimoku = self._parseChimoku(response, specs)
        item.youtoChiiki = self._parseYoutoChiiki(response, specs)
        item.propertyType = PropertyTypeDetector.detect_investment_type(item.propertyName or "")

        if not item.grossYield or not getattr(item, "annualRent", None):
            raise IncompatiblePropertyTypeException(
                f"Sumirin business/non-yield listing skipped (missing yield/rent): {(item.propertyName or '')[:60]}"
            )

        return item

class SumirinKodateParser(SumirinParser, KodateParserBase):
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
        return SumirinKodate()

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        item = super()._parsePropertyDetailPage(item, response)
        specs = self._get_specs(response)

        item.madori = self._parseMadori(response, specs)

        item.tochiMensekiStr = specs.get("土地面積", "") or specs.get("敷地面積", "")
        if item.tochiMensekiStr:
            item.tochiMenseki = converter.parse_menseki(item.tochiMensekiStr)

        item.tatemonoMensekiStr = specs.get("建物面積", "") or specs.get("延床面積", "") or specs.get("専有面積", "")
        if item.tatemonoMensekiStr:
            item.tatemonoMenseki = converter.parse_menseki(item.tatemonoMensekiStr)

        # 築年月
        item.chikunengetsuStr = specs.get("築年月", "") or specs.get("完成時期", "")
        if item.chikunengetsuStr:
            item.chikunengetsu = converter.parse_chikunengetsu(item.chikunengetsuStr)

        item.kouzou = self._parseKouzou(response, specs)
        item.kaisuStr = specs.get(LABEL_SHOKAI_KAISU, "") or specs.get("所在階", "") or specs.get("階数", "") or specs.get("階建", "")

        self._parse_kenpei_youseki(item, specs)

        item.youtoChiiki = self._parseYoutoChiiki(response, specs)
        item.setsudou = self._parseSetsudou(response, specs)
        apply_road_details_to_item(item, item.setsudou)

        return item