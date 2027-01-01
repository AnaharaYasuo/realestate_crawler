import asyncio
from decimal import Decimal
# -*- coding: utf-8 -*-
import re
import logging
import urllib.parse
from bs4 import BeautifulSoup

import json
from package.utils.http_client import async_fetch_html_or_data
from package.models.rearie import RearieMansion, RearieKodate, RearieTochi
from package.parser.baseParser import KodateParserBase, ListItem, MansionParserBase, ParserBase, TochiParserBase, ListingEndedException
from package.utils import converter
from package.utils.selector_loader import SelectorLoader

def _first_spec(specs: dict, *keys: str) -> str:
    for k in keys:
        v = specs.get(k)
        if v:
            return v
    return ""


class RearieParser(ParserBase):

    def _parseCurrentStatus(self, response, specs=None):
        specs = specs or self._get_specs(response)
        return specs.get("現況", "") or specs.get("現況状況", "")

    def _parseRights(self, response, specs=None):
        specs = specs or self._get_specs(response)
        return specs.get("権利", "") or specs.get("土地権利", "")

    def _parsePropertyName(self, response, specs=None):
        return super()._parsePropertyName(response, specs)

    def _parseTransport1(self, response, specs=None):
        return super()._parseTransport1(response, specs)

    def _parsePriceStr(self, response, specs=None):
        return super()._parsePriceStr(response, specs)

    BASE_URL = 'https://homes.panasonic.com'
    REPROS_API_DOMAIN = "phfudousan.repros.jp"
    ALLOWED_DOMAINS: tuple[str, ...] = ("homes.panasonic.com", REPROS_API_DOMAIN)
    DETAIL_HTML_FILENAME = "detail.html"
    property_type = ""

    def __init__(self, params=None):
        self.selectors = SelectorLoader.load('rearie', self.property_type)

    def getCharset(self):
        return "utf-8"

    def _parsePrice(self, response: BeautifulSoup, specs=None):
        return super()._parsePrice(response, specs)

    def _parseAddress(self, response: BeautifulSoup, specs=None):
        return super()._parseAddress(response, specs)


    def getRootDestUrl(self, link_url):
        if link_url.startswith('http'):
            url = link_url
        elif link_url.startswith('/'):
            url = self.BASE_URL + link_url
        else:
            url = self.BASE_URL + "/rearie/" + link_url
            
        parsed = urllib.parse.urlparse(url)
        params = urllib.parse.parse_qsl(parsed.query)
        seen = set()
        clean_params = []
        for k, v in params:
            if k not in seen:
                clean_params.append((k, v))
                seen.add(k)
        query = urllib.parse.urlencode(clean_params)
        return urllib.parse.urlunparse((parsed.scheme, parsed.netloc, parsed.path, parsed.params, query, parsed.fragment))

    BASE_API_URL = f"https://{REPROS_API_DOMAIN}"
    REPROS_KEY = "32df8d8a-58fb-5d59-ab6a-6e6c09239add"
    REPROS_HEADERS = {
        'Accept': 'application/json, text/javascript, */*; q=0.01',
        'Origin': 'https://homes.panasonic.com',
        'Referer': 'https://homes.panasonic.com/',
        'x-Requested-With': 'XMLHttpRequest',
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36',
    }

    def _get_api_paths(self):
        type_map = {
            'mansion': ('kubunList', 'kubunDetail', 'mansion'),
            'tochi': ('tochiList', 'tochiDetail', 'land'),
            'kodate': ('kodateList', 'kodateDetail', 'house'),
        }
        return type_map.get(self.property_type, ('kubunList', 'kubunDetail', 'mansion'))

    async def _fetch_repros_json(self, session, url: str) -> dict:
        last_exc = None
        for attempt in range(3):
            try:
                body = await async_fetch_html_or_data(session, url, headers=self.REPROS_HEADERS)
                parsed = json.loads(body.decode("utf-8")) if body else None
                if isinstance(parsed, dict) and parsed:
                    return parsed
            except Exception as exc:
                last_exc = exc
            if attempt < 2:
                await asyncio.sleep(1.5 * (attempt + 1))
        if last_exc is not None:
            logging.warning("[Rearie] Repros API fetch failed after retries for %s: %s", url, last_exc)
        return {}

    async def getResponseBs(self, session, url, charset=None) -> BeautifulSoup:
        if self.REPROS_API_DOMAIN in url:
            data = await self._fetch_repros_json(session, url)
            soup = BeautifulSoup("<html><body></body></html>", "html.parser")
            soup._json_data = data.get("data", data)
            return soup
        return await super().getResponseBs(session, url, charset)

    async def parseNextPageJson(self, json_data: dict) -> str:
        await asyncio.sleep(0)
        if "list" in json_data and not json_data["list"]:
            return ""
        page = json_data.get("page", 1)
        max_page = json_data.get("maxPage", 1)
        if page < max_page:
            list_endpoint, _, _ = self._get_api_paths()
            return f"{self.BASE_API_URL}/api/v2/{list_endpoint}/?key={self.REPROS_KEY}&page={page + 1}"
        return ""

    async def parseNextPage(self, response: BeautifulSoup):
        if hasattr(response, "_json_data"):
            return await self.parseNextPageJson(response._json_data)
        # ページネーションの「次へ」リンクを探す
        next_a = response.select_one("a.pager__item-next")
        if next_a:
            href = next_a.get("href")
            if href and "page=" in href:
                style = next_a.get("style", "")
                if "display: none" not in style:
                    return self.getRootDestUrl(href)
        return ""

    async def parseRootPageJson(self, json_data: dict):
        items = json_data.get("list", [])
        _, detail_endpoint, _ = self._get_api_paths()
        for item in items:
            p_id = item.get("id")
            if p_id:
                raw_price = item.get("price")
                price_val = None
                if raw_price is not None:
                    try:
                        price_val = int(raw_price) * 10000
                    except (ValueError, TypeError):
                        price_val = None
                detail_url = f"{self.BASE_API_URL}/api/v1/{detail_endpoint}/?id={p_id}&key={self.REPROS_KEY}"
                yield ListItem(url=detail_url, price=price_val)

    async def parseRootPage(self, response: BeautifulSoup):
        json_data = getattr(response, "_json_data", None)
        if json_data is not None:
            async for u in self.parseRootPageJson(json_data):
                yield u
            return

        detail_links = set()
        type_map = {
            'mansion': 'mansion',
            'tochi': 'land',
            'kodate': 'house'
        }
        target_path = type_map.get(self.property_type, 'mansion')
        base_search_url = f"https://homes.panasonic.com/rearie/buy/property/{target_path}/list.html"
        
        for a in response.find_all("a"):
            href = a.get("href")
            if href and self.DETAIL_HTML_FILENAME in href and "id=" in href and target_path in href:
                full_url = urllib.parse.urljoin(base_search_url, href)
                parsed = urllib.parse.urlparse(full_url)
                normalized = f"{parsed.scheme}://{parsed.netloc}{parsed.path}?{parsed.query}"
                if normalized not in detail_links:
                    detail_links.add(normalized)
                    logging.debug(f"[Rearie] Match detail link: {normalized}")
                    price = self._extract_card_price(a)
                    yield ListItem(url=normalized, price=price)

    def _parse_json_price(self, item, data: dict):
        price_num = data.get("price")
        if price_num:
            try:
                p_int = int(price_num)
                item.price = p_int * 10000
                item.priceStr = f"{p_int:,}万円"
            except Exception:
                item.priceStr = str(price_num)
                item.price = converter.parse_price(item.priceStr)

    def _parse_mansion_json_fields(self, item, data: dict):
        tate_menseki = data.get("tateMenseki")
        if tate_menseki:
            item.senyuMenseki = converter.parse_menseki(tate_menseki)
            item.senyuMensekiStr = str(tate_menseki)
        baru = data.get("baruMenseki")
        if baru:
            item.balconyMenseki = converter.parse_menseki(baru)
            item.balconyMensekiStr = str(baru)
        kai = data.get("kai")
        if kai is not None and re.fullmatch(r"-?\d+", str(kai).strip()):
            item.floorType_kai = int(str(kai).strip())
        kaidate = data.get("kaidate")
        if kaidate and str(kaidate).isdigit():
            item.floorType_chijo = int(kaidate)
        kosuu = data.get("kosuu")
        if kosuu and str(kosuu).isdigit():
            item.soukosu = int(kosuu)
            item.soukosuStr = str(kosuu)
        kanrihi = data.get("kanrihi")
        if kanrihi:
            item.kanrihi = converter.parse_yen(kanrihi)
            item.kanrihiStr = str(kanrihi)
        tumikin = data.get("tumikin")
        if tumikin:
            item.syuzenTsumitate = converter.parse_yen(tumikin)
            item.syuzenTsumitateStr = str(tumikin)

    def _parse_kodate_json_fields(self, item, data: dict):
        tate_menseki = data.get("tateMenseki")
        if tate_menseki:
            item.tatemonoMenseki = converter.parse_menseki(tate_menseki)
            item.tatemonoMensekiStr = str(tate_menseki)
        tochi_m = data.get("tochiMenseki")
        if tochi_m:
            item.tochiMenseki = converter.parse_menseki(tochi_m)
            item.tochiMensekiStr = str(tochi_m)
        kenpei = data.get("kenpei")
        if kenpei:
            item.kenpei = converter.parse_ratio(kenpei)
            item.kenpeiStr = str(kenpei)
        youseki = data.get("youseki")
        if youseki:
            item.youseki = converter.parse_ratio(youseki)
            item.yousekiStr = str(youseki)
        item.youtoChiiki = data.get("chiiki") or ""
        item.setsudou = data.get("setudou") or ""

    def _parse_tochi_json_fields(self, item, data: dict):
        tochi_m = data.get("tochiMenseki")
        if tochi_m:
            item.tochiMenseki = converter.parse_menseki(tochi_m)
            item.tochiMensekiStr = str(tochi_m)
        item.kenchikuJoken = data.get("jyouken") or ""
        item.chimoku = data.get("chimoku") or ""
        kenpei = data.get("kenpei")
        if kenpei:
            item.kenpei = converter.parse_ratio(kenpei)
            item.kenpeiStr = str(kenpei)
        youseki = data.get("youseki")
        if youseki:
            item.youseki = converter.parse_ratio(youseki)
            item.yousekiStr = str(youseki)
        item.youtoChiiki = data.get("chiiki") or ""
        item.setsudou = data.get("setudou") or ""

    def _parse_json_property_type_fields(self, item, data: dict):
        if self.property_type == "mansion":
            self._parse_mansion_json_fields(item, data)
        elif self.property_type == "kodate":
            self._parse_kodate_json_fields(item, data)
        elif self.property_type == "tochi":
            self._parse_tochi_json_fields(item, data)

    def _resolve_fallback_property_name(self, address: str) -> str:
        if not address:
            return ""
        type_label_map = {
            "mansion": "中古マンション",
            "kodate": "一戸建て",
            "tochi": "土地",
        }
        return f"{address} {type_label_map.get(self.property_type, '物件')}"

    def _parse_json_traffic(self, item, moyori):
        if not moyori:
            return
        lines = moyori if isinstance(moyori, list) else list(moyori.values())
        self._populateTraffic(item, [str(t) for t in lines])

    def _parsePropertyDetailJson(self, item, data: dict):
        item.propertyName = (data.get("propName") or "").strip()
        self._parse_json_price(item, data)

        item.address = data.get("address") or ""
        if not item.propertyName:
            item.propertyName = self._resolve_fallback_property_name(item.address)
        if item.address:
            item.address1, item.address2, item.address3 = self._split_address(item.address)

        self._parse_json_property_type_fields(item, data)

        item.tochikenri = data.get("tochiKenri") or ""
        item.genkyo = data.get("genkyou") or ""
        item.torihiki = data.get("torihiki") or ""
        item.hikiwatashi = data.get("hikiwata") or ""
        item.kouzou = data.get("kouzou") or ""
        chiku = data.get("chiku")
        if chiku:
            item.chikunengetsu = converter.parse_chikunengetsu(chiku)
            item.chikunengetsuStr = str(chiku)
        item.madori = data.get("madori") or ""
        self._parse_json_traffic(item, data.get("moyori"))
        item.biko = data.get("point") or ""

        _, _, type_path = self._get_api_paths()
        p_id = data.get("id")
        if p_id:
            item.pageUrl = f"https://homes.panasonic.com/rearie/buy/property/{type_path}/detail.html?id={p_id}"
        return item

    def _resolve_api_detail_url(self, url: str) -> str | None:
        if "phfudousan.repros.jp" in url:
            return url
        if "homes.panasonic.com/rearie/" in url and self.DETAIL_HTML_FILENAME in url:
            parsed = urllib.parse.urlparse(url)
            qs = urllib.parse.parse_qs(parsed.query)
            pid_list = qs.get("id")
            if pid_list and pid_list[0].isdigit():
                _, detail_endpoint, _ = self._get_api_paths()
                return f"{self.BASE_API_URL}/api/v1/{detail_endpoint}/?id={pid_list[0]}&key={self.REPROS_KEY}"
        return None

    async def parsePropertyDetailPage(self, session, url):
        api_url = self._resolve_api_detail_url(url)
        if api_url:
            item = self.createEntity()
            item.pageUrl = url
            body = await async_fetch_html_or_data(session, api_url, headers=self.REPROS_HEADERS)
            if not body:
                raise RuntimeError(f"Failed to fetch Rearie API {api_url}: empty body")
            decoded = body.decode("utf-8", errors="replace").strip()
            try:
                res_json = json.loads(decoded)
            except json.JSONDecodeError as exc:
                lower_head = decoded[:256].lower()
                if lower_head.startswith("<!doctype html") or "<html" in lower_head:
                    raise ListingEndedException(
                        f"Rearie API returned HTML error page (listing ended/404): {api_url}"
                    ) from exc
                raise
            data = res_json.get("data", res_json)
            if not data or not isinstance(data, dict):
                raise ListingEndedException(f"Rearie API returned empty data: {api_url}")
            item = self._parsePropertyDetailJson(item, data)
            item = self.clean_parsed_item(item)
            self.validate_required_fields(item)
            return item
        item = await super().parsePropertyDetailPage(session, url)
        if item is not None and (not item.pageUrl or self.DETAIL_HTML_FILENAME in url):
            item.pageUrl = url
        return item

    def _get_specs(self, response: BeautifulSoup) -> dict:
        specs = super()._get_specs(response)
        for dl in response.select("dl.table-view"):
            dts = dl.find_all("dt")
            for dt in dts:
                dd = dt.find_next_sibling("dd")
                if dt and dd:
                    key = dt.get_text().strip().replace("\n", "").replace(" ", "")
                    val = dd.get_text().strip()
                    specs[key] = val
        return specs

    def _split_address(self, address):
        return super()._split_address(address)

    def _check_rearie_listing_ended(self, response: BeautifulSoup, specs: dict) -> str:
        title_text = response.title.get_text().strip() if response.title else ""
        body_text = response.body.get_text() if response.body else ""
        all_text = f"{title_text} {body_text}"
        ended_markers = (
            "掲載を終了しました",
            "掲載を終了いたしました",
            "掲載終了しました",
            "お探しの物件は見つかりませんでした",
            "お探しのページは見つかりませんでした",
            "ご指定のページは見つかりませんでした",
            "該当する物件がありません",
            "指定された物件は掲載を終了",
            "掲載終了物件",
            "- パナソニック ホームズ株式会社",
        )
        if any(msg in all_text for msg in ended_markers) or response.select_one(".mod-message-end, .not-found"):
            raise ListingEndedException("Rearie listing ended")
        h1_text = getattr(response.h1, "text", "").strip()
        spec_check_text = f"{h1_text} {specs.get('価格', '')} {specs.get('所在地', '')}"
        if "{{ prop." in spec_check_text or "{{prop." in spec_check_text or "{{" in h1_text:
            raise ListingEndedException("Rearie unresolved Vue template (listing unavailable)")
        if not h1_text and not specs.get("価格"):
            raise ListingEndedException("Rearie listing ended or redirected to top page")
        return h1_text

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        # 物件スペック表の取得および掲載終了・トップページリダイレクトの早期検知
        specs = self._get_specs(response)
        h1_text = self._check_rearie_listing_ended(response, specs)

        item = super()._parsePropertyDetailPage(item, response)
        
        # タイトル/物件名
        if h1_text:
            # 複数行ある場合は最初の行を物件名にする
            item.propertyName = h1_text.split("\n")[0].strip()
            
        # 価格
        price_val = specs.get("価格", "")
        if price_val:
            item.priceStr = price_val
            item.price = converter.parse_price(item.priceStr)

        # 所在地
        addr_val = specs.get("所在地", "")
        if addr_val:
            # 「周辺地図を閉じる」などの不要文字を除去
            item.address = addr_val.replace("周辺地図を閉じる", "").strip()
            item.address1, item.address2, item.address3 = self._split_address(item.address)

        # 交通
        traffic_str = specs.get("アクセス", "")
        if traffic_str:
            traffic_lines = re.split(r'\s{2,}', traffic_str)
            if len(traffic_lines) <= 1:
                traffic_lines = traffic_str.split("\n")
            self._populateTraffic(item, [t.strip() for t in traffic_lines if t.strip()])

        item.biko = specs.get("備考", "")
        item.genkyo = self._parseCurrentStatus(response, specs)
        item.tochikenri = self._parseRights(response, specs)
        item.torihiki = specs.get("取引態様", "")
        item.hikiwatashi = specs.get("引渡時期", "") or specs.get("引渡", "")

        return item

    def _parseImageUrls(self, response: BeautifulSoup, page_url: str = "") -> list[dict[str, str]]:
        """物件詳細 HTML から画像 URL 候補配列を抽出する。"""
        return self._extract_default_image_urls(response, page_url)

class RearieMansionParser(RearieParser, MansionParserBase):
    def _parsePriceStr(self, response, specs=None):
        return super()._parsePriceStr(response, specs)

    def _parseRights(self, response, specs=None):
        return super()._parseRights(response, specs)

    def _parseHikiwatashi(self, response, specs=None):
        return super()._parseHikiwatashi(response, specs)

    def _parseTransport1(self, response, specs=None):
        return super()._parseTransport1(response, specs)

    def _parseGenkyo(self, response, specs=None):
        return super()._parseGenkyo(response, specs)

    def _parsePropertyName(self, response, specs=None):
        return super()._parsePropertyName(response, specs)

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

    def createEntity(self):
        return RearieMansion()

    def _parse_floors(self, item, specs):
        item.kaisuStr = _first_spec(specs, "階/階建", "階数")
        if item.kaisuStr:
            m = re.search(r'(\d{1,5})階', item.kaisuStr)
            if m:
                item.floorType_kai = int(m.group(1))
            m = re.search(r'地上(\d{1,5})階', item.kaisuStr)
            if m:
                item.floorType_chijo = int(m.group(1))
            m = re.search(r'地下(\d{1,5})階', item.kaisuStr)
            if m:
                item.floorType_chika = int(m.group(1))

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        item = super()._parsePropertyDetailPage(item, response)
        specs = self._get_specs(response)

        item.madori = self._parseMadori(response, specs)
        
        item.senyuMensekiStr = specs.get("専有面積", "")
        if item.senyuMensekiStr:
            item.senyuMenseki = converter.parse_menseki(item.senyuMensekiStr)
        pname = str(getattr(item, "propertyName", "") or "").strip()
        is_empty_or_default = (not pname) or pname.startswith("- パナソニック ホームズ")
        if is_empty_or_default and not getattr(item, "price", None) and not getattr(item, "senyuMenseki", None):
            from package.parser.baseParser import SkipPropertyException
            raise SkipPropertyException("RearieMansion: Listing ended or empty detail page.")

        self._parse_floors(item, specs)

        # 築年月
        item.chikunengetsuStr = specs.get("築年月", "")
        if item.chikunengetsuStr:
            item.chikunengetsu = converter.parse_chikunengetsu(item.chikunengetsuStr)

        item.balconyMensekiStr = _first_spec(specs, "バルコニー", "バルコニー面積")
        if item.balconyMensekiStr:
            item.balconyMenseki = converter.parse_menseki(item.balconyMensekiStr)

        # 総戸数
        item.soukosuStr = specs.get("総戸数", "")
        if item.soukosuStr:
            item.soukosu = converter.parse_numeric(item.soukosuStr)

        item.kanrihiStr = _first_spec(specs, "管理費等", "管理費")
        if item.kanrihiStr:
            item.kanrihi = converter.parse_rent(item.kanrihiStr)

        item.syuzenTsumitateStr = specs.get("修繕積立金", "")
        if item.syuzenTsumitateStr:
            item.syuzenTsumitate = converter.parse_rent(item.syuzenTsumitateStr)

        item.kouzou = self._parseKouzou(response, specs)
        item.kanriKeitai = _first_spec(specs, "管理形態", "管理形態/管理員の勤務形態")
        item.kanriKaisya = specs.get("管理会社", "")
        
        item.saikou = _first_spec(specs, "主要採光", "向き")
        item.saikouMuki = item.saikou
        item.saikouMukiStr = item.saikou
        item.saikouKadobeya = specs.get("角部屋", "")
        item.kadobeya = item.saikouKadobeya

        return item

class RearieKodateParser(RearieParser, KodateParserBase):
    def _parsePriceStr(self, response, specs=None):
        return super()._parsePriceStr(response, specs)

    def _parseHikiwatashi(self, response, specs=None):
        return super()._parseHikiwatashi(response, specs)

    def _parseTransport1(self, response, specs=None):
        return super()._parseTransport1(response, specs)

    def _parseGenkyo(self, response, specs=None):
        return super()._parseGenkyo(response, specs)

    def _parsePropertyName(self, response, specs=None):
        return super()._parsePropertyName(response, specs)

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

    def createEntity(self):
        return RearieKodate()

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        item = super()._parsePropertyDetailPage(item, response)
        specs = self._get_specs(response)

        item.madori = self._parseMadori(response, specs)

        item.tochiMensekiStr = specs.get("土地面積", "")
        if item.tochiMensekiStr:
            item.tochiMenseki = converter.parse_menseki(item.tochiMensekiStr)

        item.tatemonoMensekiStr = specs.get("建物面積", "") or specs.get("延床面積", "")
        if item.tatemonoMensekiStr:
            item.tatemonoMenseki = converter.parse_menseki(item.tatemonoMensekiStr)

        # 築年月
        item.chikunengetsuStr = specs.get("築年月", "")
        if item.chikunengetsuStr:
            item.chikunengetsu = converter.parse_chikunengetsu(item.chikunengetsuStr)

        item.kouzou = self._parseKouzou(response, specs)
        item.kaisuStr = specs.get("階数", "") or specs.get("階建", "")
        if item.kaisuStr:
            item.kaisu = converter.parse_numeric(item.kaisuStr)

        item.kenpeiStr = specs.get("建ぺい率", "")
        if item.kenpeiStr:
            item.kenpei = converter.parse_ratio(item.kenpeiStr)

        item.yousekiStr = specs.get("容積率", "")
        if item.yousekiStr:
            item.youseki = converter.parse_ratio(item.yousekiStr)

        item.youtoChiiki = self._parseYoutoChiiki(response, specs)
        item.setsudou = self._parseSetsudou(response, specs)

        return item

class RearieTochiParser(RearieParser, TochiParserBase):
    def _parsePriceStr(self, response, specs=None):
        return super()._parsePriceStr(response, specs)

    def _parseHikiwatashi(self, response, specs=None):
        return super()._parseHikiwatashi(response, specs)

    def _parseTransport1(self, response, specs=None):
        return super()._parseTransport1(response, specs)

    def _parseGenkyo(self, response, specs=None):
        return super()._parseGenkyo(response, specs)

    def _parsePropertyName(self, response, specs=None):
        return super()._parsePropertyName(response, specs)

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

    def createEntity(self):
        return RearieTochi()

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        item = super()._parsePropertyDetailPage(item, response)
        specs = self._get_specs(response)

        item.tochiMensekiStr = specs.get("土地面積", "")
        if item.tochiMensekiStr:
            item.tochiMenseki = converter.parse_menseki(item.tochiMensekiStr)

        item.kenchikuJoken = specs.get("建築条件", "")
        item.chimoku = self._parseChimoku(response, specs)
        
        item.kenpeiStr = specs.get("建ぺい率", "")
        if item.kenpeiStr:
            item.kenpei = converter.parse_ratio(item.kenpeiStr)

        item.yousekiStr = specs.get("容積率", "")
        if item.yousekiStr:
            item.youseki = converter.parse_ratio(item.yousekiStr)

        item.youtoChiiki = self._parseYoutoChiiki(response, specs)
        item.setsudou = self._parseSetsudou(response, specs)

        return item
