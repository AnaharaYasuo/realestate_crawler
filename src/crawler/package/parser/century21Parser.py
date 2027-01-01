# -*- coding: utf-8 -*-
"""Parsers for Century 21 (センチュリー21 / century21.jp)."""
from __future__ import annotations

import logging
import re
from decimal import Decimal
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from package.models.century21 import Century21Kodate, Century21Mansion, Century21Tochi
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

C21_BASE_URL = "https://www.century21.jp"
_ENDED_MESSAGES = (
    "お探しの物件は見つかりませんでした",
    "ご指定の物件は見つかりませんでした",
    "掲載が終了",
    "掲載を終了",
    "公開を終了",
    "お探しのページは見つかりませんでした",
)
_NOISE_SPEC_KEYS = ("頭金", "返済年数", "金利", "ボーナス")


def check_c21_listing_ended(response: BeautifulSoup, page_url: str = "") -> None:
    title_text = response.title.get_text() if response.title else ""
    body_text = response.body.get_text() if response.body else ""
    all_text = f"{title_text} {body_text}"
    if any(msg in all_text for msg in _ENDED_MESSAGES):
        raise ListingEndedException(f"Century21 listing ended: {page_url}")


def _clean_key(raw: str) -> str:
    return re.sub(r"\s+", "", raw).rstrip("：:").strip()


class Century21BaseParser(ParserBase):
    BASE_URL = C21_BASE_URL
    CATEGORY_SLUG = "mansion"
    PREF_ORDER = (
        "tokyo", "kanagawa", "saitama", "chiba", "ibaraki", "tochigi", "gunma",
        "hokkaido", "aomori", "iwate", "miyagi", "akita", "yamagata", "fukushima",
        "niigata", "toyama", "ishikawa", "fukui", "yamanashi", "nagano",
        "gifu", "shizuoka", "aichi", "mie",
        "shiga", "kyoto", "osaka", "hyogo", "nara", "wakayama",
        "tottori", "shimane", "okayama", "hiroshima", "yamaguchi",
        "tokushima", "kagawa", "ehime", "kochi",
        "fukuoka", "saga", "nagasaki", "kumamoto", "ohita", "miyazaki", "kagoshima", "okinawa",
    )
    DETAIL_PATH_PATTERN = r"^(?:https?://(?:www\.)?century21\.jp)?/(?:mansion|kodate|tochi)/[^/]+/[^/]+/detail/[A-Za-z0-9_-]+"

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
        """Extract municipality listing URLs (with ?limit=100) from a prefecture hub page."""
        seen: set[str] = set()
        pat = re.compile(rf"/{self.CATEGORY_SLUG}/[a-z]+/a_\d+(?:\?|$)")
        for a in response.find_all("a", href=pat):
            href = a.get("href")
            if not href:
                continue
            base_url = urljoin(self.BASE_URL, str(href)).split("?")[0].split("#")[0].rstrip("/")
            list_url = f"{base_url}?limit=100"
            if list_url not in seen:
                seen.add(list_url)
                yield list_url

    def _next_pref_url(self, response: BeautifulSoup) -> str:
        candidates = [
            str(link.get("href", ""))
            for link in response.find_all("link", rel="canonical")
            if link.get("href")
        ]
        og = response.find("meta", property="og:url")
        if og is not None:
            og_content = og.get("content")
            if og_content:
                candidates.append(str(og_content))
        for cur_url in candidates:
            for idx, pref in enumerate(self.PREF_ORDER[:-1]):
                if cur_url.rstrip("/").endswith(f"/{self.CATEGORY_SLUG}/{pref}"):
                    return f"{self.BASE_URL}/{self.CATEGORY_SLUG}/{self.PREF_ORDER[idx + 1]}"
        return ""

    async def parseNextPage(self, response: BeautifulSoup) -> str:
        next_tag = response.select_one(
            'a.pagination--arr.is-next, a[rel="next"], li.next a, a.next, .pagination a.next'
        )
        if next_tag is not None:
            href = next_tag.get("href")
            if href and not str(href).startswith(("#", "javascript:")):
                return urljoin(self.BASE_URL, str(href))
        return self._next_pref_url(response)

    def _get_specs(self, response: BeautifulSoup) -> dict[str, str]:
        cached = getattr(response, "_cached_specs", None)
        if cached is not None:
            return cached

        specs: dict[str, str] = {}
        for tr in response.find_all("tr"):
            ths = tr.find_all("th")
            tds = tr.find_all("td")
            for th, td in zip(ths, tds):
                key = _clean_key(th.get_text(" ", strip=True))
                if not key or len(key) > 30 or any(n in key for n in _NOISE_SPEC_KEYS):
                    continue
                if key not in specs:
                    specs[key] = td.get_text(" ", strip=True)

        response._cached_specs = specs
        return specs

    def _parsePropertyName(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        if specs.get("物件名"):
            return specs["物件名"].strip()
        h1 = response.find("h1")
        if h1 is not None:
            return h1.get_text(" ", strip=True)
        title = response.title.get_text(strip=True) if response.title is not None else ""
        return title.split("|")[0].split("｜")[0].strip()

    def _parsePriceStr(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        for key in ("価格", "販売価格", "物件価格"):
            raw = specs.get(key, "")
            if raw and converter.parse_price(raw):
                return raw.strip()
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
        raw = re.sub(r"地図を見る.*$", "", raw)
        return re.sub(r"\s+", "", raw).strip()

    def _parseTransport1(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return (specs.get("沿線情報", "") or specs.get("交通", "")).strip()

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
        return (specs.get("引渡し", "") or specs.get("引渡時期", "") or specs.get("引渡", "")).strip()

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
        return converter.parse_chikunengetsu(raw) if raw else None

    def _parseKouzou(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return (specs.get("物件構造", "") or specs.get("構造", "") or specs.get("建物構造", "")).strip()

    def _parseMadori(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        raw = specs.get("間取り", "") or specs.get("間取り・向き", "")
        return raw.split()[0].strip() if raw else ""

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


class Century21MansionParser(Century21BaseParser, MansionParserBase):
    CATEGORY_SLUG = "mansion"
    DETAIL_PATH_PATTERN = r"^(?:https?://(?:www\.)?century21\.jp)?/mansion/[^/]+/[^/]+/detail/[A-Za-z0-9_-]+"

    def createEntity(self):
        return Century21Mansion()

    def _parseSenyuMenseki(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        raw = specs.get("専有面積", "")
        return converter.parse_menseki(raw) if raw else None

    def _parseBalconyMenseki(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        raw = specs.get("バルコニー面積", "") or specs.get("その他面積", "")
        return converter.parse_menseki(raw) if raw and "バルコニー" in raw else None

    def _parseFloor(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return (specs.get("階建/階", "") or specs.get("所在階", "") or specs.get("階数", "")).strip()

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

    def _reject_non_property_url(self, url: str) -> None:
        super()._reject_non_property_url(url)
        page_url = str(url or "")
        if "/kodate/" in page_url or "/tochi/" in page_url:
            raise SkipPropertyException(f"Century21Mansion: Non-mansion URL: {page_url}", permanent=True)

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        page_url = str(getattr(item, "pageUrl", "") or "")
        check_c21_listing_ended(response, page_url)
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
        item.balconyMensekiStr = specs.get("バルコニー面積", "") or specs.get("その他面積", "")
        item.balconyMenseki = self._parseBalconyMenseki(response, specs)
        item.kaisu = self._parseFloor(response, specs)
        return item


class Century21KodateParser(Century21BaseParser, KodateParserBase):
    CATEGORY_SLUG = "usedkodate"
    DETAIL_PATH_PATTERN = r"^(?:https?://(?:www\.)?century21\.jp)?/kodate/[^/]+/[^/]+/detail/[A-Za-z0-9_-]+"

    def createEntity(self):
        return Century21Kodate()

    def _parseTochiMenseki(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        raw = specs.get("土地面積", "") or specs.get("敷地面積", "")
        return converter.parse_menseki(raw) if raw else None

    def _parseTatemonoMenseki(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        raw = specs.get("延床面積", "") or specs.get("建物面積", "")
        return converter.parse_menseki(raw) if raw else None

    def _reject_non_property_url(self, url: str) -> None:
        super()._reject_non_property_url(url)
        page_url = str(url or "")
        if "/mansion/" in page_url or "/tochi/" in page_url:
            raise SkipPropertyException(f"Century21Kodate: Non-kodate URL: {page_url}", permanent=True)

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        page_url = str(getattr(item, "pageUrl", "") or "")
        check_c21_listing_ended(response, page_url)
        specs = self._get_specs(response)
        self._populate_common_fields(item, response, specs)

        item.tochiMensekiStr = specs.get("土地面積", "") or specs.get("敷地面積", "")
        item.tochiMenseki = self._parseTochiMenseki(response, specs)
        item.tatemonoMensekiStr = specs.get("延床面積", "") or specs.get("建物面積", "")
        item.tatemonoMenseki = self._parseTatemonoMenseki(response, specs)
        item.chikunengetsuStr = self._parseChikunengetsuStr(response, specs)
        item.chikunengetsu = self._parseChikunengetsu(response, specs)
        item.madori = self._parseMadori(response, specs)
        item.kouzou = self._parseKouzou(response, specs)
        return item


class Century21TochiParser(Century21BaseParser, TochiParserBase):
    CATEGORY_SLUG = "tochi"
    DETAIL_PATH_PATTERN = r"^(?:https?://(?:www\.)?century21\.jp)?/tochi/[^/]+/[^/]+/detail/[A-Za-z0-9_-]+"

    def createEntity(self):
        return Century21Tochi()

    def _parseTochiMenseki(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        raw = specs.get("土地面積", "") or specs.get("敷地面積", "")
        return converter.parse_menseki(raw) if raw else None

    def _reject_non_property_url(self, url: str) -> None:
        super()._reject_non_property_url(url)
        page_url = str(url or "")
        if "/mansion/" in page_url or "/kodate/" in page_url:
            raise SkipPropertyException(f"Century21Tochi: Non-tochi URL: {page_url}", permanent=True)

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        page_url = str(getattr(item, "pageUrl", "") or "")
        check_c21_listing_ended(response, page_url)
        specs = self._get_specs(response)
        self._populate_common_fields(item, response, specs)

        item.tochiMensekiStr = specs.get("土地面積", "") or specs.get("敷地面積", "")
        item.tochiMenseki = self._parseTochiMenseki(response, specs)
        item.youtoChiiki = self._parseYoutoChiiki(response, specs)
        item.kenpei = self._parseKenpei(response, specs)
        item.youseki = self._parseYouseki(response, specs)
        setsudou = self._parseSetsudou(response, specs)
        item.roadStructure = setsudou
        return item
