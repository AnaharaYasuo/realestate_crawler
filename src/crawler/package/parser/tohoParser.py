import logging
import re
from urllib.parse import urljoin
from bs4 import BeautifulSoup
from decimal import Decimal

from package.parser.baseParser import (
    ParserBase,
    ListItem,
    MansionParserBase,
    KodateParserBase,
    TochiParserBase,
    ListingEndedException
)
from package.utils import converter
from package.models.mid_brokers import TohoMansion, TohoKodate, TohoTochi

logger = logging.getLogger(__name__)

def _is_unspecified_toho_price(price_str: str) -> bool:
    return price_str.startswith(("----", "-万円")) or price_str in ("-", "--", "---")


def _check_toho_specs_price_withdrawn(response: BeautifulSoup, page_url: str = "") -> None:
    for dl in response.find_all("dl"):
        for dt, dd in zip(dl.find_all("dt"), dl.find_all("dd")):
            if dt.get_text(strip=True) in ("価格", "販売価格", "物件価格"):
                dd_val = dd.get_text(strip=True)
                if _is_unspecified_toho_price(dd_val):
                    raise ListingEndedException(f"Toho listing ended (unspecified/withdrawn price '{dd_val}'): {page_url}")


def _check_toho_heading_price_withdrawn(response: BeautifulSoup, page_url: str = "") -> None:
    for heading_price in response.find_all(class_=re.compile(r"headingPrice|c-property__price", re.I)):
        hp_text = heading_price.get_text(strip=True)
        if _is_unspecified_toho_price(hp_text):
            raise ListingEndedException(f"Toho listing ended (heading price '{hp_text}'): {page_url}")


def check_toho_listing_ended(response: BeautifulSoup, page_url: str = "") -> None:
    if page_url and "/estate_list_seyaku/" in page_url:
        raise ListingEndedException(f"Toho seyaku (contracted) URL: {page_url}")
    title_text = response.title.get_text() if response.title else ""
    body_text = response.body.get_text() if response.body else ""
    all_text = f"{title_text} {body_text}"
    if any(msg in all_text for msg in ("成約済", "お探しの物件は見つかりませんでした", "掲載を終了")):
        raise ListingEndedException(f"Toho listing ended: {page_url}")
    _check_toho_specs_price_withdrawn(response, page_url)
    _check_toho_heading_price_withdrawn(response, page_url)


class TohoBaseParser(ParserBase):
    BASE_URL = "https://th-yokohama.com"

    def getCharset(self):
        return "utf-8"

    async def parsePropertyListPage(self, response: BeautifulSoup):
        detail_links = set()
        for a in response.find_all("a", href=re.compile(r'(?:/detail/|estate_detail_)[a-zA-Z0-9_-]+')):
            href = a.get("href")
            if not href:
                continue
            full_url = href if href.startswith("http") else f"{self.BASE_URL}{href}"
            if full_url not in detail_links:
                detail_links.add(full_url)
                price = self._extract_card_price(a)
                yield ListItem(url=full_url, price=price)

    def _find_next_by_text(self, response: BeautifulSoup) -> str:
        for a in response.find_all("a"):
            if a is None:
                continue
            text = a.get_text(strip=True)
            if ("次へ" in text or "次のページ" in text or text == ">") and a.has_attr("href"):
                href = str(a["href"])
                return urljoin(self.BASE_URL, href)
        return ""

    async def parseNextPage(self, response: BeautifulSoup):
        next_tag = response.select_one('.propertyPager__nextLink, li.next a, a[rel="next"], a.next, .pager a.next')
        if next_tag is not None:
            href = next_tag.get("href")
            if href:
                return urljoin(self.BASE_URL, str(href))
        return self._find_next_by_text(response)

    async def parseRootPage(self, response: BeautifulSoup):
        async for item in self.parsePropertyListPage(response):
            yield item

    @staticmethod
    def _extract_table_specs(response: BeautifulSoup, specs: dict[str, str]) -> None:
        for tr in response.find_all("tr"):
            for th, td in zip(tr.find_all("th"), tr.find_all("td")):
                key = th.get_text(strip=True)
                if key and key not in specs:
                    specs[key] = td.get_text(" ", strip=True)

    def _get_specs(self, response: BeautifulSoup) -> dict[str, str]:
        cached = getattr(response, "_cached_specs", None)
        if cached is not None:
            return cached

        specs = {}
        for dl in response.find_all("dl"):
            for dt, dd in zip(dl.find_all("dt"), dl.find_all("dd")):
                specs[dt.get_text(strip=True)] = dd.get_text(" ", strip=True)

        for row in response.select("div.tab_std"):
            t = row.select_one("div.hyo_t")
            txt = row.select_one("div.hyo_txt")
            if t and txt:
                key = t.get_text(strip=True)
                if key and key not in specs:
                    specs[key] = txt.get_text(" ", strip=True)

        self._extract_table_specs(response, specs)
        response._cached_specs = specs
        return specs

    def _parsePropertyName(self, response: BeautifulSoup, specs=None) -> str:
        h1 = response.find("h1")
        if h1:
            raw_h1 = h1.get_text(" ", strip=True)
            cleaned_h1 = raw_h1.strip()
            while cleaned_h1.startswith("お気に入りに追加"):
                cleaned_h1 = cleaned_h1[len("お気に入りに追加"):].strip()
            if cleaned_h1:
                return cleaned_h1
        if response.title:
            return response.title.get_text(strip=True).split("【")[0].strip()
        return ""

    def _parsePriceStr(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        for key in ("価格", "販売価格", "物件価格"):
            spec_price = specs.get(key, "")
            if spec_price and converter.parse_price(spec_price):
                return spec_price
        for el in response.find_all(class_=re.compile(r'price', re.I)):
            if not self._is_valid_selling_price_element(el):
                continue
            price_text = converter.extract_price_text(el.get_text(strip=True))
            if price_text:
                return price_text
        return ""

    def _parsePrice(self, response: BeautifulSoup, specs=None) -> int | Decimal | None:
        p_str = self._parsePriceStr(response, specs)
        return converter.parse_price(p_str) if p_str else None

    def _parseAddress(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("所在地", "")

    def _parseTransport1(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("交通", "")

    def _parseKenpei(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        val = specs.get("建ぺい率", "") or specs.get("建蔽率", "")
        if not val:
            combined = (
                specs.get("建ぺい率/容積率", "")
                or specs.get("建ぺい率／容積率", "")
                or specs.get("建蔽率/容積率", "")
                or specs.get("建蔽率／容積率", "")
            )
            if combined:
                parts = re.split(r"[/／]", combined)
                if parts:
                    val = parts[0].strip()
        return val

    def _parseYouseki(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        val = specs.get("容積率", "")
        if not val:
            combined = (
                specs.get("建ぺい率/容積率", "")
                or specs.get("建ぺい率／容積率", "")
                or specs.get("建蔽率/容積率", "")
                or specs.get("建蔽率／容積率", "")
            )
            if combined:
                parts = re.split(r"[/／]", combined)
                if len(parts) >= 2:
                    val = parts[1].strip()
        return val

    def _parseRights(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("権利形態", "") or specs.get("土地権利", "")

    def _parseYoutoChiiki(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("用途地域", "")

    def _parseHikiwatashi(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("引渡時期", "") or specs.get("引渡", "")

    def _parseGenkyo(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("現況", "") or specs.get("現況状況", "")

    def _parseCurrentStatus(self, response: BeautifulSoup, specs=None) -> str:
        return self._parseGenkyo(response, specs)

    def _parseSetsudou(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("接道状況", "") or specs.get("接道", "")

    def _parseMaguchi(self, response: BeautifulSoup, specs=None) -> Decimal | None:
        specs = specs or self._get_specs(response)
        val = specs.get("間口", "") or specs.get("接道状況", "")
        return converter.parse_menseki(val) if val else None

    def _parseImageUrls(self, response: BeautifulSoup, page_url: str = "") -> list[dict[str, str]]:
        """物件詳細 HTML から画像 URL 候補配列を抽出する。"""
        return self._extract_default_image_urls(response, page_url)


SPEC_KEY_STRUCTURE_FLOORS = "構造・階建て"


class TohoMansionParser(TohoBaseParser, MansionParserBase):
    def createEntity(self):
        return TohoMansion()

    def _parseSenyuMenseki(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        s = specs.get("専有面積", "")
        return converter.parse_menseki(s) if s else None

    def _parseMadori(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("間取り", "")

    def _parseChikunengetsu(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        s = specs.get("築年月", "")
        return converter.parse_chikunengetsu(s) if s else None

    def _parseKouzou(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get(SPEC_KEY_STRUCTURE_FLOORS, "") or specs.get("構造", "") or specs.get("建物構造", "")

    def _parseFloor(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        raw = (
            specs.get("所在階数", "")
            or specs.get("所在階", "")
            or specs.get("所在階／階数", "")
            or specs.get("所在階/階数", "")
            or specs.get(SPEC_KEY_STRUCTURE_FLOORS, "")
        )
        if "階" in raw:
            idx = raw.find("階")
            start = idx
            while start > 0 and raw[start - 1].isdigit():
                start -= 1
            if start < idx:
                return raw[start:idx + 1]
        return ""

    def _parseSouKosu(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        s = specs.get("総戸数", "")
        m = re.search(r'(\d+)', s)
        return int(m.group(1)) if m else None

    def _parseManagementFee(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        s = specs.get("管理費", "")
        return converter.parse_yen(s) if s else None

    def _parseReserveFund(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        s = specs.get("修繕積立金", "")
        return converter.parse_yen(s) if s else None

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        check_toho_listing_ended(response, getattr(item, 'pageUrl', ''))
        item = super()._parsePropertyDetailPage(item, response)
        specs = self._get_specs(response)
        item.propertyName = self._parsePropertyName(response, specs)
        item.priceStr = self._parsePriceStr(response, specs)
        item.price = self._parsePrice(response, specs) or 0
        item.address = self._parseAddress(response, specs)
        item.traffic = self._parseTransport1(response, specs)
        if item.traffic:
            self._populateTraffic(item, item.traffic)
        item.senyuMenseki = self._parseSenyuMenseki(response, specs)
        item.madori = self._parseMadori(response, specs)
        item.chikunengetsu = self._parseChikunengetsu(response, specs)
        item.chikunengetsuStr = specs.get("築年月", "")
        item.kouzou = self._parseKouzou(response, specs)
        item.kaisu = self._parseFloor(response, specs)
        item.kanrihi = self._parseManagementFee(response, specs)
        item.syuzenTsumitate = self._parseReserveFund(response, specs)
        return item


class TohoKodateParser(TohoBaseParser, KodateParserBase):
    def createEntity(self):
        return TohoKodate()

    def _parseTochiMenseki(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        s = specs.get("土地面積", "")
        return converter.parse_menseki(s) if s else None

    def _parseTatemonoMenseki(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        s = specs.get("建物面積") or specs.get("延床面積") or ""
        return converter.parse_menseki(s) if s else None

    def _parseMadori(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("間取り", "")

    def _parseChikunengetsu(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        s = specs.get("築年月", "")
        return converter.parse_chikunengetsu(s) if s else None

    def _parseKouzou(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get(SPEC_KEY_STRUCTURE_FLOORS, "") or specs.get("構造", "") or specs.get("建物構造", "")

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        check_toho_listing_ended(response, getattr(item, 'pageUrl', ''))
        item = super()._parsePropertyDetailPage(item, response)
        specs = self._get_specs(response)
        item.propertyName = self._parsePropertyName(response, specs)
        item.priceStr = self._parsePriceStr(response, specs)
        item.price = self._parsePrice(response, specs) or 0
        item.address = self._parseAddress(response, specs)
        item.traffic = self._parseTransport1(response, specs)
        if item.traffic:
            self._populateTraffic(item, item.traffic)
        item.tochiMenseki = self._parseTochiMenseki(response, specs)
        item.tochiMensekiStr = specs.get("土地面積", "")
        item.tatemonoMenseki = self._parseTatemonoMenseki(response, specs)
        item.tatemonoMensekiStr = specs.get("建物面積") or specs.get("延床面積") or ""
        item.madori = self._parseMadori(response, specs)
        item.chikunengetsu = self._parseChikunengetsu(response, specs)
        item.chikunengetsuStr = specs.get("築年月", "")
        item.kouzou = self._parseKouzou(response, specs)
        return item


class TohoTochiParser(TohoBaseParser, TochiParserBase):
    def createEntity(self):
        return TohoTochi()

    def _parseTochiMenseki(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        s = specs.get("土地面積", "")
        return converter.parse_menseki(s) if s else None

    def _parseChimoku(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("地目", "")

    def _parseSetsudou(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("接道状況", "") or specs.get("接道", "")

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        check_toho_listing_ended(response, getattr(item, 'pageUrl', ''))
        item = super()._parsePropertyDetailPage(item, response)
        specs = self._get_specs(response)
        item.propertyName = self._parsePropertyName(response, specs)
        item.priceStr = self._parsePriceStr(response, specs)
        item.price = self._parsePrice(response, specs) or 0
        item.address = self._parseAddress(response, specs)
        item.traffic = self._parseTransport1(response, specs)
        if item.traffic:
            self._populateTraffic(item, item.traffic)
        item.tochiMenseki = self._parseTochiMenseki(response, specs)
        item.youtoChiiki = self._parseYoutoChiiki(response, specs)
        item.kenpei = self._parseKenpei(response, specs)
        item.youseki = self._parseYouseki(response, specs)
        return item
