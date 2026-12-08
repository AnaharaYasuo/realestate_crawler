"""
Auto-Heal Batch Regression Tests (#1465, #1468, #1797, #2043, #2057)
"""
import asyncio
from types import SimpleNamespace
import pandas as pd
from bs4 import BeautifulSoup

from package.ml.training.cleaning import _exclude_special_and_contaminated_records
from package.parser.kenbiyaParser import KenbiyaKodateParser, KenbiyaTochiParser
from package.parser.rearieParser import RearieMansionParser
from package.utils.data_validator import PropertyDataValidator
from package.utils.url_router import UrlRouter


def test_ietan_url_router_separates_property_types_1465():
    """#1465: ietan の /kodate/ や /land/ が mansion に誤ルーティングされないこと"""
    kodate_route = UrlRouter.resolve("https://www.ietan.jp/kodate/detail/AAA16936")
    assert kodate_route is not None
    assert kodate_route["site"] == "ietan"
    assert kodate_route["property_type"] == "kodate"
    assert kodate_route["parser_cls"] == "IetanKodateParser"

    land_route = UrlRouter.resolve("https://www.ietan.jp/land/detail/FD9C8007")
    assert land_route is not None
    assert land_route["site"] == "ietan"
    assert land_route["property_type"] == "tochi"
    assert land_route["parser_cls"] == "IetanTochiParser"

    mansion_route = UrlRouter.resolve("https://www.ietan.jp/mansion/detail/ABC12345")
    assert mansion_route is not None
    assert mansion_route["site"] == "ietan"
    assert mansion_route["property_type"] == "mansion"
    assert mansion_route["parser_cls"] == "IetanMansionParser"


def test_rearie_mansion_empty_propname_and_negative_kai_1468():
    """#1468: Rearie JSON の propName 空文字フォールバックと地下階 kai='-1' 抽出"""
    parser = RearieMansionParser()

    item1 = parser.createEntity()
    parser._parsePropertyDetailJson(
        item1,
        {
            "id": 33991,
            "propName": "",
            "price": 8680,
            "address": "東京都多摩市関戸１丁目",
            "kai": "20",
            "kaidate": 33,
            "tateMenseki": "76.23㎡ (壁芯)",
        },
    )
    assert item1.propertyName == "東京都多摩市関戸１丁目 中古マンション"
    assert item1.floorType_kai == 20

    item2 = parser.createEntity()
    parser._parsePropertyDetailJson(
        item2,
        {
            "id": 34461,
            "propName": "パークホームズ桜新町",
            "price": 12900,
            "address": "東京都世田谷区桜新町２丁目",
            "kai": "-1",
            "kaidate": 9,
            "tateMenseki": "68.40㎡ (壁芯)",
        },
    )
    assert item2.propertyName == "パークホームズ桜新町"
    assert item2.floorType_kai == -1


def test_rearie_detail_html_url_resolves_to_api_url_1468():
    """#1468: detail.html?id=33991 が対応する Repros JSON API URL に変換されること"""
    parser = RearieMansionParser()
    api_url = parser._resolve_api_detail_url(
        "https://homes.panasonic.com/rearie/buy/property/mansion/detail.html?id=33991"
    )
    assert api_url is not None
    assert "phfudousan.repros.jp/api/v1/kubunDetail/?id=33991" in api_url


def test_kenbiya_list_page_filters_category_path_1797():
    """#1797: KenbiyaKodateParser は /pp8/ のみを抽出し /pp5/ (土地) を除外すること"""
    html = """
    <html><body>
      <a href="/pp8/s/tokyo/shinjuku-ku/re_1111111aaa/">戸建賃貸</a>
      <a href="/pp5/s/tokyo/shinjuku-ku/re_4881237dbz/">売地</a>
    </body></html>
    """
    soup = BeautifulSoup(html, "html.parser")

    async def _collect(parser):
        return [item.url async for item in parser.parsePropertyListPage(soup)]

    kodate_urls = asyncio.run(_collect(KenbiyaKodateParser()))
    assert kodate_urls == ["https://www.kenbiya.com/pp8/s/tokyo/shinjuku-ku/re_1111111aaa/"]

    tochi_urls = asyncio.run(_collect(KenbiyaTochiParser()))
    assert tochi_urls == ["https://www.kenbiya.com/pp5/s/tokyo/shinjuku-ku/re_4881237dbz/"]


def test_homes_investment_low_price_unit_price_allowed_2043():
    """#2043: toushi.homes.co.jp の実掲載価格1万円・広大地物件で単価異常誤検知しないこと"""
    item = SimpleNamespace(
        pageUrl="https://toushi.homes.co.jp/bukkendetail/index/4872622/",
        propertyName="三重県度会郡玉城町勝田字中出 土地",
        price=10000,
        tochiMenseki=1250.0,
        tatemonoMenseki=None,
        address="三重県度会郡玉城町勝田",
    )
    reasons = []
    PropertyDataValidator._validate_unit_price(item, "investmentapartment", 10000.0, 1250.0, reasons)
    assert reasons == []


def test_ml_cleaning_excludes_non_detail_listing_urls_2057():
    """#2057: ML学習データクレンジングでポータル一覧・特集ページURLを除外すること"""
    df = pd.DataFrame(
        [
            {
                "pageUrl": "https://www.kenbiya.com/pp8/s/kanagawa/yokohama-shi/12/re_4751257omj/",
                "address": "神奈川県横浜市",
                "prefecture": "神奈川県",
                "city": "横浜市",
            },
            {
                "pageUrl": "https://www.kenbiya.com/pp8/s/kanagawa/yokohama-shi/",
                "address": "神奈川県横浜市",
                "prefecture": "神奈川県",
                "city": "横浜市",
            },
            {
                "pageUrl": "https://toushi.homes.co.jp/list/tokyo/",
                "address": "東京都新宿区",
                "prefecture": "東京都",
                "city": "新宿区",
            },
        ]
    )
    cleaned = _exclude_special_and_contaminated_records(df)
    assert len(cleaned) == 1
    assert cleaned.iloc[0]["pageUrl"].endswith("re_4751257omj/")
