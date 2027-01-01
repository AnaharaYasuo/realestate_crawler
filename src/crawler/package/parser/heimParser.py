import re
import logging
import urllib.parse
from bs4 import BeautifulSoup

from package.models.heim import HeimMansion, HeimKodate, HeimTochi
from package.parser.baseParser import (
    IncompatiblePropertyTypeException,
    KodateParserBase,
    ListingEndedException,
    MansionParserBase,
    ParserBase,
    SkipPropertyException,
    TochiParserBase,
)
from package.utils import converter
from package.utils.selector_loader import SelectorLoader

class HeimParser(ParserBase):

    def _parseCurrentStatus(self, response, specs=None):
        specs = specs or self._get_specs(response)
        return specs.get("現況", "") or specs.get("現況状況", "")

    def _parseRights(self, response, specs=None):
        specs = specs or self._get_specs(response)
        return specs.get("権利", "") or specs.get("土地権利", "")

    BASE_URL = 'https://www.sumu-heim.jp'
    ALLOWED_DOMAINS = ('tokyo816.jp', 'sekisuiheim.com', '816.jp', 'kinki-heim.jp', 'chubu-heim.jp')
    property_type = ""

    def __init__(self, params=None):
        self.selectors = SelectorLoader.load('heim', self.property_type)

    async def getResponseBs(self, session, url, charset=None) -> BeautifulSoup:
        return await super().getResponseBs(session, url, charset)


    def getCharset(self):
        return "utf-8"

    @staticmethod
    def _build_outline_url(url: str):
        if not url:
            return None
        parsed = urllib.parse.urlparse(url)
        if "tokyo816.jp" not in (parsed.netloc or "").lower():
            return None
        path = parsed.path or ""
        if "/outline" in path:
            return None
        m = re.match(r"^(/bunjou/property/[^/]+)(?:/index\.html|/)?$", path)
        if not m:
            return None
        return f"{parsed.scheme}://{parsed.netloc}{m.group(1)}/outline/"

    @staticmethod
    def _needs_outline_supplement(item) -> bool:
        if item is None:
            return False
        missing_kenpei = hasattr(item, "kenpei") and not getattr(item, "kenpei", None)
        missing_youseki = hasattr(item, "youseki") and not getattr(item, "youseki", None)
        missing_traffic = hasattr(item, "traffic") and not str(getattr(item, "traffic", "") or "").strip()
        missing_walk = hasattr(item, "railwayWalkMinute1") and getattr(item, "railwayWalkMinute1", None) is None
        return missing_kenpei or missing_youseki or missing_traffic or missing_walk

    @staticmethod
    def _supplement_ratio_field(item, specs: dict, attr: str, str_attr: str, keys: tuple) -> None:
        if not hasattr(item, attr) or getattr(item, attr, None):
            return
        val_str = next((specs.get(k, "") for k in keys if specs.get(k)), "")
        if not val_str:
            return
        if hasattr(item, str_attr) and not getattr(item, str_attr, ""):
            setattr(item, str_attr, val_str)
        setattr(item, attr, converter.parse_ratio(val_str))

    @staticmethod
    def _supplement_traffic_field(item, specs: dict) -> None:
        if hasattr(item, "traffic") and not str(getattr(item, "traffic", "") or "").strip():
            traffic_val = specs.get("交通", "")
            if traffic_val:
                item.traffic = traffic_val
        if not hasattr(item, "railwayWalkMinute1") or getattr(item, "railwayWalkMinute1", None) is not None:
            return
        traffic_src = str(getattr(item, "traffic", "") or "") or specs.get("交通", "")
        m_walk = re.search(r"徒歩\s*(?:約\s*)?(\d+)\s*(?:[~～\-－]\s*\d+\s*)?分", traffic_src)
        if not m_walk:
            return
        mins = int(m_walk.group(1))
        item.railwayWalkMinute1 = mins
        if hasattr(item, "railwayWalkMinute1Str") and not getattr(item, "railwayWalkMinute1Str", ""):
            item.railwayWalkMinute1Str = str(mins)

    @staticmethod
    def _supplement_address_field(item, specs: dict) -> None:
        outline_addr = str(specs.get("所在地", "") or "").strip()
        if not outline_addr:
            return
        cur_addr1 = str(getattr(item, "address1", "") or "").strip()
        if cur_addr1:
            return
        if hasattr(item, "address"):
            item.address = outline_addr
        m_pref = re.match(r"^(北海道|東京都|(?:京都|大阪)府|.{2,3}県)(.*)$", outline_addr)
        if m_pref and hasattr(item, "address1"):
            item.address1 = m_pref.group(1)

    @staticmethod
    def _supplement_text_fields(item, specs: dict) -> None:
        for attr, key in (
            ("kenchikuJoken", "建築条件"),
            ("chimoku", "地目"),
            ("youtoChiiki", "用途地域"),
            ("setsudou", "接道状況"),
        ):
            if hasattr(item, attr) and not str(getattr(item, attr, "") or "").strip() and specs.get(key):
                setattr(item, attr, specs[key])

    @staticmethod
    def _supplement_price_field(item, specs: dict) -> None:
        if not hasattr(item, "price") or getattr(item, "price", None):
            return
        price_str = specs.get("価格", "") or specs.get("販売価格", "")
        if not price_str:
            return
        parsed_price = converter.parse_price(price_str)
        if parsed_price and parsed_price > 0:
            item.price = parsed_price
            if hasattr(item, "priceStr") and not getattr(item, "priceStr", ""):
                item.priceStr = price_str

    @staticmethod
    def _supplement_tochi_menseki_field(item, specs: dict) -> None:
        if not hasattr(item, "tochiMenseki") or getattr(item, "tochiMenseki", None):
            return
        area_str = specs.get("土地面積", "") or specs.get("敷地面積", "")
        if not area_str:
            return
        parsed_area = converter.parse_menseki(area_str)
        if parsed_area and parsed_area > 0:
            item.tochiMenseki = parsed_area
            if hasattr(item, "tochiMensekiStr") and not getattr(item, "tochiMensekiStr", ""):
                item.tochiMensekiStr = area_str

    def _apply_outline_specs(self, item, outline_soup: BeautifulSoup) -> None:
        specs = self._get_specs(outline_soup)
        if not specs:
            return
        self._supplement_price_field(item, specs)
        self._supplement_tochi_menseki_field(item, specs)
        self._supplement_ratio_field(item, specs, "kenpei", "kenpeiStr", ("建ぺい率", "建蔽率"))
        self._supplement_ratio_field(item, specs, "youseki", "yousekiStr", ("容積率",))
        self._supplement_traffic_field(item, specs)
        self._supplement_address_field(item, specs)
        self._supplement_text_fields(item, specs)

    async def parsePropertyDetailPage(self, session, url):
        outline_url = self._build_outline_url(url)
        try:
            item = await super().parsePropertyDetailPage(session, url)
        except ListingEndedException:
            raise
        except SkipPropertyException:
            if not outline_url:
                raise
            # Property hub index page (/bunjou/property/<id>/index.html) often omits price/area;
            # retry parsing directly against the /outline/ page before giving up.
            item = await super().parsePropertyDetailPage(session, outline_url)
            if item is not None:
                item.pageUrl = url
            return item
        if outline_url and self._needs_outline_supplement(item):
            try:
                content = await self._getContent(session, outline_url)
                if content:
                    outline_soup = self._soup_from_content(content, self.getCharset())
                    self._apply_outline_specs(item, outline_soup)
            except Exception as exc:
                logging.warning(f"[Heim] Failed to supplement from outline URL {outline_url}: {exc}")
        return item

    def _parsePrice(self, response: BeautifulSoup, specs=None):
        return super()._parsePrice(response, specs)

    def _parseAddress(self, response: BeautifulSoup, specs=None):
        return super()._parseAddress(response, specs)


    def getRootDestUrl(self, link_url):
        if link_url.startswith('http'):
            return link_url
        return self.BASE_URL + link_url

    async def parseNextPage(self, response: BeautifulSoup):
        next_a = response.select_one(".pagination .next a, .pager .next a, a.next, li.next a")
        if next_a:
            href = next_a.get("href")
            if href:
                return self.getRootDestUrl(href)
        return ""

    def _extract_heim_item(self, a, detail_links: set, base_domain: str):
        from package.api.differential import ListItem
        href = a.get("href")
        if not href:
            return None
        # Prefer lot-level plan_detail pages (have 間取り/面積); property index is a hub.
        if "/plan_detail/" not in href and "/bunjou/property/" not in href and "detail.php" not in href:
            return None
        full_url = urllib.parse.urljoin(base_domain, href)
        parsed = urllib.parse.urlparse(full_url)
        path = parsed.path.rstrip("/")
        normalized = f"{parsed.scheme}://{parsed.netloc}{path}"
        if parsed.query:
            normalized = f"{normalized}?{parsed.query}"
        if normalized in detail_links or normalized.endswith("/bunjou"):
            return None
        # Defer property hubs without plan_detail — smoke expands them.
        detail_links.add(normalized)
        logging.debug(f"[Heim] Match detail link: {normalized}")
        price_val = None
        card = a.find_parent(class_=re.compile(r'item|box|card|cassette|plan', re.I)) or a.parent
        if card:
            p_elem = card.find(class_=re.compile(r'price', re.I)) or card.find(string=re.compile(r'[0-9,.]+\s*万円'))
            if p_elem:
                text = p_elem.get_text(strip=True) if hasattr(p_elem, "get_text") else str(p_elem).strip()
                price_val = converter.parse_price(text)
        return ListItem(url=normalized, price=price_val)

    async def parseRootPage(self, response: BeautifulSoup):
        detail_links = set()
        base_domain = "https://www.tokyo816.jp"

        for a in response.find_all("a"):
            item = self._extract_heim_item(a, detail_links, base_domain)
            if item:
                yield item



    def _get_specs(self, response: BeautifulSoup) -> dict:
        specs = {}
        self._heim_specs_from_b_table(response, specs)
        self._heim_specs_from_table_rows(response, specs)
        self._heim_specs_from_plan_tbl(response, specs)
        self._heim_specs_from_outline_cards(response, specs)
        self._heim_normalize_spec_aliases(specs)
        self._heim_specs_from_dl(response, specs)
        if not specs.get("交通"):
            m = re.search(
                r"[^\s]{1,20}線[^\n]{0,20}駅[^\n]{0,15}徒歩\s*\d+(?:[~～\-]\d+)?\s*分",
                response.get_text(" ", strip=True),
            )
            if m:
                specs["交通"] = m.group(0).strip()
        return specs

    @staticmethod
    def _heim_specs_from_b_table(response: BeautifulSoup, specs: dict) -> None:
        # Legacy: すむハイムのスペック表コンテナ .b_table .tr
        table = response.select_one(".b_table")
        if not table:
            return
        for row in table.select(".tr"):
            th = row.select_one(".th")
            td = row.select_one(".td")
            if th and td:
                specs[th.get_text().strip()] = td.get_text().strip()

    @staticmethod
    def _heim_is_header_only_row(k: str, v: str) -> bool:
        header_keys = ("種別", "区画", "販売価格", "価格", "土地面積", "建物面積", "間取り", "間取")
        header_vals = ("区画", "販売価格", "土地面積", "建物面積", "間取り", "間取", "")
        return k in header_keys and v in header_vals

    def _heim_specs_from_table_rows(self, response: BeautifulSoup, specs: dict) -> None:
        # plan_detail / standard tables (th+td or td+td label/value pairs)
        for tr in response.select("table tr"):
            if self._heim_ingest_th_td_row(tr, specs):
                continue
            self._heim_ingest_cell_pair_row(tr, specs)

    @staticmethod
    def _heim_ingest_th_td_row(tr, specs: dict) -> bool:
        th, td = tr.find("th"), tr.find("td")
        if not (th and td):
            return False
        k = th.get_text(" ", strip=True)
        if k and k not in specs:
            specs[k] = td.get_text(" ", strip=True)
        return True

    def _heim_ingest_cell_pair_row(self, tr, specs: dict) -> None:
        cells = tr.find_all(["th", "td"])
        if len(cells) < 2:
            return
        k = cells[0].get_text(" ", strip=True)
        v = cells[1].get_text(" ", strip=True)
        # Skip header-only rows like 種別|区画|販売価格|...
        if self._heim_is_header_only_row(k, v):
            return
        if k and k not in specs and v:
            specs[k] = v

    _HEIM_LABEL_RE = re.compile(
        r"^(種別|区画|販売価格|価格|土地面積|建物面積|間取り|間取)\s+([^\r\n]{1,200})$"
    )


    def _heim_specs_from_plan_tbl(self, response: BeautifulSoup, specs: dict) -> None:
        # planTblWrap hub tables: each cell is "ラベル 値"
        for tr in response.select("table.planTblWrap tr, .planTblWrap tr"):
            row_specs = {}
            for cell in tr.find_all(["th", "td"]):
                txt = " ".join(cell.get_text(" ", strip=True).split())
                m = self._HEIM_LABEL_RE.match(txt)
                if m:
                    row_specs[m.group(1)] = m.group(2).strip()
            if not row_specs.get("種別"):
                continue
            # Prefer first complete data row
            if "価格" not in specs and "販売価格" not in specs:
                specs.update(row_specs)
            else:
                for k, v in row_specs.items():
                    specs.setdefault(k, v)

    def _heim_specs_from_outline_cards(self, response: BeautifulSoup, specs: dict) -> None:
        # plan_detail outline cards: "価格 6,295 万円" style cells (not classic th/td).
        for cell in response.select(
            ".outline__tbl th, .outline__tbl td, .outline__tbl li, .outline__tbl div, .planDetail *"
        ):
            txt = " ".join(cell.get_text(" ", strip=True).split())
            if len(txt) > 80:
                continue
            m = self._HEIM_LABEL_RE.match(txt)
            if not m:
                continue
            key, val = m.group(1), m.group(2).strip()
            if key and val and key not in specs:
                specs[key] = val

    @staticmethod
    def _heim_normalize_spec_aliases(specs: dict) -> None:
        if "価格" not in specs and specs.get("販売価格"):
            specs["価格"] = specs["販売価格"]
        if "間取り" not in specs and specs.get("間取"):
            specs["間取り"] = specs["間取"]

    @staticmethod
    def _heim_specs_from_dl(response: BeautifulSoup, specs: dict) -> None:
        for dl in response.select("dl"):
            for dt, dd in zip(dl.find_all("dt"), dl.find_all("dd")):
                k = dt.get_text(" ", strip=True)
                if k and k not in specs:
                    specs[k] = dd.get_text(" ", strip=True)


    def _split_address(self, address):
        return super()._split_address(address)

    def _parsePropertyName(self, response: BeautifulSoup, specs=None) -> str:
        title_el = response.select_one("div.title_header > h2, h1, .property__header h1, h2.title")
        if title_el:
            return title_el.get_text().strip()
        specs = specs or self._get_specs(response)
        return specs.get("物件名", "") or specs.get("名称", "") or super()._parsePropertyName(response, specs)

    @staticmethod
    def _heim_price_from_table(response: BeautifulSoup) -> str:
        for tr in response.find_all("tr"):
            row_txt = tr.get_text(" ", strip=True)
            if "販売価格" not in row_txt and "価格" not in row_txt:
                continue
            m_price = re.search(r"(\d[\d,]*(?:\.\d+)?\s*(?:億\s*\d[\d,]*\s*万円|万円))", row_txt)
            if not m_price:
                continue
            cand = m_price.group(1)
            p_val = converter.parse_price(cand)
            if p_val is not None and p_val > 0:
                return cand
        return ""

    def _parsePriceStr(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        spec_price = specs.get("価格", "") or specs.get("販売価格", "") or specs.get("物件価格", "")
        if spec_price:
            return spec_price
        for el in response.select("div.price_box > h5 > span, .price_box .price, .price_box .money, .price"):
            if not self._is_valid_selling_price_element(el):
                continue
            txt = el.get_text().strip()
            if ("万円" in txt or "億" in txt) and len(txt) < 40:
                p_val = converter.parse_price(txt)
                if p_val is not None and p_val > 0:
                    return txt
        return self._heim_price_from_table(response)

    def _parsePrice(self, response: BeautifulSoup, specs=None):
        price_str = self._parsePriceStr(response, specs)
        if price_str:
            p_val = converter.parse_price(price_str)
            if p_val is not None and p_val > 0:
                return p_val
            if any(k in price_str for k in ("未定", "相談", "非公開", "お問合", "お問い合")):
                raise SkipPropertyException(f"Heim price undecided/unavailable: {price_str!r}")
        return 0

    def _heim_address_from_heading(self, response: BeautifulSoup) -> str:
        h1 = response.select_one("h1, div.title_header h2, h2")
        if not h1:
            return ""
        h1t = h1.get_text(" ", strip=True)
        m = re.search(
            r"((?:東京都|神奈川県|埼玉県|千葉県|山梨県)?[^\s\d]{2,20}?[市区町村][^\s\d]{0,20})",
            h1t,
        )
        return m.group(1).strip() if m else ""

    def _heim_address_from_page_text(self, response: BeautifulSoup) -> str:
        full_text = response.get_text()
        match = re.search(
            r'((?:東京都|北海道|(?:京都|大阪)府|[^\s\d<>\(\)（）]{2,3}県)[^\s\d<>\(\)（）]+?[市区町村][^\s\d<>\(\)（）]*)',
            full_text,
        )
        return match.group(1).strip() if match else ""


    def _parseAddress(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        addr_p = response.select_one("p.place, .address")
        if addr_p:
            for a in addr_p.find_all("a"):
                a.decompose()
            return addr_p.get_text().strip()

        addr = specs.get("所在地", "") or specs.get("住所", "") or specs.get("分譲地住所", "")
        if addr or not response:
            return addr
        addr = self._heim_address_from_heading(response)
        if not addr:
            addr = self._heim_address_from_page_text(response)
        return addr

    def _heim_traffic_from_page_text(self, response: BeautifulSoup) -> str:
        full_text = response.get_text()
        patterns = (
            r'([^\n<>\s"\'「」]{2,15}?(?:線|本線|東武|西武|小田急|京王|JR|地下鉄)[^\n<>\s"\'「」]{0,10}?駅[^\n<>\s"\'「」]{0,15}?(?:徒歩|直通|バス)[^\n<>\s"\'「」]{1,10}?\d+分)',
            r'(「?[^\n<>\s"\'「」]{2,10}?駅」?[^\n<>\s"\'「」]{0,15}?(?:徒歩|直通|バス)[^\n<>\s"\'「」]{1,10}?\d+分)',
            r'(「?[^\n<>\s"\'「」]{2,10}?駅」?)',
        )
        for pat in patterns:
            match = re.search(pat, full_text)
            if match:
                return match.group(1).strip()
        return ""

    def _parseTransport1(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        traffic_str = specs.get("交通", "") or specs.get("アクセス", "")
        if traffic_str or not response:
            return traffic_str
        return self._heim_traffic_from_page_text(response)

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        item = super()._parsePropertyDetailPage(item, response)
        specs = self._get_specs(response)
        
        item.propertyName = self._parsePropertyName(response, specs)
        item.priceStr = self._parsePriceStr(response, specs)
        item.price = self._parsePrice(response, specs)
        item.address = self._parseAddress(response, specs)

        if item.address:
            item.address1, item.address2, item.address3 = self._split_address(item.address)

        traffic_str = self._parseTransport1(response, specs)
        if traffic_str:
            traffic_lines = re.split(r'\s{2,}', traffic_str)
            if len(traffic_lines) <= 1:
                traffic_lines = traffic_str.split(" ")
            self._populateTraffic(item, [t.strip() for t in traffic_lines if t.strip()])

    def _parseBiko(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("備考", "")

    def _parseGenkyo(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("現況", "")

    def _parseTochikenri(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("土地権利", "")

    def _parseTorihiki(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("取引態様", "")

    def _parseHikiwatashi(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("引渡時期", "") or specs.get("引渡時期/現況", "")

    @staticmethod
    def _raise_if_listing_ended(response: BeautifulSoup, page_url: str) -> None:
        if not response:
            return
        meta_refresh = response.find("meta", attrs={"http-equiv": re.compile(r"^refresh$", re.IGNORECASE)})
        if not meta_refresh:
            return
        content = str(meta_refresh.get("content") or "")
        match = re.search(r"url\s*=\s*['\"]?([^'\"\s;]+)", content, re.IGNORECASE)
        if not match:
            return
        target_norm = match.group(1).strip().lower().rstrip("/")
        body_text = response.body.get_text(" ", strip=True) if response.body else response.get_text(" ", strip=True)
        bunjou_suffix = "/" + "bunjou"
        if not body_text and (
            target_norm in ("", "/index.html")
            or target_norm.endswith(bunjou_suffix)
        ):
            raise ListingEndedException(
                f"Heim listing ended (meta-refresh to {target_norm or '/'}): {page_url}"
            )

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        self._raise_if_listing_ended(response, getattr(item, "pageUrl", ""))
        item = super()._parsePropertyDetailPage(item, response)
        specs = self._get_specs(response)
        
        item.propertyName = self._parsePropertyName(response, specs)
        item.priceStr = self._parsePriceStr(response, specs)
        item.price = self._parsePrice(response, specs)
        item.address = self._parseAddress(response, specs)

        if item.address:
            item.address1, item.address2, item.address3 = self._split_address(item.address)

        traffic_str = self._parseTransport1(response, specs)
        if traffic_str:
            traffic_lines = re.split(r'\s{2,}', traffic_str)
            if len(traffic_lines) <= 1:
                traffic_lines = traffic_str.split(" ")
            self._populateTraffic(item, [t.strip() for t in traffic_lines if t.strip()])

        item.biko = self._parseBiko(response, specs)
        item.genkyo = self._parseGenkyo(response, specs)
        item.tochikenri = self._parseTochikenri(response, specs)
        item.torihiki = self._parseTorihiki(response, specs)
        item.hikiwatashi = self._parseHikiwatashi(response, specs)

        return item

    def _parseImageUrls(self, response: BeautifulSoup, page_url: str = "") -> list[dict[str, str]]:
        """物件詳細 HTML から画像 URL 候補配列を抽出する。"""
        return self._extract_default_image_urls(response, page_url)


class HeimMansionParser(HeimParser, MansionParserBase):
    def _parseRights(self, response, specs=None):
        return super()._parseRights(response, specs)

    def _parseYoutoChiiki(self, response, specs=None):
        return super()._parseYoutoChiiki(response, specs)

    def _parseCurrentStatus(self, response, specs=None):
        return super()._parseCurrentStatus(response, specs)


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
        return HeimMansion()

    def _parseMadori(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("間取り", "") or specs.get("間取", "")

    def _parseSenyuMensekiStr(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("専有面積", "") or specs.get("建物面積", "")

    def _parseSenyuMenseki(self, response: BeautifulSoup, specs=None):
        val_str = self._parseSenyuMensekiStr(response, specs)
        return converter.parse_menseki(val_str) if val_str else None

    def _parseKaisuStr(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("階建/所在階", "") or specs.get("階数", "")

    def _parseChikunengetsuStr(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("築年月", "") or specs.get("完成年月", "") or specs.get("完成時期", "")

    def _parseChikunengetsu(self, response: BeautifulSoup, specs=None):
        val_str = self._parseChikunengetsuStr(response, specs)
        return converter.parse_chikunengetsu(val_str) if val_str else None

    def _parseBalconyMensekiStr(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("バルコニー面積", "")

    def _parseBalconyMenseki(self, response: BeautifulSoup, specs=None):
        val_str = self._parseBalconyMensekiStr(response, specs)
        return converter.parse_menseki(val_str) if val_str else None

    def _parseSoukosuStr(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("総戸数", "")


    def _parseKanrihiStr(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("管理費", "")

    def _parseKanrihi(self, response: BeautifulSoup, specs=None):
        val_str = self._parseKanrihiStr(response, specs)
        return converter.parse_rent(val_str) if val_str else None

    def _parseSyuzenTsumitateStr(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("修繕積立金", "")

    def _parseSyuzenTsumitate(self, response: BeautifulSoup, specs=None):
        val_str = self._parseSyuzenTsumitateStr(response, specs)
        return converter.parse_rent(val_str) if val_str else None

    def _parseKouzou(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("建物構造", "") or specs.get("構造", "")

    def _parseKanriKeitai(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("管理形態", "")

    def _parseKanriKaisya(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("管理会社", "")

    def _parseSaikou(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("主要採光面", "") or specs.get("向き", "")

    def _parseSaikouKadobeya(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("角部屋", "")

    def _heim_apply_tatemono_as_senyu(self, item, specs: dict) -> None:
        # 建売 pages publish 建物面積 instead of 専有面積
        if item.senyuMenseki:
            return
        tatemono_str = specs.get("建物面積", "")
        if not tatemono_str:
            return
        item.senyuMensekiStr = tatemono_str
        item.senyuMenseki = converter.parse_menseki(tatemono_str)

    def _heim_parse_floor_types(self, item) -> None:
        if not item.kaisuStr:
            return
        m = re.search(r'(\d{1,5})階部分', item.kaisuStr)
        if m:
            item.floorType_kai = int(m.group(1))
        m = re.search(r'地上(\d{1,5})階', item.kaisuStr)
        if m:
            item.floorType_chijo = int(m.group(1))
        m = re.search(r'地下(\d{1,5})階', item.kaisuStr)
        if m:
            item.floorType_chika = int(m.group(1))

    def _heim_require_senyu_and_madori(self, item) -> None:
        if not getattr(item, "senyuMenseki", None) or not str(
            getattr(item, "madori", "") or ""
        ).strip():
            raise SkipPropertyException(
                "Heim mansion/建売 plan missing senyuMenseki/madori"
            )

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        specs = self._get_specs(response)
        shubetsu = str(specs.get("種別", "") or specs.get("物件種別", "") or "")
        # tokyo816 inventory is 建売/土地 only (no condominiums). Use 建売 as the
        # mansion-job candidate and map 建物面積 → 専有面積; skip pure 土地 lots.
        if shubetsu and "土地" in shubetsu and "建売" not in shubetsu:
            raise SkipPropertyException(f"Non-mansion Heim land lot skipped: {shubetsu}")
        item = super()._parsePropertyDetailPage(item, response)
        specs = self._get_specs(response)

        item.madori = self._parseMadori(response, specs)
        item.senyuMensekiStr = self._parseSenyuMensekiStr(response, specs)
        item.senyuMenseki = self._parseSenyuMenseki(response, specs)
        self._heim_apply_tatemono_as_senyu(item, specs)
        item.kaisuStr = self._parseKaisuStr(response, specs)
        self._heim_parse_floor_types(item)

        item.chikunengetsuStr = self._parseChikunengetsuStr(response, specs)
        item.chikunengetsu = self._parseChikunengetsu(response, specs)
        item.balconyMensekiStr = self._parseBalconyMensekiStr(response, specs)
        item.balconyMenseki = self._parseBalconyMenseki(response, specs)
        item.soukosuStr = self._parseSoukosuStr(response, specs)
        item.soukosu = self._parseSouKosu(response, specs)

        item.kanrihiStr = self._parseKanrihiStr(response, specs)
        item.kanrihi = self._parseKanrihi(response, specs)
        item.syuzenTsumitateStr = self._parseSyuzenTsumitateStr(response, specs)
        item.syuzenTsumitate = self._parseSyuzenTsumitate(response, specs)

        item.kouzou = self._parseKouzou(response, specs)
        item.kanriKeitai = self._parseKanriKeitai(response, specs)
        item.kanriKaisya = self._parseKanriKaisya(response, specs)

        item.saikou = self._parseSaikou(response, specs)
        item.saikouMuki = item.saikou
        item.saikouMukiStr = item.saikou
        item.saikouKadobeya = self._parseSaikouKadobeya(response, specs)
        item.kadobeya = item.saikouKadobeya
        self._heim_require_senyu_and_madori(item)

        return item

class HeimKodateParser(HeimParser, KodateParserBase):
    def _parseCurrentStatus(self, response, specs=None):
        return super()._parseCurrentStatus(response, specs)


    def _parseRights(self, response, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("権利", "") or specs.get("土地権利", "") or super()._parseRights(response, specs)

    property_type = 'kodate'

    def createEntity(self):
        return HeimKodate()

    def _parseMadori(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("間取り", "") or specs.get("間取", "")

    def _parseTochiMensekiStr(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        val = specs.get("土地面積", "")
        if val:
            return val
        for tr in response.find_all("tr"):
            row_txt = tr.get_text(" ", strip=True)
            if "土地面積" in row_txt:
                m_area = re.search(r"土地面積\s*([\d,\.]+\s*(?:m\s*2|㎡))", row_txt, re.I)
                if m_area:
                    return m_area.group(1).replace(" ", "")
        return ""

    def _parseTochiMenseki(self, response: BeautifulSoup, specs=None):
        val_str = self._parseTochiMensekiStr(response, specs)
        return converter.parse_menseki(val_str) if val_str else None

    def _parseTatemonoMensekiStr(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("建物面積", "") or specs.get("延床面積", "")

    def _parseTatemonoMenseki(self, response: BeautifulSoup, specs=None):
        val_str = self._parseTatemonoMensekiStr(response, specs)
        return converter.parse_menseki(val_str) if val_str else None

    def _parseChikunengetsuStr(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("築年月", "") or specs.get("完成年月", "") or specs.get("完成時期", "")

    def _parseChikunengetsu(self, response: BeautifulSoup, specs=None):
        val_str = self._parseChikunengetsuStr(response, specs)
        return converter.parse_chikunengetsu(val_str) if val_str else None

    def _parseKouzou(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("建物構造", "") or specs.get("構造", "")

    def _parseKaisuStr(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("階数", "")

    def _parseKaisu(self, response: BeautifulSoup, specs=None):
        val_str = self._parseKaisuStr(response, specs)
        return converter.parse_numeric(val_str) if val_str else None

    def _parseKenpeiStr(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("建ぺい率", "")

    def _parseKenpei(self, response: BeautifulSoup, specs=None):
        val_str = self._parseKenpeiStr(response, specs)
        return converter.parse_ratio(val_str) if val_str else None

    def _parseYousekiStr(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("容積率", "")

    def _parseYouseki(self, response: BeautifulSoup, specs=None):
        val_str = self._parseYousekiStr(response, specs)
        return converter.parse_ratio(val_str) if val_str else None

    def _parseYoutoChiiki(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("用途地域", "")

    def _parseSetsudou(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("接道状況", "")

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        specs = self._get_specs(response)
        shubetsu = str(specs.get("種別", "") or "")
        if shubetsu and "土地" in shubetsu and "建売" not in shubetsu:
            raise IncompatiblePropertyTypeException(f"Non-kodate Heim land lot skipped: {shubetsu}")
        item = super()._parsePropertyDetailPage(item, response)
        specs = self._get_specs(response)

        item.madori = self._parseMadori(response, specs)
        item.tochiMensekiStr = self._parseTochiMensekiStr(response, specs)
        item.tochiMenseki = self._parseTochiMenseki(response, specs)
        item.tatemonoMensekiStr = self._parseTatemonoMensekiStr(response, specs)
        item.tatemonoMenseki = self._parseTatemonoMenseki(response, specs)

        item.chikunengetsuStr = self._parseChikunengetsuStr(response, specs)
        item.chikunengetsu = self._parseChikunengetsu(response, specs)
        item.kouzou = self._parseKouzou(response, specs)
        item.kaisuStr = self._parseKaisuStr(response, specs)
        item.kaisu = self._parseKaisu(response, specs)

        item.kenpeiStr = self._parseKenpeiStr(response, specs)
        item.kenpei = self._parseKenpei(response, specs)
        item.yousekiStr = self._parseYousekiStr(response, specs)
        item.youseki = self._parseYouseki(response, specs)

        item.youtoChiiki = self._parseYoutoChiiki(response, specs)
        item.setsudou = self._parseSetsudou(response, specs)
        # Incomplete plan lots omit 建物面積/間取り — skip to next candidate.
        if not getattr(item, "tatemonoMenseki", None) or not str(
            getattr(item, "madori", "") or ""
        ).strip():
            raise IncompatiblePropertyTypeException(
                "Heim kodate plan missing tatemonoMenseki/madori"
            )

        return item

class HeimTochiParser(HeimParser, TochiParserBase):
    def _parseMaguchi(self, response, specs=None):
        return super()._parseMaguchi(response, specs)

    def _parseCurrentStatus(self, response, specs=None):
        return super()._parseCurrentStatus(response, specs)


    def _parseRights(self, response, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("権利", "") or specs.get("土地権利", "") or super()._parseRights(response, specs)

    property_type = 'tochi'

    def createEntity(self):
        return HeimTochi()

    def _parseTochiMensekiStr(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        val = specs.get("土地面積", "")
        if val:
            return val
        for tr in response.find_all("tr"):
            row_txt = tr.get_text(" ", strip=True)
            if "土地面積" in row_txt:
                m_area = re.search(r"土地面積\s*([\d,\.]+\s*(?:m\s*2|㎡))", row_txt, re.I)
                if m_area:
                    return m_area.group(1).replace(" ", "")
        return ""

    def _parseTochiMenseki(self, response: BeautifulSoup, specs=None):
        val_str = self._parseTochiMensekiStr(response, specs)
        return converter.parse_menseki(val_str) if val_str else None

    def _parseKenchikuJoken(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("建築条件", "")

    def _parseChimoku(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("地目", "")

    def _parseKenpeiStr(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("建ぺい率", "")

    def _parseKenpei(self, response: BeautifulSoup, specs=None):
        val_str = self._parseKenpeiStr(response, specs)
        return converter.parse_ratio(val_str) if val_str else None

    def _parseYousekiStr(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("容積率", "")

    def _parseYouseki(self, response: BeautifulSoup, specs=None):
        val_str = self._parseYousekiStr(response, specs)
        return converter.parse_ratio(val_str) if val_str else None

    def _parseYoutoChiiki(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("用途地域", "")

    def _parseSetsudou(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        return specs.get("接道状況", "")

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        specs = self._get_specs(response)
        shubetsu = str(specs.get("種別", "") or "")
        # Pure house lots without land area belong to kodate; land-bearing 建売
        # plans are valid tochi inventory on tokyo816 (建築条件付き土地相当).
        if (
            shubetsu
            and "建売" in shubetsu
            and "土地" not in shubetsu
            and not (specs.get("土地面積") or specs.get("敷地面積"))
        ):
            raise IncompatiblePropertyTypeException(f"Non-tochi Heim house lot skipped: {shubetsu}")
        item = super()._parsePropertyDetailPage(item, response)
        specs = self._get_specs(response)

        item.tochiMensekiStr = self._parseTochiMensekiStr(response, specs)
        item.tochiMenseki = self._parseTochiMenseki(response, specs)
        if (not item.price or item.price <= 0) or (not item.tochiMenseki or item.tochiMenseki <= 0):
            body_text = response.get_text(" ", strip=True)
            if any(marker in body_text for marker in ("予告広告", "本広告時に公開")):
                raise SkipPropertyException(
                    f"Heim tochi 予告広告 (pre-announcement) listing skipped (price={item.price}, tochiMenseki={item.tochiMenseki})",
                    permanent=True,
                )
        item.kenchikuJoken = self._parseKenchikuJoken(response, specs)
        item.chimoku = self._parseChimoku(response, specs)
        
        item.kenpeiStr = self._parseKenpeiStr(response, specs)
        item.kenpei = self._parseKenpei(response, specs)
        item.yousekiStr = self._parseYousekiStr(response, specs)
        item.youseki = self._parseYouseki(response, specs)

        item.youtoChiiki = self._parseYoutoChiiki(response, specs)
        item.setsudou = self._parseSetsudou(response, specs)

        if (not item.price or item.tochiMenseki is None) and "予告広告" in response.get_text(" ", strip=True):
            raise SkipPropertyException(
                "Heim pre-announcement (予告広告) property without price/land area skipped"
            )

        return item