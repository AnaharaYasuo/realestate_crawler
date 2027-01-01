import logging
import re
from bs4 import BeautifulSoup
from decimal import Decimal

from package.parser.baseParser import (
    ListItem,
    MansionParserBase,
    ListingEndedException
)
from package.utils import converter
from package.models.mid_brokers import HasekoMansion

logger = logging.getLogger(__name__)

def check_haseko_listing_ended(response: BeautifulSoup, page_url: str = ""):
    title_text = response.title.get_text() if response.title else ""
    body_text = response.body.get_text() if response.body else ""
    all_text = f"{title_text} {body_text}"
    if any(msg in all_text for msg in ["掲載を終了いたしました", "掲載を終了しました", "お探しの物件は見つかりませんでした", "指定された物件は掲載を終了"]):
        raise ListingEndedException(f"Haseko listing ended: {page_url}")


class HasekoMansionParser(MansionParserBase):
    BASE_URL = "https://www.haseko-chukai.com"
    DEFAULT_LIST_URL = "https://www.haseko-chukai.com/syutoken-buy/mansion/areas/tokyoto-list/"

    def getCharset(self):
        return "utf-8"

    async def parsePropertyListPage(self, response: BeautifulSoup):
        detail_links = set()
        for a in response.find_all("a", href=re.compile(r'/detail/[a-zA-Z0-9_-]+')):
            href = a.get("href")
            if not href:
                continue
            full_url = href if href.startswith("http") else f"{self.BASE_URL}{href}"
            if full_url not in detail_links:
                detail_links.add(full_url)
                price = self._extract_card_price(a)
                yield ListItem(url=full_url, price=price)

    @staticmethod
    def _is_valid_href(href: str | None) -> bool:
        if not href:
            return False
        h = str(href).strip().lower()
        return bool(h and not h.startswith("javascript:") and not h.startswith("#"))

    def _find_next_by_text(self, response: BeautifulSoup) -> str:
        for a in response.find_all("a"):
            if a is None:
                continue
            text = a.get_text(strip=True)
            if ("次へ" in text or "次のページ" in text or text == ">") and a.has_attr("href"):
                href = str(a["href"])
                if self._is_valid_href(href):
                    return href if href.startswith("http") else f"{self.BASE_URL}{href}"
        return ""

    async def parseNextPage(self, response: BeautifulSoup):
        next_li = response.select_one("li.next[data-page]")
        if next_li is not None:
            data_page = str(next_li.get("data-page") or "").strip()
            if data_page.isdigit():
                return f"{self.DEFAULT_LIST_URL}?page={data_page}"
        next_tag = response.select_one('li.next a, a[rel="next"], a.next, .pager a.next')
        if next_tag is not None:
            href = next_tag.get("href")
            if self._is_valid_href(href):
                return str(href) if str(href).startswith("http") else f"{self.BASE_URL}{href}"
        return self._find_next_by_text(response)

    async def parseRootPage(self, response: BeautifulSoup):
        async for item in self.parsePropertyListPage(response):
            yield item

    def createEntity(self):
        return HasekoMansion()

    def _extract_dl_pairs(self, dl) -> dict[str, str]:
        pairs = {}
        dts = dl.find_all("dt")
        dds = dl.find_all("dd")
        if len(dts) == len(dds) and dts:
            for dt, dd in zip(dts, dds):
                k = dt.get_text(strip=True)
                v = dd.get_text(" ", strip=True)
                if k:
                    pairs[k] = v
        elif dts and dds:
            k = dts[0].get_text(strip=True)
            v = dds[0].get_text(" ", strip=True)
            if k:
                pairs[k] = v
        return pairs

    def _get_specs(self, response: BeautifulSoup) -> dict[str, str]:
        cached = getattr(response, "_cached_specs", None)
        if cached is not None:
            return cached

        specs = {}
        for dl in response.find_all("dl"):
            specs.update(self._extract_dl_pairs(dl))

        response._cached_specs = specs
        return specs

    def _parsePropertyName(self, response: BeautifulSoup, specs=None) -> str:
        h1 = response.find("h1")
        if h1:
            return h1.get_text(strip=True)
        if response.title:
            return response.title.get_text(strip=True).split("｜")[0].strip()
        return ""

    def _parsePriceStr(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        for key in ("価格", "販売価格", "物件価格"):
            spec_price = specs.get(key, "").strip()
            if spec_price and spec_price not in ("-", "－", "―", "—") and converter.parse_price(spec_price):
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
        return specs.get("物件所在地", "") or specs.get("所在地", "")

    def _parseTransport1(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("交通", "")

    def _parseSenyuMenseki(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        s = specs.get("専有面積", "")
        return converter.parse_menseki(s) if s else None

    def _parseMadori(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("間取り", "")

    def _parseChikunengetsu(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        s = specs.get("築年月", "") or specs.get("完成時期", "")
        return converter.parse_chikunengetsu(s) if s else None

    def _parseKouzou(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("建物構造", "") or specs.get("構造", "") or specs.get("構造・階建て", "")

    def _parseFloor(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        raw = specs.get("所在階", "") or specs.get("構造・階建て", "")
        if "階" in raw:
            idx = raw.find("階")
            start = idx
            while start > 0 and raw[start - 1].isdigit():
                start -= 1
            if start < idx:
                return raw[start:idx + 1]
        return raw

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

    def _parseKenpei(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        return specs.get("建ぺい率", "")

    def _parseYouseki(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        return specs.get("容積率", "")

    def _parseRights(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("土地権利", "") or specs.get("権利", "")

    def _parseYoutoChiiki(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("用途地域", "")

    def _parseHikiwatashi(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("引渡し", "") or specs.get("引渡時期", "") or specs.get("引渡", "")

    def _parseGenkyo(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("現況", "") or specs.get("現況状況", "")

    def _parseCurrentStatus(self, response: BeautifulSoup, specs=None) -> str:
        return self._parseGenkyo(response, specs)

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        check_haseko_listing_ended(response, getattr(item, 'pageUrl', ''))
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
        item.chikunengetsuStr = specs.get("築年月", "") or specs.get("完成時期", "")
        item.kouzou = self._parseKouzou(response, specs)
        item.kaisu = self._parseFloor(response, specs)
        item.kanrihi = self._parseManagementFee(response, specs)
        item.syuzenTsumitate = self._parseReserveFund(response, specs)
        return item

    def _parseImageUrls(self, response: BeautifulSoup, page_url: str = "") -> list[dict[str, str]]:
        """物件詳細 HTML から画像 URL 候補配列を抽出する。"""
        return self._extract_default_image_urls(response, page_url)
