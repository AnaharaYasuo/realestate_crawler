# -*- coding: utf-8 -*-
"""Parsers for Fukuya Real Estate (福屋不動産販売 / fukuya-k.co.jp)."""
from __future__ import annotations

import logging
import re
from decimal import Decimal
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from package.models.fukuya import FukuyaKodate, FukuyaMansion, FukuyaTochi
from package.parser.baseParser import (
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

FUKUYA_BASE_URL = "https://www.fukuya-k.co.jp"
_ENDED_MESSAGES = (
    "お探しの物件は見つかりませんでした",
    "ご指定の物件は見つかりませんでした",
    "掲載が終了",
    "掲載を終了",
    "公開を終了",
    "お探しのページは見つかりませんでした",
)


def check_fukuya_listing_ended(response: BeautifulSoup, page_url: str = "") -> None:
    title_text = response.title.get_text() if response.title else ""
    body_text = response.body.get_text() if response.body else ""
    all_text = f"{title_text} {body_text}"
    if any(msg in all_text for msg in _ENDED_MESSAGES):
        raise ListingEndedException(f"Fukuya listing ended: {page_url}")


def _clean_fukuya_key(th_tag) -> str:
    # Fukuya <th> often contains a tooltip modal div/span after the label; take first line / primary label.
    parts = [s.strip() for s in th_tag.stripped_strings if s.strip()]
    if not parts:
        return ""
    return re.sub(r"\s+", "", parts[0]).rstrip("：:").strip()


class FukuyaBaseParser(ParserBase):
    BASE_URL = FUKUYA_BASE_URL
    CATEGORY_SLUG = "mansion"
    DETAIL_PATH_PATTERN = r"^(?:https?://(?:www\.)?fukuya-k\.co\.jp)?/(?:shutoken|kansai|fukuoka|chubu|kyushu)/(?:mansion|ikkodate|land)/[^/]+/[^/]+/\d{8,}$"

    def getCharset(self) -> str:
        return "utf-8"

    async def parseRootPage(self, response: BeautifulSoup):
        """Extract nationwide prefecture-wide /area/all listing URLs from /{category} top page."""
        seen: set[str] = set()
        pat = re.compile(rf"/(?:shutoken|kansai|fukuoka|chubu|kyushu)/{self.CATEGORY_SLUG}/[a-z]+/area(?:\?|$)")
        for a in response.find_all("a", href=pat):
            href = a.get("href")
            if not href:
                continue
            area_url = urljoin(self.BASE_URL, str(href)).split("?")[0].split("#")[0].rstrip("/")
            all_url = f"{area_url}/all"
            if all_url not in seen:
                seen.add(all_url)
                yield all_url

    async def parseAreaPage(self, response: BeautifulSoup):
        """Extract municipality /search URLs from a prefecture /area page (compat helper)."""
        seen: set[str] = set()
        pat = re.compile(rf"/(?:shutoken|kansai|fukuoka|chubu|kyushu)/{self.CATEGORY_SLUG}/[^/]+/[^/]+/search(?:\?|$)")
        for a in response.find_all("a", href=pat):
            href = a.get("href")
            if not href:
                continue
            full_url = urljoin(self.BASE_URL, str(href)).split("?")[0].split("#")[0]
            if full_url not in seen:
                seen.add(full_url)
                yield full_url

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

    _INVALID_HREF_PREFIXES = ("#", "javascript:")

    def _find_next_by_pagenavi(self, response: BeautifulSoup) -> str:
        act = response.select_one("ul.pageNaviItem a.act")
        if act is None:
            return ""
        parent = act.parent
        if parent is None:
            return ""
        nxt_li = parent.find_next_sibling("li")
        if nxt_li is None:
            return ""
        nxt_a = nxt_li.find("a")
        if nxt_a is not None:
            href = nxt_a.get("href")
            if href and not str(href).startswith(self._INVALID_HREF_PREFIXES):
                return urljoin(self.BASE_URL, str(href))
        return ""

    def _find_next_by_text(self, response: BeautifulSoup) -> str:
        for a in response.find_all("a", href=True):
            text = a.get_text(strip=True)
            if text in ("次へ", "次のページ", ">", "＞") or "次へ" in text:
                href = str(a["href"])
                if href and not href.startswith(self._INVALID_HREF_PREFIXES):
                    return urljoin(self.BASE_URL, href)
        return ""

    async def parseNextPage(self, response: BeautifulSoup) -> str:
        navi_next = self._find_next_by_pagenavi(response)
        if navi_next:
            return navi_next
        next_tag = response.select_one('a[rel="next"], li.next a, a.next, .pagination a.next')
        if next_tag is not None:
            href = next_tag.get("href")
            if href and not str(href).startswith(self._INVALID_HREF_PREFIXES):
                return urljoin(self.BASE_URL, str(href))
        return self._find_next_by_text(response)

    def _get_specs(self, response: BeautifulSoup) -> dict[str, str]:
        cached = getattr(response, "_cached_specs", None)
        if cached is not None:
            return cached

        specs: dict[str, str] = {}
        for tr in response.find_all("tr"):
            ths = tr.find_all("th")
            tds = tr.find_all("td")
            for th, td in zip(ths, tds):
                key = _clean_fukuya_key(th)
                if key and key not in specs:
                    specs[key] = td.get_text(" ", strip=True)

        setattr(response, "_cached_specs", specs)
        return specs

    def _parsePropertyName(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        if specs.get("物件名"):
            return specs["物件名"].strip()
        main_h1 = response.select_one("h1.mainTtl")
        if main_h1 is not None:
            main_text = main_h1.get_text(" ", strip=True)
            if main_text:
                return main_text
        for h1 in response.find_all("h1"):
            text = h1.get_text(" ", strip=True)
            if not text or text.upper() == "FUKUYA" or "住まい探し" in text or "の物件詳細ページ" in text:
                continue
            return text
        title = response.title.get_text(strip=True) if response.title is not None else ""
        return title.split("／")[0].split("|")[0].split("｜")[0].strip()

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
        raw = re.sub(r"[（(]\s*地図を見る\s*[）)].*$", "", raw)
        return re.sub(r"\s+", "", raw).strip()

    def _parseTransport1(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        raw = specs.get("交通", "")
        return re.sub(r"[（(][^）)]*一覧を見る[）)]", "", raw).strip()

    def _parseKenpei(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("建ぺい率", "").strip()

    def _parseYouseki(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("容積率", "").strip()

    def _parseRights(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return (specs.get("土地権利", "") or specs.get("権利", "")).strip()

    def _parseYoutoChiiki(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("用途地域", "").strip()

    def _parseHikiwatashi(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return (specs.get("引渡可能日", "") or specs.get("引渡し", "") or specs.get("引渡時期", "")).strip()

    def _parseGenkyo(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("現況", "").strip()

    def _parseCurrentStatus(self, response: BeautifulSoup, specs=None) -> str:
        return self._parseGenkyo(response, specs)

    def _parseSetsudou(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return (specs.get("接道状況", "") or specs.get("接道", "")).strip()

    def _parseChimoku(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("地目", "").strip()

    def _parseMaguchi(self, response: BeautifulSoup, specs=None) -> Decimal | None:
        raw = self._parseSetsudou(response, specs)
        m = re.search(r"間口[：:\s]*(\d+(?:\.\d+)?)\s*m", raw)
        return Decimal(m.group(1)) if m else None

    def _parseChikunengetsuStr(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return (specs.get("築年月", "") or specs.get("建築時期", "")).strip()

    def _parseChikunengetsu(self, response: BeautifulSoup, specs=None):
        raw = self._parseChikunengetsuStr(response, specs)
        if not raw:
            return None
        # Normalize '2004（平成16年）年11月' -> '2004年11月'
        norm = re.sub(r"[（(][^）)]+[）)]", "", raw)
        return converter.parse_chikunengetsu(norm)

    def _parseKouzou(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return (specs.get("(建物)構造", "") or specs.get("構造", "") or specs.get("建物構造", "")).strip()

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
        """物件詳細 HTML のギャラリー画像 URL 配列を抽出する。"""
        return self._extract_scoped_image_urls(
            response,
            page_url,
            container_selectors=('ul#slider_main_thum', 'ul#slider_main'),
            url_include_substrings=('/storage/images/obj/',),
        )


class FukuyaMansionParser(FukuyaBaseParser, MansionParserBase):  # type: ignore[misc]
    CATEGORY_SLUG = "mansion"
    DETAIL_PATH_PATTERN = r"^(?:https?://(?:www\.)?fukuya-k\.co\.jp)?/(?:shutoken|kansai|fukuoka|chubu|kyushu)/mansion/[^/]+/[^/]+/\d{8,}$"

    def createEntity(self):
        return FukuyaMansion()

    def _parseSenyuMenseki(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        raw = specs.get("専有面積", "")
        return converter.parse_menseki(raw) if raw else None

    def _parseBalconyMenseki(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        raw = specs.get("バルコニー面積", "")
        return converter.parse_menseki(raw) if raw else None

    def _parseFloor(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return (specs.get("階数/階建", "") or specs.get("所在階", "")).strip()

    def _parseSouKosu(self, response: BeautifulSoup, specs=None) -> int | None:
        specs = specs or self._get_specs(response)
        raw = specs.get("総戸数", "")
        m = re.search(r"(\d+)", raw)
        return int(m.group(1)) if m else None

    def _parseManagementFee(self, response: BeautifulSoup, specs=None) -> int | None:
        specs = specs or self._get_specs(response)
        raw = specs.get("管理費等", "") or specs.get("管理費", "")
        return converter.parse_yen(raw) if raw else None

    def _parseReserveFund(self, response: BeautifulSoup, specs=None) -> int | None:
        specs = specs or self._get_specs(response)
        raw = specs.get("修繕積立金", "")
        return converter.parse_yen(raw) if raw else None

    @staticmethod
    def _reject_non_property_url(url: str) -> None:
        ParserBase._reject_non_property_url(url)
        page_url = str(url or "")
        if "/ikkodate/" in page_url or "/tochi/" in page_url or "/land/" in page_url:
            raise SkipPropertyException(f"FukuyaMansion: Non-mansion URL: {page_url}", permanent=True)

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        page_url = str(getattr(item, "pageUrl", "") or "")
        check_fukuya_listing_ended(response, page_url)
        specs = self._get_specs(response)
        self._populate_common_fields(item, response, specs)

        item.senyuMensekiStr = specs.get("専有面積", "")
        item.senyuMenseki = self._parseSenyuMenseki(response, specs)
        item.chikunengetsuStr = self._parseChikunengetsuStr(response, specs)
        item.chikunengetsu = self._parseChikunengetsu(response, specs)
        item.kanrihiStr = specs.get("管理費等", "") or specs.get("管理費", "")
        item.kanrihi = self._parseManagementFee(response, specs)
        item.syuzenTsumitateStr = specs.get("修繕積立金", "")
        item.syuzenTsumitate = self._parseReserveFund(response, specs)
        item.madori = self._parseMadori(response, specs)
        item.balconyMensekiStr = specs.get("バルコニー面積", "")
        item.balconyMenseki = self._parseBalconyMenseki(response, specs)
        item.kaisu = self._parseFloor(response, specs)
        return item


class FukuyaKodateParser(FukuyaBaseParser, KodateParserBase):  # type: ignore[misc]
    CATEGORY_SLUG = "ikkodate"
    DETAIL_PATH_PATTERN = r"^(?:https?://(?:www\.)?fukuya-k\.co\.jp)?/(?:shutoken|kansai|fukuoka|chubu|kyushu)/ikkodate/[^/]+/[^/]+/\d{8,}$"

    def createEntity(self):
        return FukuyaKodate()

    def _parseTochiMenseki(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        raw = specs.get("土地面積", "") or specs.get("敷地面積", "")
        return converter.parse_menseki(raw) if raw else None

    def _parseTatemonoMenseki(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        raw = specs.get("建物面積", "") or specs.get("延床面積", "")
        return converter.parse_menseki(raw) if raw else None

    @staticmethod
    def _reject_non_property_url(url: str) -> None:
        ParserBase._reject_non_property_url(url)
        page_url = str(url or "")
        if "/mansion/" in page_url or "/tochi/" in page_url or "/land/" in page_url:
            raise SkipPropertyException(f"FukuyaKodate: Non-kodate URL: {page_url}", permanent=True)

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        page_url = str(getattr(item, "pageUrl", "") or "")
        check_fukuya_listing_ended(response, page_url)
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


class FukuyaTochiParser(FukuyaBaseParser, TochiParserBase):  # type: ignore[misc]
    CATEGORY_SLUG = "land"
    DETAIL_PATH_PATTERN = r"^(?:https?://(?:www\.)?fukuya-k\.co\.jp)?/(?:shutoken|kansai|fukuoka|chubu|kyushu)/land/[^/]+/[^/]+/\d{8,}$"

    def createEntity(self):
        return FukuyaTochi()

    def _parseTochiMenseki(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        raw = specs.get("土地面積", "") or specs.get("敷地面積", "")
        return converter.parse_menseki(raw) if raw else None

    @staticmethod
    def _reject_non_property_url(url: str) -> None:
        ParserBase._reject_non_property_url(url)
        page_url = str(url or "")
        if "/mansion/" in page_url or "/ikkodate/" in page_url:
            raise SkipPropertyException(f"FukuyaTochi: Non-tochi URL: {page_url}", permanent=True)

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        page_url = str(getattr(item, "pageUrl", "") or "")
        check_fukuya_listing_ended(response, page_url)
        specs = self._get_specs(response)
        self._populate_common_fields(item, response, specs)

        item.tochiMensekiStr = specs.get("土地面積", "") or specs.get("敷地面積", "")
        item.tochiMenseki = self._parseTochiMenseki(response, specs)
        item.youtoChiiki = self._parseYoutoChiiki(response, specs)
        item.kenpei = self._parseKenpei(response, specs)
        item.youseki = self._parseYouseki(response, specs)
        item.roadStructure = self._parseSetsudou(response, specs)
        return item
