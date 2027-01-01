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

from package.models.mid_brokers import IetanMansion, IetanKodate, IetanTochi



logger = logging.getLogger(__name__)



def check_ietan_listing_ended(response: BeautifulSoup, page_url: str = ""):

    title_text = response.title.get_text() if response.title else ""

    body_text = response.body.get_text() if response.body else ""

    all_text = f"{title_text} {body_text}"

    if any(msg in all_text for msg in ["お探しの物件は見つかりませんでした", "掲載を終了いたしました", "掲載を終了しました", "指定された物件は掲載を終了"]):

        raise ListingEndedException(f"Ietan listing ended: {page_url}")





class IetanBaseParser(ParserBase):

    BASE_URL = "https://www.ietan.jp"

    DETAIL_PATH_PATTERN = r"^(?:https?://[^/]+)?(?:/(?:mansion|kodate|land))?/detail/[a-zA-Z0-9_-]+"



    def getCharset(self):

        return "utf-8"



    async def parsePropertyListPage(self, response: BeautifulSoup):

        detail_links = set()

        for a in response.find_all("a", href=re.compile(self.DETAIL_PATH_PATTERN)):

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

        next_tag = response.select_one('li.next a, a[rel="next"], a.next, .pager a.next')

        if next_tag is not None:

            href = next_tag.get("href")

            if href:

                return urljoin(self.BASE_URL, str(href))

        return self._find_next_by_text(response)



    async def parseRootPage(self, response: BeautifulSoup):

        async for item in self.parsePropertyListPage(response):

            yield item



    def _get_specs(self, response: BeautifulSoup) -> dict[str, str]:

        cached = getattr(response, "_cached_specs", None)

        if cached is not None:

            return cached



        specs = {}

        section = response.find("section", class_="estateProfile")

        if section:

            for dt in section.find_all("dt"):

                dd = dt.find_next_sibling("dd")

                if dt and dd:

                    key = dt.get_text(strip=True).replace("物件情報の見方", "").strip()

                    val = dd.get_text(" ", strip=True)

                    specs[key] = val



        response._cached_specs = specs

        return specs



    def _parsePropertyName(self, response: BeautifulSoup, specs=None) -> str:

        specs = specs or self._get_specs(response)

        if specs.get("物件名"):

            return specs["物件名"]

        h1 = response.find("h1")

        if h1:

            return h1.get_text(strip=True)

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

        addr = specs.get("所在地", "")

        # Remove "周辺地図を見る"

        return addr.replace("周辺地図を見る", "").strip()



    def _parseTransport1(self, response: BeautifulSoup, specs=None) -> str:

        specs = specs or self._get_specs(response)

        return specs.get("交通", "")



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



    def _parseSetsudou(self, response: BeautifulSoup, specs=None) -> str:

        specs = specs or self._get_specs(response)

        return specs.get("接道状況", "") or specs.get("接道", "")



    def _parseMaguchi(self, response: BeautifulSoup, specs=None) -> Decimal | None:

        specs = specs or self._get_specs(response)

        val = specs.get("間口", "") or specs.get("接道状況", "") or specs.get("接道", "")

        return converter.parse_menseki(val) if val else None

    def _parseImageUrls(self, response: BeautifulSoup, page_url: str = "") -> list[dict[str, str]]:
        """物件詳細 HTML から画像 URL 候補配列を抽出する。"""
        return self._extract_default_image_urls(response, page_url)





SPEC_KEY_STRUCTURE_FLOORS = "構造・階建"





class IetanMansionParser(IetanBaseParser, MansionParserBase):

    DETAIL_PATH_PATTERN = r"^(?:https?://[^/]+)?(?:/mansion)?/detail/[a-zA-Z0-9_-]+"



    def createEntity(self):

        return IetanMansion()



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

        raw = specs.get(SPEC_KEY_STRUCTURE_FLOORS, "")

        if raw:

            parts = raw.split()

            return parts[0] if parts else raw

        return ""



    def _parseFloor(self, response: BeautifulSoup, specs=None) -> str:

        specs = specs or self._get_specs(response)

        raw = specs.get(SPEC_KEY_STRUCTURE_FLOORS, "")

        if "階部分" in raw:

            idx = raw.find("階部分")

            start = idx

            while start > 0 and raw[start - 1].isdigit():

                start -= 1

            if start < idx:

                return raw[start:idx + len("階部分")]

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



    def _reject_non_property_url(self, url: str) -> None:
        super()._reject_non_property_url(url)
        page_url = str(url or "")
        if "/kodate/" in page_url or "/land/" in page_url:
            from package.parser.baseParser import SkipPropertyException
            raise SkipPropertyException(f"IetanMansion: Non-mansion URL skipped: {page_url}", permanent=True)

    _NON_MANSION_TITLE_KEYWORDS = ("店舗・事務所", "住宅付店舗", "店舗付住宅", "売店舗", "売事務所")

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        page_url = str(getattr(item, "pageUrl", "") or "")
        if "/kodate/" in page_url or "/land/" in page_url:
            from package.parser.baseParser import SkipPropertyException
            raise SkipPropertyException(f"IetanMansion: Non-mansion URL skipped: {page_url}", permanent=True)

        check_ietan_listing_ended(response, page_url)

        specs = self._get_specs(response)
        title_text = response.title.get_text() if response.title else ""
        prop_name = self._parsePropertyName(response, specs)
        prop_type_spec = specs.get("物件種別", "") or specs.get("種別", "")
        combined_kind = f"{title_text} {prop_name} {prop_type_spec}"
        if any(kw in combined_kind for kw in self._NON_MANSION_TITLE_KEYWORDS):
            from package.parser.baseParser import SkipPropertyException
            raise SkipPropertyException(
                f"IetanMansion: Non-mansion property type skipped ({prop_name or title_text[:40]}): {page_url}",
                permanent=True,
            )

        item.propertyName = prop_name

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





class IetanKodateParser(IetanBaseParser, KodateParserBase):

    DETAIL_PATH_PATTERN = r"^(?:https?://[^/]+)?(?:/kodate)?/detail/[a-zA-Z0-9_-]+"



    def createEntity(self):

        return IetanKodate()



    def _parseTochiMenseki(self, response: BeautifulSoup, specs=None):

        specs = specs or self._get_specs(response)

        s = specs.get("土地面積", "")

        return converter.parse_menseki(s) if s else None



    def _parseTatemonoMenseki(self, response: BeautifulSoup, specs=None):

        specs = specs or self._get_specs(response)

        s = specs.get("建物面積", "")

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

        return specs.get(SPEC_KEY_STRUCTURE_FLOORS, "") or specs.get("建物構造", "")



    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):

        check_ietan_listing_ended(response, getattr(item, 'pageUrl', ''))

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

        item.tatemonoMensekiStr = specs.get("建物面積", "")

        item.madori = self._parseMadori(response, specs)

        item.chikunengetsu = self._parseChikunengetsu(response, specs)

        item.chikunengetsuStr = specs.get("築年月", "")

        item.kouzou = self._parseKouzou(response, specs)

        return item





class IetanTochiParser(IetanBaseParser, TochiParserBase):

    DETAIL_PATH_PATTERN = r"^(?:https?://[^/]+)?(?:/land)?/detail/[a-zA-Z0-9_-]+"



    def createEntity(self):

        return IetanTochi()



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

        check_ietan_listing_ended(response, getattr(item, 'pageUrl', ''))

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

