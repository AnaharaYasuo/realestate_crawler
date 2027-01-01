from package.utils.road_parser import apply_road_details_to_item
from decimal import Decimal
# -*- coding: utf-8 -*-
from bs4 import BeautifulSoup
from package.parser.baseParser import KodateParserBase, MansionParserBase, ParserBase, TochiParserBase
from package.models.afr import AfrMansion, AfrKodate, AfrTochi
from package.utils.selector_loader import SelectorLoader
from package.utils import converter
import logging
import re

logger = logging.getLogger(__name__)

_AFR_NUMBER_BLOCK_RE = re.compile(
    r"\{[^{}]{0,1200}'number':\s*'([^']+)'[^{}]{0,1200}\}"
)
_AFR_NUMBER_FALLBACK_RE = re.compile(r"'number':\s*'([^']+)'")
_AFR_BUKKEN_NAME_RE = re.compile(r"'bukkenName':\s*'([^']*)'")


class AfrParser(ParserBase):

    def _parseCurrentStatus(self, response, specs=None):
        specs = specs or self._get_specs(response)
        return specs.get("現況", "") or specs.get("現況状況", "")

    def _parseRights(self, response, specs=None):
        specs = specs or self._get_specs(response)
        return specs.get("権利", "") or specs.get("土地権利", "")

    def _parseTransport1(self, response, specs=None):
        return super()._parseTransport1(response, specs)

    BASE_URL = 'https://www.hebel-haus.com'
    property_type = ''

    def __init__(self, params=None):
        super().__init__()
        self.selectors = SelectorLoader.load('afr', self.property_type or 'kodate')

    def getCharset(self):
        return "utf-8"

    def getRootDestUrl(self, link_url):
        if link_url.startswith('http'):
            return link_url
        return self.BASE_URL + link_url

    async def parseNextPage(self, response: BeautifulSoup):
        # 1回のAjaxで全物件がロードされるため、改ページ巡回は不要です。
        return ""

    @staticmethod
    def _afr_script_text(response: BeautifulSoup) -> str:
        """Prefer raw <script> text — BeautifulSoup str() can mangle JS object literals."""
        scripts = []
        if hasattr(response, "find_all"):
            for tag in response.find_all("script"):
                if tag.string:
                    scripts.append(tag.string)
                elif tag.get_text:
                    scripts.append(tag.get_text())
        return "\n".join(scripts) if scripts else str(response)

    @staticmethod
    def _afr_collect_detail_ids(html_str: str) -> tuple[list[str], list[str]]:
        """Keep first-seen order; also track mansion-like IDs for prioritization."""
        detail_ids: list[str] = []
        seen: set[str] = set()
        mansion_ids: list[str] = []
        for m in _AFR_NUMBER_BLOCK_RE.finditer(html_str):
            block = m.group(0)
            bno = m.group(1)
            if bno in seen:
                continue
            seen.add(bno)
            detail_ids.append(bno)
            name_m = _AFR_BUKKEN_NAME_RE.search(block)
            name = name_m.group(1) if name_m else ""
            if "マンション" in name or "専有" in block:
                mansion_ids.append(bno)
        if not detail_ids:
            for m in _AFR_NUMBER_FALLBACK_RE.finditer(html_str):
                bno = m.group(1)
                if bno in seen:
                    continue
                seen.add(bno)
                detail_ids.append(bno)
        return detail_ids, mansion_ids

    def _afr_order_detail_ids(
        self, detail_ids: list[str], mansion_ids: list[str]
    ) -> list[str]:
        """Prefer mansion-like rows for AfrMansionParser (list mixes kodate/tochi/ittou)."""
        if self.property_type != "mansion":
            return detail_ids
        if mansion_ids:
            preferred = [bno for bno in mansion_ids if bno in detail_ids]
            rest = [bno for bno in detail_ids if bno not in preferred]
            return preferred + rest
        if len(detail_ids) > 8:
            # Rotate so we do not always burn the budget on the same leading Non-mansion IDs.
            rot = 7
            return detail_ids[rot:] + detail_ids[:rot]
        return detail_ids

    def _afr_detail_next_page_path(self) -> str:
        if self.property_type == "investment":
            return "/stockhebel/purchase/investment/details.html"
        return "/stockhebel/purchase/forhome/details.html"

    async def parseRootPage(self, response: BeautifulSoup):
        html_str = self._afr_script_text(response)
        detail_ids, mansion_ids = self._afr_collect_detail_ids(html_str)
        detail_ids = self._afr_order_detail_ids(detail_ids, mansion_ids)

        logger.info(
            "AfrParser: Extracted %s property numbers from search list.",
            len(detail_ids),
        )
        from package.api.differential import ListItem
        next_page = self._afr_detail_next_page_path()
        for bno in detail_ids:
            url = f"{self.BASE_URL}{next_page}?bno={bno}"
            price_val = None
            # スクリプトブロック内から価格表記 ('price': '4,580万円' または 'kakaku') を探索
            price_m = re.search(rf"'number':\s*'{re.escape(bno)}'[^{{}}]*'(?:price|kakaku)':\s*'([^']+)'", html_str) or \
                      re.search(rf"'(?:price|kakaku)':\s*'([^']+)'[^{{}}]*'number':\s*'{re.escape(bno)}'", html_str)
            if price_m:
                price_val = converter.parse_price(price_m.group(1))
            yield ListItem(url=url, price=price_val)

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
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
        item.genkyo = specs.get("現状", "") or specs.get("現況", "")
        item.hikiwatashi = specs.get("引渡日", "") or specs.get("引渡", "") or specs.get("引渡時期", "")
        item.tochikenri = self._parseRights(response, specs)
        item.torihiki = specs.get("取引態様", "")

        return item

    def _parsePropertyName(self, response: BeautifulSoup, _specs=None):
        # H2要素のうち「物件画像」や「おすすめポイント」などの定型表現を除外して物件名を見つける
        ignore_titles = ["物件詳細", "物件画像", "間取り", "物件タイプ", "おすすめポイント", 
                         "建物メンテナンス情報", "物件情報", "お問い合わせ", 
                         "satisfaction", "recommendation", "検索条件変更"]
        for h2 in response.find_all("h2"):
            text = h2.get_text().strip()
            if text and not any(ign in text.lower() for ign in ignore_titles):
                return text
        # 見つからない場合はH1またはtitleから
        h1 = response.find("h1")
        if h1 is not None:
            h1_text = h1.get_text()
            if h1_text and h1_text.strip():
                return h1_text.strip()
        title_tag = response.find("title")
        if title_tag is not None:
            title_raw = title_tag.get_text()
            if title_raw and title_raw.strip():
                # 「 | 旭化成」などの定型サフィックスを除去（パイプで単純分割して先頭を取得）
                cleaned = title_raw.strip().split('|')[0].split('｜')[0].strip()
                if cleaned:
                    return cleaned
        return "旭化成ヘーベルハウス物件"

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
            lines = [line.strip() for line in re.split(r'[\r\n]+', access_str) if line.strip()]
            traffic_lines.extend(lines)
        return traffic_lines

    def _parseImages(self, response: BeautifulSoup):
        images = []
        # 「/photo/356px/」を含む高解像度画像を優先して抽出
        for img in response.find_all("img"):
            src = img.get("src")
            if src and "/photo/356px/" in src:
                full_url = self.getRootDestUrl(src)
                img.get("alt", "")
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

class AfrMansionParser(AfrParser, MansionParserBase):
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
        self.ModelClass = AfrMansion

    def createEntity(self):
        return AfrMansion()

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        item = super()._parsePropertyDetailPage(item, response)
        specs = self._get_specs(response)

        bukken_type = specs.get("物件種別", "")
        if any(kw in bukken_type for kw in ("一棟", "アパート", "戸建", "土地")):
            from package.parser.baseParser import SkipPropertyException
            raise SkipPropertyException(f"AfrMansion: Non-mansion property (物件種別={bukken_type}).")

        # 間取り
        item.madori = self._parseMadori(response, specs)

        # 専有面積 (マンション必須) — 一棟売は「専有面積（最小）/（最大）」表記
        item.senyuMensekiStr = (
            specs.get("専有面積", "")
            or specs.get("壁芯面積", "")
            or specs.get("専有面積（最小）", "")
            or specs.get("専有面積（最大）", "")
        )
        if not item.senyuMensekiStr:
            for key, value in specs.items():
                if "専有面積" in str(key) and value:
                    item.senyuMensekiStr = value
                    break
        if not item.senyuMensekiStr:
            from package.parser.baseParser import SkipPropertyException
            raise SkipPropertyException("AfrMansion: Non-mansion property (no 専有面積).")
        item.senyuMenseki = converter.parse_menseki(item.senyuMensekiStr)



        # 所在階・総階数
        item.kaisuStr = specs.get("所在階", "")
        item.soukaisuStr = specs.get("総階数", "")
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
            item.kanrihi = converter.parse_yen(item.kanrihiStr) # 単位が円や万円の場合に対応
        item.syuzenTsumitateStr = specs.get("修繕積立金", "")
        if item.syuzenTsumitateStr:
            item.syuzenTsumitate = converter.parse_yen(item.syuzenTsumitateStr)

        # 建物構造・管理形態
        item.kouzou = self._parseKouzou(response, specs)
        item.kanriKeitai = specs.get("管理形態", "")
        item.kanriKaisya = specs.get("管理会社", "")
        item.balconyMensekiStr = specs.get("バルコニー面積", "")
        item.saikou = specs.get("主要採光面", "")

        return item

class AfrKodateParser(AfrParser, KodateParserBase):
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
        self.ModelClass = AfrKodate

    def createEntity(self):
        return AfrKodate()

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        item = super()._parsePropertyDetailPage(item, response)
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
        item.kenpeiStr = specs.get("建ぺい率", "") or specs.get("建蔽率", "")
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

        return item

class AfrTochiParser(AfrParser, TochiParserBase):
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
        self.ModelClass = AfrTochi

    def createEntity(self):
        return AfrTochi()

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        item = super()._parsePropertyDetailPage(item, response)
        specs = self._get_specs(response)

        bukken_type = specs.get("物件種別", "")
        if any(kw in bukken_type for kw in ("戸建", "マンション", "アパート", "一棟")):
            from package.parser.baseParser import SkipPropertyException
            raise SkipPropertyException(f"AfrTochi: Non-tochi property skipped (物件種別={bukken_type}).")

        # 土地面積
        item.tochiMensekiStr = specs.get("土地面積", "")
        if item.tochiMensekiStr:
            item.tochiMenseki = converter.parse_menseki(item.tochiMensekiStr)

        # 建ぺい率・容積率
        item.kenpeiStr = specs.get("建ぺい率", "") or specs.get("建蔽率", "")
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