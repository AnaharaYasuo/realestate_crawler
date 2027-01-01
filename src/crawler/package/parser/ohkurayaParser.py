"""Parser for Okuraya Jutaku (オークラヤ住宅 / ohkuraya.co.jp)."""
from __future__ import annotations

import logging
import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from package.models.ohkuraya import OhkurayaMansion
from package.parser.baseParser import (
    ListItem,
    ListingEndedException,
    MansionParserBase,
    SkipPropertyException,
)
from package.utils import converter

logger = logging.getLogger(__name__)

OHKURAYA_BASE_URL = "https://www.ohkuraya.co.jp"
_ENDED_MESSAGES = (
    "お探しの物件は見つかりませんでした",
    "ご指定の物件は見つかりませんでした",
    "掲載が終了",
    "掲載を終了",
    "公開を終了",
    "お探しのページは見つかりませんでした",
)


def check_ohkuraya_listing_ended(response: BeautifulSoup, page_url: str = "") -> None:
    title_text = response.title.get_text() if response.title else ""
    body_text = response.body.get_text() if response.body else ""
    all_text = f"{title_text} {body_text}"
    if any(msg in all_text for msg in _ENDED_MESSAGES):
        raise ListingEndedException(f"Ohkuraya listing ended: {page_url}")


def _clean_key(raw: str) -> str:
    return re.sub(r"\s+", "", raw).rstrip("：:").strip()


class OhkurayaMansionParser(MansionParserBase):
    BASE_URL = OHKURAYA_BASE_URL
    DETAIL_PATH_PATTERN = r"^(?:https?://(?:www\.)?ohkuraya\.co\.jp)?/property/detail/id/[0-9]+"

    def getCharset(self) -> str:
        return "utf-8"

    def createEntity(self):
        return OhkurayaMansion()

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
            if text in ("次へ", "次のページ", ">", "＞") or "次へ" in text:
                href = str(a["href"])
                if href and not href.startswith("javascript:"):
                    return urljoin(self.BASE_URL, href)
        return ""

    async def parseNextPage(self, response: BeautifulSoup) -> str:
        next_tag = response.select_one(
            'a.c-pagination__next, a[rel="next"], li.next a, a.next, .pagination a.next'
        )
        if next_tag is not None:
            href = next_tag.get("href")
            if href:
                return urljoin(self.BASE_URL, str(href))
        return self._find_next_by_text(response)

    @staticmethod
    def _extract_dl_specs(response: BeautifulSoup, specs: dict[str, str]) -> None:
        for dt in response.find_all("dt"):
            dd = dt.find_next_sibling("dd")
            if dd is None:
                continue
            key = _clean_key(dt.get_text(" ", strip=True))
            if key and key not in specs:
                specs[key] = dd.get_text(" ", strip=True)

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
        self._extract_dl_specs(response, specs)
        self._extract_table_specs(response, specs)
        response._cached_specs = specs
        return specs

    def _parsePropertyName(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        for key in ("マンション名", "物件名"):
            if specs.get(key):
                return specs[key].strip()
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
        raw = re.sub(r"地図を見る.*$", "", raw)
        return re.sub(r"\s+", "", raw).strip()

    def _parseTransport1(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("交通", "").strip()

    def _parseSenyuMenseki(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        raw = specs.get("専有面積", "")
        return converter.parse_menseki(raw) if raw else None

    def _parseBalconyMenseki(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        raw = specs.get("バルコニー面積", "")
        return converter.parse_menseki(raw) if raw else None

    def _parseMadori(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        if "間取り" in specs:
            val = specs.get("間取り", "").strip()
            return val if val else "-"
        return ""

    def _parseChikunengetsuStr(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return (specs.get("築年月", "") or specs.get("建築時期", "")).strip()

    def _parseChikunengetsu(self, response: BeautifulSoup, specs=None):
        raw = self._parseChikunengetsuStr(response, specs)
        return converter.parse_chikunengetsu(raw) if raw else None

    def _parseKouzou(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return (specs.get("建物構造", "") or specs.get("構造", "")).strip()

    def _parseFloor(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return (specs.get("所在階/階建", "") or specs.get("所在階数", "") or specs.get("所在階", "")).strip()

    def _parseSouKosu(self, response: BeautifulSoup, specs=None) -> int | None:
        specs = specs or self._get_specs(response)
        raw = specs.get("棟総戸数/総戸数", "") or specs.get("総戸数", "")
        nums = re.findall(r"(\d+)", raw)
        return int(nums[-1]) if nums else None

    def _parseManagementFee(self, response: BeautifulSoup, specs=None) -> int | None:
        specs = specs or self._get_specs(response)
        raw = specs.get("管理費", "")
        return converter.parse_yen(raw) if raw else None

    def _parseReserveFund(self, response: BeautifulSoup, specs=None) -> int | None:
        specs = specs or self._get_specs(response)
        raw = specs.get("修繕積立金", "")
        return converter.parse_yen(raw) if raw else None

    def _parseRights(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return (specs.get("土地権利", "") or specs.get("権利", "")).strip()

    def _parseYoutoChiiki(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("用途地域", "").strip()

    def _parseKenpei(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("建ぺい率", "").strip()

    def _parseYouseki(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("容積率", "").strip()

    def _parseHikiwatashi(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return (specs.get("引渡し可能年月", "") or specs.get("引渡し", "") or specs.get("引渡時期", "")).strip()

    def _parseGenkyo(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("現況", "").strip()

    def _parseCurrentStatus(self, response: BeautifulSoup, specs=None) -> str:
        return self._parseGenkyo(response, specs)

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        page_url = str(getattr(item, "pageUrl", "") or "")
        check_ohkuraya_listing_ended(response, page_url)
        specs = self._get_specs(response)

        prop_name = self._parsePropertyName(response, specs)
        has_senyu = bool(specs.get("専有面積", "").strip())
        has_tochi = bool(specs.get("土地面積", "").strip())
        if (not has_senyu and has_tochi) or any(kw in prop_name for kw in ("分譲地", "売地")):
            raise SkipPropertyException(
                f"OhkurayaMansion: Non-mansion (land) property skipped: {prop_name or page_url}",
                permanent=True,
            )

        item.propertyName = prop_name
        item.priceStr = self._parsePriceStr(response, specs)
        item.price = self._parsePrice(response, specs) or 0
        item.address = self._parseAddress(response, specs)
        item.traffic = self._parseTransport1(response, specs)
        self._populateTraffic(item, item.traffic)

        item.senyuMensekiStr = specs.get("専有面積", "")
        item.senyuMenseki = self._parseSenyuMenseki(response, specs)
        item.chikunengetsuStr = self._parseChikunengetsuStr(response, specs)
        item.chikunengetsu = self._parseChikunengetsu(response, specs)
        item.kanrihiStr = specs.get("管理費", "")
        item.kanrihi = self._parseManagementFee(response, specs)
        item.syuzenTsumitateStr = specs.get("修繕積立金", "")
        item.syuzenTsumitate = self._parseReserveFund(response, specs)
        item.madori = self._parseMadori(response, specs)
        item.balconyMensekiStr = specs.get("バルコニー面積", "")
        item.balconyMenseki = self._parseBalconyMenseki(response, specs)
        item.kaisu = self._parseFloor(response, specs)
        return item

    def _parseImageUrls(self, response: BeautifulSoup, page_url: str = "") -> list[dict[str, str]]:
        """物件詳細 HTML から画像 URL 候補配列を抽出する。"""
        return self._extract_default_image_urls(response, page_url)
