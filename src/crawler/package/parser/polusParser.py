# -*- coding: utf-8 -*-
"""Parsers for Polus (ポラス・ポラスネット中古 / chuko.polusnet.com)."""
from __future__ import annotations

import logging
import re
from decimal import Decimal
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from package.models.polus import PolusKodate, PolusMansion, PolusTochi
from package.parser.baseParser import (
    KodateParserBase,
    ListItem,
    ListingEndedException,
    MansionParserBase,
    ParserBase,
    TochiParserBase,
)
from package.utils import converter

logger = logging.getLogger(__name__)

POLUS_BASE_URL = "https://www.chuko.polusnet.com"
_ENDED_MESSAGES = (
    "お探しの物件は見つかりませんでした",
    "ご指定の物件は見つかりませんでした",
    "掲載が終了",
    "掲載を終了",
    "公開を終了",
    "該当する物件が見つかりませんでした",
)


def check_polus_listing_ended(response: BeautifulSoup, page_url: str = "") -> None:
    title_text = response.title.get_text() if response.title else ""
    body_text = response.body.get_text() if response.body else ""
    all_text = f"{title_text} {body_text}"
    if any(msg in all_text for msg in _ENDED_MESSAGES):
        raise ListingEndedException(f"Polus listing ended: {page_url}")


def _clean_key(raw: str) -> str:
    return re.sub(r"\s+", "", raw).rstrip("：:").strip()


class PolusBaseParser(ParserBase):
    BASE_URL = POLUS_BASE_URL
    CATEGORY_SLUG = "mansion"
    PREF_ORDER = ("tokyo", "saitama", "chiba")
    DETAIL_PATH_PATTERN = r"^(?:https?://(?:www\.)?chuko\.polusnet\.com)?/detail\.php\?k=[A-Za-z0-9_-]+"

    def getCharset(self) -> str:
        return "utf-8"

    async def parsePropertyListPage(self, response: BeautifulSoup):
        detail_links: set[str] = set()
        for a in response.find_all("a", href=re.compile(self.DETAIL_PATH_PATTERN)):
            href = a.get("href")
            if not href:
                continue
            full_url = urljoin(self.BASE_URL, str(href)).split("#")[0]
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
            if text in ("次へ", "次のページ", ">", "＞") or "次へ" in text:
                href = str(a["href"])
                if href and not href.startswith("javascript:"):
                    return urljoin(self.BASE_URL, href)
        return ""

    def _current_area_url(self, response: BeautifulSoup) -> str:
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
            if "/area/" in cur_url:
                return cur_url.split("?")[0].split("#")[0]
        return ""

    def _find_next_by_data_pg(self, response: BeautifulSoup) -> str:
        next_pg = response.select_one("a.modPaging01__link.-next[data-pg]")
        if next_pg is None:
            return ""
        pg = next_pg.get("data-pg")
        if not pg or not str(pg).isdigit():
            return ""
        area_url = self._current_area_url(response)
        if area_url:
            return f"{area_url}?p={pg}"
        return ""

    def _next_pref_url(self, response: BeautifulSoup) -> str:
        area_url = self._current_area_url(response)
        if area_url:
            for idx, pref in enumerate(self.PREF_ORDER[:-1]):
                if f"/area/{pref}/" in area_url:
                    return f"{self.BASE_URL}/{self.CATEGORY_SLUG}/area/{self.PREF_ORDER[idx + 1]}/"
        return ""

    async def parseNextPage(self, response: BeautifulSoup) -> str:
        pg_next = self._find_next_by_data_pg(response)
        if pg_next:
            return pg_next
        next_tag = response.select_one('a[rel="next"], li.next a, a.next, .pager a.next')
        if next_tag is not None:
            href = next_tag.get("href")
            if href and not str(href).startswith("javascript:"):
                return urljoin(self.BASE_URL, str(href))
        nxt = self._find_next_by_text(response)
        if nxt:
            return nxt
        return self._next_pref_url(response)

    @staticmethod
    def _extract_block_specs(response: BeautifulSoup, specs: dict[str, str]) -> None:
        for item_el in response.select(".modBlockDetail01__table-item"):
            t_el = item_el.select_one(".modBlockDetail01__table-title")
            c_el = item_el.select_one(".modBlockDetail01__table-cell")
            if t_el is None or c_el is None:
                continue
            key = _clean_key(t_el.get_text(" ", strip=True))
            if key and key not in specs:
                specs[key] = c_el.get_text(" ", strip=True)

    @staticmethod
    def _extract_table_specs(response: BeautifulSoup, specs: dict[str, str]) -> None:
        for tr in response.find_all("tr"):
            th = tr.find("th")
            td = tr.find("td")
            if th is None or td is None:
                continue
            key = _clean_key(th.get_text(" ", strip=True))
            if key and key not in specs:
                specs[key] = td.get_text(" ", strip=True)

    def _get_specs(self, response: BeautifulSoup) -> dict[str, str]:
        cached = getattr(response, "_cached_specs", None)
        if cached is not None:
            return cached

        specs: dict[str, str] = {}
        self._extract_block_specs(response, specs)
        self._extract_table_specs(response, specs)
        response._cached_specs = specs
        return specs

    def _parsePropertyName(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        for key in ("物件名", "マンション名"):
            if specs.get(key):
                return specs[key].strip()
        h2 = response.select_one("h2.modBlockDetail01__ttl, .modBlockDetail01__header h2, h2")
        if h2 is not None:
            txt = h2.get_text(" ", strip=True)
            if txt:
                return txt
        title = response.title.get_text(strip=True) if response.title is not None else ""
        return title.split("|")[0].split("｜")[0].strip()

    def _parsePriceStr(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        for key in ("販売価格", "価格", "物件価格"):
            raw = specs.get(key, "")
            if raw:
                cleaned = re.sub(r"\s+", "", raw)
                if converter.parse_price(cleaned):
                    return cleaned
        for el in response.select(".modBlockDetail01__value"):
            price_text = converter.extract_price_text(re.sub(r"\s+", "", el.get_text()))
            if price_text:
                return price_text
        return ""

    def _parsePrice(self, response: BeautifulSoup, specs=None) -> int | None:
        p_str = self._parsePriceStr(response, specs)
        val = converter.parse_price(p_str) if p_str else None
        return int(val) if val and val > 0 else None

    def _parseAddress(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        raw = specs.get("所在地", "") or specs.get("住所", "")
        raw = re.sub(r"地図を見る.*$", "", raw)
        return re.sub(r"\s+", "", raw).strip()

    def _parseTransport1(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return (specs.get("交通", "") or specs.get("最寄駅", "")).strip()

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
        return (specs.get("私道負担・接道", "") or specs.get("接道状況", "") or specs.get("接道", "")).strip()

    def _parseChimoku(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("地目", "").strip()

    def _parseMaguchi(self, response: BeautifulSoup, specs=None) -> Decimal | None:
        raw = self._parseSetsudou(response, specs)
        m = re.search(r"間口[：:\s]*(\d+(?:\.\d+)?)\s*m", raw)
        return Decimal(m.group(1)) if m else None

    def _parseChikunengetsuStr(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return (
            specs.get("完成時期（築年月）", "")
            or specs.get("築年月", "")
            or specs.get("建築時期", "")
        ).strip()

    def _parseChikunengetsu(self, response: BeautifulSoup, specs=None):
        raw = self._parseChikunengetsuStr(response, specs)
        return converter.parse_chikunengetsu(raw) if raw else None

    def _parseKouzou(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return (
            specs.get("構造・階数", "")
            or specs.get("構造・工法", "")
            or specs.get("構造", "")
            or specs.get("建物構造", "")
        ).strip()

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


_SPEC_LAND_SIZE = "土地の広さ"


class PolusMansionParser(PolusBaseParser, MansionParserBase):
    CATEGORY_SLUG = "mansion"

    def createEntity(self):
        return PolusMansion()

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
        return (
            specs.get("階数", "")
            or specs.get("所在階/階建", "")
            or specs.get("所在階/構造・階建", "")
            or specs.get("所在階", "")
            or specs.get("階建", "")
        ).strip()

    def _parseSouKosu(self, response: BeautifulSoup, specs=None) -> int | None:
        specs = specs or self._get_specs(response)
        raw = specs.get("総戸数", "")
        m = re.search(r"(\d+)", raw)
        return int(m.group(1)) if m else None

    def _parseManagementFee(self, response: BeautifulSoup, specs=None) -> int | None:
        specs = specs or self._get_specs(response)
        raw = specs.get("管理費（月額）", "") or specs.get("管理費", "")
        return converter.parse_yen(raw) if raw else None

    def _parseReserveFund(self, response: BeautifulSoup, specs=None) -> int | None:
        specs = specs or self._get_specs(response)
        raw = specs.get("修繕積立金（月額）", "") or specs.get("修繕積立金", "")
        return converter.parse_yen(raw) if raw else None

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        page_url = str(getattr(item, "pageUrl", "") or "")
        check_polus_listing_ended(response, page_url)
        specs = self._get_specs(response)
        self._populate_common_fields(item, response, specs)

        item.senyuMensekiStr = specs.get("専有面積", "")
        item.senyuMenseki = self._parseSenyuMenseki(response, specs)
        item.chikunengetsuStr = self._parseChikunengetsuStr(response, specs)
        item.chikunengetsu = self._parseChikunengetsu(response, specs)
        item.kanrihiStr = specs.get("管理費（月額）", "") or specs.get("管理費", "")
        item.kanrihi = self._parseManagementFee(response, specs)
        item.syuzenTsumitateStr = specs.get("修繕積立金（月額）", "") or specs.get("修繕積立金", "")
        item.syuzenTsumitate = self._parseReserveFund(response, specs)
        item.madori = self._parseMadori(response, specs)
        item.balconyMensekiStr = specs.get("バルコニー面積", "")
        item.balconyMenseki = self._parseBalconyMenseki(response, specs)
        item.kaisu = self._parseFloor(response, specs)
        return item


class PolusKodateParser(PolusBaseParser, KodateParserBase):
    CATEGORY_SLUG = "house"

    def createEntity(self):
        return PolusKodate()

    def _parseTochiMenseki(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        raw = specs.get("土地面積", "") or specs.get(_SPEC_LAND_SIZE, "")
        return converter.parse_menseki(raw) if raw else None

    def _parseTatemonoMenseki(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        raw = specs.get("建物面積", "") or specs.get("延床面積", "")
        return converter.parse_menseki(raw) if raw else None

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        page_url = str(getattr(item, "pageUrl", "") or "")
        check_polus_listing_ended(response, page_url)
        specs = self._get_specs(response)
        self._populate_common_fields(item, response, specs)

        item.tochiMensekiStr = specs.get("土地面積", "") or specs.get(_SPEC_LAND_SIZE, "")
        item.tochiMenseki = self._parseTochiMenseki(response, specs)
        item.tatemonoMensekiStr = specs.get("建物面積", "") or specs.get("延床面積", "")
        item.tatemonoMenseki = self._parseTatemonoMenseki(response, specs)
        item.chikunengetsuStr = self._parseChikunengetsuStr(response, specs)
        item.chikunengetsu = self._parseChikunengetsu(response, specs)
        item.madori = self._parseMadori(response, specs)
        item.kouzou = self._parseKouzou(response, specs)
        return item


class PolusTochiParser(PolusBaseParser, TochiParserBase):
    CATEGORY_SLUG = "land"

    def createEntity(self):
        return PolusTochi()

    def _parseTochiMenseki(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        raw = specs.get("土地面積", "") or specs.get(_SPEC_LAND_SIZE, "")
        return converter.parse_menseki(raw) if raw else None

    @staticmethod
    def _extract_road_width_str(setsudou: str) -> str:
        compact = "".join(setsudou.split())
        idx = compact.find("m")
        while idx > 0:
            j = idx - 1
            while j >= 0 and (compact[j].isdigit() or compact[j] == "."):
                j -= 1
            token = compact[j + 1 : idx].strip(".")
            if token and token.count(".") <= 1:
                return token
            idx = compact.find("m", idx + 1)
        return ""

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        page_url = str(getattr(item, "pageUrl", "") or "")
        check_polus_listing_ended(response, page_url)
        specs = self._get_specs(response)
        self._populate_common_fields(item, response, specs)

        item.tochiMensekiStr = specs.get("土地面積", "") or specs.get(_SPEC_LAND_SIZE, "")
        item.tochiMenseki = self._parseTochiMenseki(response, specs)
        item.youtoChiiki = self._parseYoutoChiiki(response, specs)
        item.kenpei = self._parseKenpei(response, specs)
        item.youseki = self._parseYouseki(response, specs)
        setsudou = self._parseSetsudou(response, specs)
        item.roadStructure = setsudou
        width_str = self._extract_road_width_str(setsudou)
        if width_str:
            item.roadWidth = Decimal(width_str)
            item.roadWidthStr = f"{width_str}m"
        if "公道" in setsudou:
            item.roadType = "公道"
        elif "私道" in setsudou:
            item.roadType = "私道"
        return item
