"""Parsers for Mitsubishi Estate House Net (三菱地所ハウスネット / mec-h.com)."""
from __future__ import annotations

import logging
import re
from decimal import Decimal
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from package.models.mec import MecInvestment, MecKodate, MecMansion, MecTochi
from package.parser.baseParser import (
    InvestmentParserBase,
    KodateParserBase,
    ListItem,
    ListingEndedException,
    MansionParserBase,
    ParserBase,
    SkipPropertyException,
    TochiParserBase,
)
from package.utils import converter

logger = logging.getLogger(__name__)

MEC_BASE_URL = "https://www.mec-h.com"
_ENDED_MESSAGES = (
    "お探しの物件は見つかりませんでした",
    "ご指定の物件は見つかりませんでした",
    "掲載を終了いたしました",
    "掲載を終了しました",
    "この物件の掲載は終了しました",
    "お探しのページは見つかりませんでした",
)


def check_mec_listing_ended(response: BeautifulSoup, page_url: str = "") -> None:
    title_text = response.title.get_text() if response.title else ""
    body_text = response.body.get_text() if response.body else ""
    all_text = f"{title_text} {body_text}"
    if any(msg in all_text for msg in _ENDED_MESSAGES):
        raise ListingEndedException(f"Mec listing ended: {page_url}")


def _clean_spec_key(raw: str) -> str:
    return re.sub(r"\s+", "", raw).rstrip("：:").strip()


class MecBaseParser(ParserBase):
    BASE_URL = MEC_BASE_URL
    DETAIL_PATH_PATTERN = r"^(?:https?://(?:www\.)?mec-h\.com)?/(?:mansion|house|land)/detail/[A-Za-z0-9_-]+"

    def getCharset(self) -> str:
        return "utf-8"

    async def parsePropertyListPage(self, response: BeautifulSoup):
        detail_links: set[str] = set()
        for a in response.find_all("a", href=re.compile(self.DETAIL_PATH_PATTERN)):
            href = a.get("href")
            if not href:
                continue
            full_url = urljoin(self.BASE_URL, str(href)).split("?")[0].split("#")[0]
            if full_url not in detail_links:
                detail_links.add(full_url)
                price = self._extract_card_price(a)
                yield ListItem(url=full_url, price=price)

    async def parseRootPage(self, response: BeautifulSoup):
        async for item in self.parsePropertyListPage(response):
            yield item

    def _find_next_by_text(self, response: BeautifulSoup) -> str:
        for a in response.find_all("a", href=True):
            text = a.get_text(strip=True)
            if text in ("次へ", "次のページ", "次のページへ", ">", "＞") or "次へ" in text or "次のページ" in text:
                href = str(a["href"])
                if href and not href.startswith("javascript:"):
                    return urljoin(self.BASE_URL, href)
        return ""

    async def parseNextPage(self, response: BeautifulSoup) -> str:
        next_tag = response.select_one('a[rel="next"], li.next a, a.next, .pagination a.next')
        if next_tag is not None:
            href = next_tag.get("href")
            if href:
                return urljoin(self.BASE_URL, str(href))
        return self._find_next_by_text(response)

    @staticmethod
    def _extract_table_specs(response: BeautifulSoup, specs: dict[str, str]) -> None:
        for tr in response.find_all("tr"):
            th = tr.find("th")
            td = tr.find("td")
            if th is None or td is None:
                continue
            key = _clean_spec_key(th.get_text(" ", strip=True))
            if key and key not in specs:
                specs[key] = td.get_text(" ", strip=True)

    @staticmethod
    def _extract_dl_specs(response: BeautifulSoup, specs: dict[str, str]) -> None:
        for dt in response.find_all("dt"):
            dd = dt.find_next_sibling("dd")
            if dd is None:
                continue
            key = _clean_spec_key(dt.get_text(" ", strip=True))
            if key and key not in specs:
                specs[key] = dd.get_text(" ", strip=True)

    def _get_specs(self, response: BeautifulSoup) -> dict[str, str]:
        cached = getattr(response, "_cached_specs", None)
        if cached is not None:
            return cached

        specs: dict[str, str] = {}
        self._extract_table_specs(response, specs)
        self._extract_dl_specs(response, specs)
        response._cached_specs = specs
        return specs

    def _parsePropertyName(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        if specs.get("物件名"):
            return specs["物件名"].strip()
        h1 = response.find("h1")
        if h1 is not None:
            return h1.get_text(" ", strip=True)
        return ""

    def _parsePriceStr(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        for key in ("価格", "販売価格", "物件価格"):
            raw = specs.get(key, "")
            if raw:
                cleaned = raw.replace("ローンシミュレーション", "").strip()
                if converter.parse_price(cleaned):
                    return cleaned
        for el in response.find_all(class_=re.compile(r"price", re.I)):
            if not self._is_valid_selling_price_element(el):
                continue
            price_text = converter.extract_price_text(el.get_text(" ", strip=True))
            if price_text:
                return price_text
        return ""

    def _parsePrice(self, response: BeautifulSoup, specs=None) -> int | None:
        p_str = self._parsePriceStr(response, specs)
        val = converter.parse_price(p_str) if p_str else None
        return int(val) if val and val > 0 else None

    def _parseAddress(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        raw = specs.get("所在地", "")
        raw = re.sub(r"地図・周辺情報.*$", "", raw)
        return re.sub(r"\s+", "", raw).strip()

    def _parseTransport1(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("交通", "").strip()

    def _parseKenpei(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        if specs.get("建ぺい率"):
            return specs["建ぺい率"].strip()
        combined = specs.get("建ぺい率／容積率", "") or specs.get("建ぺい率/容積率", "")
        m = re.search(r"建ぺい率\s*([0-9０-９]+[%％])", combined)
        return m.group(1) if m else ""

    def _parseYouseki(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        if specs.get("容積率"):
            return specs["容積率"].strip()
        combined = specs.get("建ぺい率／容積率", "") or specs.get("建ぺい率/容積率", "")
        m = re.search(r"容積率\s*([0-9０-９]+[%％])", combined)
        return m.group(1) if m else ""

    def _parseRights(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return (specs.get("土地権利", "") or specs.get("権利", "")).strip()

    def _parseYoutoChiiki(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("用途地域", "").strip()

    def _parseHikiwatashi(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return (specs.get("引渡し", "") or specs.get("引渡時期", "") or specs.get("引渡", "")).strip()

    def _parseGenkyo(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return (specs.get("現況", "") or specs.get("現況状況", "")).strip()

    def _parseCurrentStatus(self, response: BeautifulSoup, specs=None) -> str:
        return self._parseGenkyo(response, specs)

    def _parseSetsudou(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return (specs.get("接道方向", "") or specs.get("接道状況", "") or specs.get("接道", "")).strip()

    def _parseChimoku(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("地目", "").strip()

    def _parseMaguchi(self, response: BeautifulSoup, specs=None) -> Decimal | None:
        specs = specs or self._get_specs(response)
        raw = specs.get("間口", "") or self._parseSetsudou(response, specs)
        m = re.search(r"間口[：:\s]*(\d+(?:\.\d+)?)\s*m", raw)
        if m:
            return Decimal(m.group(1))
        return None

    def _parseChikunengetsuStr(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return (specs.get("建築時期", "") or specs.get("築年月", "")).strip()

    def _parseChikunengetsu(self, response: BeautifulSoup, specs=None):
        raw = self._parseChikunengetsuStr(response, specs)
        return converter.parse_chikunengetsu(raw) if raw else None

    def _parseKouzou(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return (specs.get("構造", "") or specs.get("建物構造", "")).strip()

    def _parseMadori(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("間取り", "").strip()

    def _populate_common_fields(self, item, response: BeautifulSoup, specs: dict[str, str]) -> None:
        item.propertyName = self._parsePropertyName(response, specs)
        item.priceStr = self._parsePriceStr(response, specs)
        item.price = self._parsePrice(response, specs) or 0
        item.address = self._parseAddress(response, specs)
        item.traffic = self._parseTransport1(response, specs)
        self._populateTraffic(item, item.traffic)

    def _parseImageUrls(self, response: BeautifulSoup, page_url: str = "") -> list[dict[str, str]]:
        """物件詳細 HTML から画像 URL 候補配列を抽出する。"""
        return self._extract_default_image_urls(response, page_url)


_SPEC_BALCONY_AREA = "バルコニー面積"


class MecMansionParser(MecBaseParser, MansionParserBase):
    DETAIL_PATH_PATTERN = r"^(?:https?://(?:www\.)?mec-h\.com)?/mansion/detail/[A-Za-z0-9_-]+"

    def createEntity(self):
        return MecMansion()

    def _parseSenyuMenseki(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        raw = specs.get("専有面積", "")
        return converter.parse_menseki(raw) if raw else None

    def _parseFloor(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        floor = specs.get("所在階", "").strip()
        floors = specs.get("階層", "").strip()
        if floor and floors:
            return f"{floor}/{floors}"
        return floor or floors

    def _parseSouKosu(self, response: BeautifulSoup, specs=None) -> int | None:
        specs = specs or self._get_specs(response)
        raw = specs.get("総戸数", "")
        m = re.search(r"(\d+)", raw)
        return int(m.group(1)) if m else None

    def _parseManagementFee(self, response: BeautifulSoup, specs=None) -> int | None:
        specs = specs or self._get_specs(response)
        raw = specs.get("管理費", "")
        return converter.parse_yen(raw) if raw else None

    def _parseReserveFund(self, response: BeautifulSoup, specs=None) -> int | None:
        specs = specs or self._get_specs(response)
        raw = specs.get("修繕積立金", "")
        return converter.parse_yen(raw) if raw else None

    def _parseBalconyMenseki(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        raw = specs.get(_SPEC_BALCONY_AREA, "") or specs.get("その他面積", "")
        if "バルコニー" in raw or specs.get(_SPEC_BALCONY_AREA):
            return converter.parse_menseki(raw)
        return None

    def _reject_non_property_url(self, url: str) -> None:
        super()._reject_non_property_url(url)
        page_url = str(url or "")
        if "/house/" in page_url or "/land/" in page_url or "/biz/" in page_url:
            raise SkipPropertyException(f"MecMansion: Non-mansion URL skipped: {page_url}", permanent=True)

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        page_url = str(getattr(item, "pageUrl", "") or "")
        check_mec_listing_ended(response, page_url)
        specs = self._get_specs(response)
        self._populate_common_fields(item, response, specs)

        item.senyuMensekiStr = specs.get("専有面積", "")
        item.senyuMenseki = self._parseSenyuMenseki(response, specs)
        item.chikunengetsuStr = self._parseChikunengetsuStr(response, specs)
        item.chikunengetsu = self._parseChikunengetsu(response, specs)
        item.kanrihiStr = specs.get("管理費", "")
        item.kanrihi = self._parseManagementFee(response, specs)
        item.syuzenTsumitateStr = specs.get("修繕積立金", "")
        item.syuzenTsumitate = self._parseReserveFund(response, specs)
        item.madori = self._parseMadori(response, specs)
        item.balconyMensekiStr = specs.get(_SPEC_BALCONY_AREA, "") or specs.get("その他面積", "")
        item.balconyMenseki = self._parseBalconyMenseki(response, specs)
        item.kaisu = self._parseFloor(response, specs)
        return item


class MecKodateParser(MecBaseParser, KodateParserBase):
    DETAIL_PATH_PATTERN = r"^(?:https?://(?:www\.)?mec-h\.com)?/house/detail/[A-Za-z0-9_-]+"

    def createEntity(self):
        return MecKodate()

    def _parseTochiMenseki(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        raw = specs.get("土地面積", "") or specs.get("敷地面積", "")
        return converter.parse_menseki(raw) if raw else None

    def _parseTatemonoMenseki(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        raw = specs.get("建物面積", "") or specs.get("延床面積", "")
        return converter.parse_menseki(raw) if raw else None

    def _reject_non_property_url(self, url: str) -> None:
        super()._reject_non_property_url(url)
        page_url = str(url or "")
        if "/mansion/" in page_url or "/land/" in page_url:
            raise SkipPropertyException(f"MecKodate: Non-kodate URL skipped: {page_url}", permanent=True)

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        page_url = str(getattr(item, "pageUrl", "") or "")
        check_mec_listing_ended(response, page_url)
        specs = self._get_specs(response)
        self._populate_common_fields(item, response, specs)

        item.tochiMensekiStr = specs.get("土地面積", "") or specs.get("敷地面積", "")
        item.tochiMenseki = self._parseTochiMenseki(response, specs)
        item.tatemonoMensekiStr = specs.get("建物面積", "") or specs.get("延床面積", "")
        item.tatemonoMenseki = self._parseTatemonoMenseki(response, specs)
        item.chikunengetsuStr = self._parseChikunengetsuStr(response, specs)
        item.chikunengetsu = self._parseChikunengetsu(response, specs)
        item.madori = self._parseMadori(response, specs)
        item.kouzou = self._parseKouzou(response, specs)
        return item


class MecTochiParser(MecBaseParser, TochiParserBase):
    DETAIL_PATH_PATTERN = r"^(?:https?://(?:www\.)?mec-h\.com)?/land/detail/[A-Za-z0-9_-]+"

    def createEntity(self):
        return MecTochi()

    def _parseTochiMenseki(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        raw = specs.get("土地面積", "") or specs.get("敷地面積", "")
        return converter.parse_menseki(raw) if raw else None

    def _parseRoadWidth(self, response: BeautifulSoup, specs=None) -> Decimal | None:
        setsudou = self._parseSetsudou(response, specs)
        m = re.search(r"幅員[：:\s]*(\d+(?:\.\d+)?)\s*m", setsudou)
        return Decimal(m.group(1)) if m else None

    def _parseRoadDirection(self, response: BeautifulSoup, specs=None) -> str:
        setsudou = self._parseSetsudou(response, specs)
        m = re.search(r"方向[：:\s]*([東西南北]+)", setsudou)
        return m.group(1) if m else ""

    def _parseRoadType(self, response: BeautifulSoup, specs=None) -> str:
        setsudou = self._parseSetsudou(response, specs)
        if "公道" in setsudou:
            return "公道"
        if "私道" in setsudou:
            return "私道"
        return ""

    def _reject_non_property_url(self, url: str) -> None:
        super()._reject_non_property_url(url)
        page_url = str(url or "")
        if "/mansion/" in page_url or "/house/" in page_url:
            raise SkipPropertyException(f"MecTochi: Non-tochi URL skipped: {page_url}", permanent=True)

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        page_url = str(getattr(item, "pageUrl", "") or "")
        check_mec_listing_ended(response, page_url)
        specs = self._get_specs(response)
        self._populate_common_fields(item, response, specs)

        item.tochiMensekiStr = specs.get("土地面積", "") or specs.get("敷地面積", "")
        item.tochiMenseki = self._parseTochiMenseki(response, specs)
        item.youtoChiiki = self._parseYoutoChiiki(response, specs)
        item.kenpei = self._parseKenpei(response, specs)
        item.youseki = self._parseYouseki(response, specs)
        setsudou = self._parseSetsudou(response, specs)
        item.roadStructure = setsudou
        item.roadDirection = self._parseRoadDirection(response, specs)
        item.roadType = self._parseRoadType(response, specs)
        rw = self._parseRoadWidth(response, specs)
        if rw is not None:
            item.roadWidth = rw
            item.roadWidthStr = f"{rw}m"
        mg = self._parseMaguchi(response, specs)
        if mg is not None:
            item.maguchi = mg
            item.maguchiStr = f"{mg}m"
        return item


class MecInvestmentParser(MecBaseParser, InvestmentParserBase):
    DETAIL_PATH_PATTERN = r"^(?:https?://(?:www\.)?mec-h\.com)?/biz/[A-Z][A-Za-z0-9]{5,}"

    def createEntity(self):
        return MecInvestment()

    def _parseGrossYield(self, response: BeautifulSoup, specs=None) -> Decimal | None:
        specs = specs or self._get_specs(response)
        for key in ("表面利回り", "想定利回り", "満室時表面利回り", "現行利回り"):
            raw = specs.get(key, "")
            if raw:
                m = re.search(r"(\d+(?:\.\d+)?)", raw)
                if m:
                    return Decimal(m.group(1))
        return None

    def _parseAnnualRent(self, response: BeautifulSoup, specs=None) -> int | None:
        specs = specs or self._get_specs(response)
        for key in ("年間総収入（現状）", "年間想定収入", "満室時想定年間収入", "年間収入"):
            raw = specs.get(key, "")
            if raw:
                val = converter.parse_yen(raw)
                if val:
                    return int(val)
        return None

    def _parseMonthlyRent(self, response: BeautifulSoup, specs=None) -> int | None:
        annual = self._parseAnnualRent(response, specs)
        return annual // 12 if annual else None

    def _parseTochiMenseki(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        raw = specs.get("土地面積", "") or specs.get("敷地面積", "")
        return converter.parse_menseki(raw) if raw else None

    def _parseTatemonoMenseki(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        raw = specs.get("建物面積", "") or specs.get("延床面積", "") or specs.get("専有面積", "")
        return converter.parse_menseki(raw) if raw else None

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        page_url = str(getattr(item, "pageUrl", "") or "")
        check_mec_listing_ended(response, page_url)
        specs = self._get_specs(response)
        self._populate_common_fields(item, response, specs)

        item.grossYield = self._parseGrossYield(response, specs)
        item.annualRent = self._parseAnnualRent(response, specs)
        item.monthlyRent = self._parseMonthlyRent(response, specs)
        item.currentStatus = self._parseCurrentStatus(response, specs)
        item.tochiMensekiStr = specs.get("土地面積", "") or specs.get("敷地面積", "")
        item.tochiMenseki = self._parseTochiMenseki(response, specs)
        item.tatemonoMensekiStr = specs.get("建物面積", "") or specs.get("延床面積", "") or specs.get("専有面積", "")
        item.tatemonoMenseki = self._parseTatemonoMenseki(response, specs)
        item.chikunengetsuStr = self._parseChikunengetsuStr(response, specs)
        item.chikunengetsu = self._parseChikunengetsu(response, specs)
        item.kouzou = self._parseKouzou(response, specs)
        item.kaisu = specs.get("階層", "") or specs.get("階数", "")
        item.youtoChiiki = self._parseYoutoChiiki(response, specs)
        item.kenpei = self._parseKenpei(response, specs)
        item.youseki = self._parseYouseki(response, specs)
        return item
