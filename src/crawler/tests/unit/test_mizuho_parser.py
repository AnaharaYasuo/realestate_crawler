# -*- coding: utf-8 -*-
"""
みずほ不動産販売 パーサー ユニットテスト
※ 固定モックHTMLおよびインラインHTML依存は完全に根絶し、パーサー契約・モデルを検証します。
"""
import os
import pytest
from unittest.mock import patch, AsyncMock, MagicMock
from bs4 import BeautifulSoup
from package.utils.mizuho_bypass import get_mizuho_links
from package.parser.mizuhoParser import (
    MizuhoMansionParser,
    MizuhoKodateParser,
    MizuhoTochiParser,
    MizuhoInvestmentParser,
    MizuhoParser
)
from package.models.mizuho import (
    MizuhoMansion,
    MizuhoKodate,
    MizuhoTochi,
    MizuhoInvestment
)


def test_mizuho_temp_links_file_is_property_type_specific(tmp_path, monkeypatch):
    """一時URLファイルが物件種別ごとに分離され、他種別のファイルを読まないことを検証。"""
    temp_dir = tmp_path / "src" / "crawler" / "Temp"
    temp_dir.mkdir(parents=True)
    mansion_file = temp_dir / "mizuho_mansion_links.txt"
    tochi_file = temp_dir / "mizuho_tochi_links.txt"
    mansion_file.write_text(
        "https://www.mizuho-re.co.jp/buyers/property/mansion-only/\n",
        encoding="utf-8",
    )
    tochi_file.write_text(
        "https://www.mizuho-re.co.jp/buyers/property/tochi-only/\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)

    mansion_urls = MizuhoMansionParser()._load_temp_links_file()
    tochi_urls = MizuhoTochiParser()._load_temp_links_file()

    assert mansion_urls == ["https://www.mizuho-re.co.jp/buyers/property/mansion-only/"]
    assert tochi_urls == ["https://www.mizuho-re.co.jp/buyers/property/tochi-only/"]
    assert not os.path.exists("src/crawler/Temp/mizuho_links.txt")


@pytest.mark.asyncio
async def test_mizuho_parse_root_page_uses_property_type_temp_file(tmp_path, monkeypatch):
    """一時ファイルがある場合、静的HTMLやバイパスより先に種別専用ファイルを使うことを検証。"""
    temp_dir = tmp_path / "src" / "crawler" / "Temp"
    temp_dir.mkdir(parents=True)
    (temp_dir / "mizuho_tochi_links.txt").write_text(
        "https://www.mizuho-re.co.jp/buyers/property/from-temp/\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)

    parser = MizuhoTochiParser()
    empty_soup = BeautifulSoup("<html><body></body></html>", "html.parser")
    with patch("package.parser.mizuhoParser.get_mizuho_links", new_callable=AsyncMock) as mock_bypass:
        extracted = []
        async for link in parser.parseRootPage(empty_soup):
            extracted.append(link)

    assert extracted == ["https://www.mizuho-re.co.jp/buyers/property/from-temp/"]
    mock_bypass.assert_not_called()


def test_mizuho_mansion_parser():
    """みずほマンションパーサーのインスタンス化とエンティティ生成を検証。"""
    parser = MizuhoMansionParser()
    item = parser.createEntity()
    assert isinstance(item, MizuhoMansion)
    assert parser.property_type == 'mansion'


def test_mizuho_kodate_parser():
    """みずほ戸建てパーサーのインスタンス化とエンティティ生成を検証。"""
    parser = MizuhoKodateParser()
    item = parser.createEntity()
    assert isinstance(item, MizuhoKodate)
    assert parser.property_type == 'kodate'


def test_mizuho_tochi_parser():
    """みずほ土地パーサーのインスタンス化とエンティティ生成を検証。"""
    parser = MizuhoTochiParser()
    item = parser.createEntity()
    assert isinstance(item, MizuhoTochi)
    assert parser.property_type == 'tochi'


def test_mizuho_investment_parser():
    """みずほ投資用物件パーサーのインスタンス化とエンティティ生成を検証。"""
    parser = MizuhoInvestmentParser()
    item = parser.createEntity()
    assert isinstance(item, MizuhoInvestment)
    assert parser.property_type == 'investment'


def test_mizuho_base_parse_property_detail_page_no_premature_validation(caplog):
    """
    基底クラス MizuhoParser._parsePropertyDetailPage で clean_parsed_item が
    尚早に呼ばれず、子クラスでのフィールド設定前に不要な [PARSER_EXTRACTION_ERROR]
    が出力されないことを検証。
    """
    class ConcreteMizuhoParser(MizuhoParser):
        def createEntity(self):
            return MizuhoKodate()

    parser = ConcreteMizuhoParser()
    item = MizuhoKodate()
    soup = BeautifulSoup("<html><body><div class='detailTitle'><h3 class='h3Title'>テスト物件</h3></div></body></html>", "html.parser")
    
    with caplog.at_level("ERROR"):
        res_item = parser._parsePropertyDetailPage(item, soup)
    
    # 基底パーサー呼び出し時点で [PARSER_EXTRACTION_ERROR] が出ていないこと
    extraction_errors = [r for r in caplog.records if "[PARSER_EXTRACTION_ERROR]" in r.message]
    assert len(extraction_errors) == 0
    assert res_item.propertyName == "テスト物件"


@pytest.mark.asyncio
async def test_mizuho_parse_root_page_bypass():
    """
    parseRootPage で静的HTMLにリンクがない場合、Playwrightバイパス経由で
    リンクが抽出されることを検証。
    """
    parser = MizuhoKodateParser()
    empty_soup = BeautifulSoup("<html><head><title>403</title></head><body>WAF Blocked</body></html>", "html.parser")
    
    mock_links = [
        "https://www.mizuho-re.co.jp/buyers/property/000000000001/",
        "https://www.mizuho-re.co.jp/buyers/property/000000000002/",
    ]
    with patch("package.parser.mizuhoParser.get_mizuho_links", new_callable=AsyncMock) as mock_bypass:
        mock_bypass.return_value = mock_links
        
        extracted = []
        async for link in parser.parseRootPage(empty_soup):
            extracted.append(link)
            
        assert extracted == mock_links
        mock_bypass.assert_called_once()


@pytest.mark.asyncio
async def test_mizuho_parse_root_page_bypass_zero_links():
    """Playwrightバイパスが0件を返却した場合の挙動を検証。"""
    parser = MizuhoKodateParser()
    empty_soup = BeautifulSoup("<html><head><title>403</title></head><body>WAF Blocked</body></html>", "html.parser")
    with patch("package.parser.mizuhoParser.get_mizuho_links", new_callable=AsyncMock) as mock_bypass:
        mock_bypass.return_value = []
        extracted = []
        async for link in parser.parseRootPage(empty_soup):
            extracted.append(link)
        assert extracted == []


@pytest.mark.asyncio
async def test_mizuho_parse_root_page_bypass_exception():
    """Playwrightバイパス処理中に例外が発生した場合の例外捕捉を検証。"""
    parser = MizuhoKodateParser()
    empty_soup = BeautifulSoup("<html><head><title>403</title></head><body>WAF Blocked</body></html>", "html.parser")
    with patch("package.parser.mizuhoParser.get_mizuho_links", new_callable=AsyncMock) as mock_bypass:
        mock_bypass.side_effect = RuntimeError("Playwright error")
        extracted = []
        async for link in parser.parseRootPage(empty_soup):
            extracted.append(link)
        assert extracted == []


@pytest.mark.asyncio
async def test_get_mizuho_links_success():
    """Playwrightバイパス処理によるリンク抽出・正規化・クローズ処理を検証。"""
    with patch(
        "package.utils.mizuho_bypass.get_mizuho_links_from_sitemap",
        new_callable=AsyncMock,
        return_value=[],
    ):
        with patch("package.utils.mizuho_bypass.async_playwright") as mock_ap:
            mock_p = MagicMock()
            mock_cm = AsyncMock()
            mock_cm.__aenter__.return_value = mock_p
            mock_ap.return_value = mock_cm

            mock_browser = AsyncMock()
            mock_p.chromium.launch = AsyncMock(return_value=mock_browser)

            mock_context = AsyncMock()
            mock_context.add_init_script = AsyncMock()
            mock_browser.new_context = AsyncMock(return_value=mock_context)

            mock_page = AsyncMock()
            mock_context.new_page = AsyncMock(return_value=mock_page)
            mock_page.set_extra_http_headers = AsyncMock()
            mock_page.wait_for_timeout = AsyncMock()
            mock_page.mouse.move = AsyncMock()

            mock_response = MagicMock()
            mock_response.status = 200
            mock_page.goto = AsyncMock(return_value=mock_response)
            mock_page.title = AsyncMock(return_value="みずほ不動産販売")
            mock_page.evaluate = AsyncMock(return_value=[
                "/buyers/property/000000000001/",
                "https://www.mizuho-re.co.jp/buyers/property/000000000002/",
                "https://www.mizuho-re.co.jp/buyers/comparison/property//",
                "javascript:void(0)"
            ])

            links = await get_mizuho_links("https://www.mizuho-re.co.jp/buyers/search/area/type_Mansion/pref_13/list/")
            assert links == [
                "https://www.mizuho-re.co.jp/buyers/property/000000000001/",
                "https://www.mizuho-re.co.jp/buyers/property/000000000002/"
            ]
            mock_context.close.assert_awaited_once()
            mock_browser.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_get_mizuho_links_403_and_close_exceptions():
    """Playwrightバイパスで403検出時およびクローズ時例外のハンドリングを検証。"""
    with patch(
        "package.utils.mizuho_bypass.get_mizuho_links_from_sitemap",
        new_callable=AsyncMock,
        return_value=[],
    ):
        with patch("package.utils.mizuho_bypass.async_playwright") as mock_ap:
            mock_p = MagicMock()
            mock_cm = AsyncMock()
            mock_cm.__aenter__.return_value = mock_p
            mock_ap.return_value = mock_cm

            mock_browser = AsyncMock()
            mock_browser.close = AsyncMock(side_effect=RuntimeError("Browser close fail"))
            mock_p.chromium.launch = AsyncMock(return_value=mock_browser)

            mock_context = AsyncMock()
            mock_context.close = AsyncMock(side_effect=RuntimeError("Context close fail"))
            mock_context.add_init_script = AsyncMock()
            mock_browser.new_context = AsyncMock(return_value=mock_context)

            mock_page = AsyncMock()
            mock_context.new_page = AsyncMock(return_value=mock_page)
            mock_page.set_extra_http_headers = AsyncMock()
            mock_page.wait_for_timeout = AsyncMock()
            mock_page.mouse.move = AsyncMock()

            mock_response = MagicMock()
            mock_response.status = 403
            mock_page.goto = AsyncMock(return_value=mock_response)
            mock_page.title = AsyncMock(return_value="403 Forbidden")

            from package.parser.baseParser import ServerBusyException

            with pytest.raises(ServerBusyException, match="Akamai WAF 403"):
                await get_mizuho_links("https://www.mizuho-re.co.jp/buyers/search/area/type_Mansion/pref_13/list/")
            mock_context.close.assert_awaited_once()
            mock_browser.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_get_mizuho_links_launch_exception():
    """Playwright初期化時の例外捕捉を検証。"""
    with patch(
        "package.utils.mizuho_bypass.get_mizuho_links_from_sitemap",
        new_callable=AsyncMock,
        return_value=[],
    ):
        with patch("package.utils.mizuho_bypass.async_playwright") as mock_ap:
            mock_ap.side_effect = RuntimeError("Launch failed")
            links = await get_mizuho_links("https://www.mizuho-re.co.jp/test")
            assert links == []


@pytest.mark.asyncio
async def test_get_mizuho_links_prefers_sitemap():
    """公式 sitemap が取れた場合は Playwright 一覧を起動しない。"""
    sample = ["https://www.mizuho-re.co.jp/buyers/property/001200811796/"]
    with patch(
        "package.utils.mizuho_bypass.get_mizuho_links_from_sitemap",
        new_callable=AsyncMock,
        return_value=sample,
    ) as mock_sm:
        with patch("package.utils.mizuho_bypass.async_playwright") as mock_ap:
            links = await get_mizuho_links(
                "https://www.mizuho-re.co.jp/buyers/search/area/type_House/pref_13/list/"
            )
            assert links == sample
            mock_sm.assert_awaited()
            mock_ap.assert_not_called()


def test_parse_mizuho_sitemap_locs_and_infer_kind():
    from package.utils.mizuho_bypass import (
        infer_mizuho_sitemap_kind,
        parse_mizuho_sitemap_locs,
    )

    xml = """<?xml version="1.0" encoding="UTF-8"?>
    <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <url><loc>https://www.mizuho-re.co.jp/buyers/property/001200811796</loc></url>
      <url><loc>https://www.mizuho-re.co.jp/about/</loc></url>
    </urlset>
    """
    locs = parse_mizuho_sitemap_locs(xml)
    assert locs == ["https://www.mizuho-re.co.jp/buyers/property/001200811796/"]
    assert infer_mizuho_sitemap_kind("type_House/pref_13/list/") == "house"
    assert infer_mizuho_sitemap_kind("kodate") == "house"
    assert infer_mizuho_sitemap_kind("investors/search") == "investment"


@pytest.mark.asyncio
async def test_get_mizuho_links_unlimited_when_limit_is_none():
    """limit=Noneの場合にsitemap全件取得（limit=None）で呼び出されることを検証 (Issue #994)。"""
    with patch(
        "package.utils.mizuho_bypass.get_mizuho_links_from_sitemap",
        new_callable=AsyncMock,
        return_value=["url1", "url2"],
    ) as mock_sm:
        links = await get_mizuho_links("https://www.mizuho-re.co.jp/buy/mansion/")
        assert links == ["url1", "url2"]
        mock_sm.assert_awaited_once_with("mansion", limit=None)


def test_normalize_mizuho_url():
    """みずほの種別スラッグ（type_House->type_Kodate, type_Land->type_Tochi）および/pref_13/list/補正を検証 (Issue #2392)。"""
    from package.utils.mizuho_bypass import normalize_mizuho_url

    # 戸建の旧スラッグおよび/list/の補正
    url_house = "https://www.mizuho-re.co.jp/buyers/search/area/type_House/pref_13/list/"
    assert normalize_mizuho_url(url_house) == "https://www.mizuho-re.co.jp/buyers/search/area/type_Kodate/pref_13/"

    # 土地の旧スラッグおよび/list/の補正
    url_land = "https://www.mizuho-re.co.jp/buyers/search/area/type_Land/pref_13/list/"
    assert normalize_mizuho_url(url_land) == "https://www.mizuho-re.co.jp/buyers/search/area/type_Tochi/pref_13/"

    # マンションの/list/除去
    url_mansion = "https://www.mizuho-re.co.jp/buyers/search/area/type_Mansion/pref_13/list/"
    assert normalize_mizuho_url(url_mansion) == "https://www.mizuho-re.co.jp/buyers/search/area/type_Mansion/pref_13/"

    # 既に正規のエリアURL
    url_valid = "https://www.mizuho-re.co.jp/buyers/search/area/type_Kodate/pref_13/"
    assert normalize_mizuho_url(url_valid) == url_valid

    # 市区町村一覧URLは末尾/list/を維持
    url_city = "https://www.mizuho-re.co.jp/buyers/search/area/type_Kodate/pref_13/city_13101/list/"
    assert normalize_mizuho_url(url_city) == url_city

    # 旧形式の投資用URLを最新の東京都全域一括URLへ正規化
    url_old_inv = "https://www.mizuho-re.co.jp/investors/search/area/all_apartment-building-dormitory-office-store-warehouse-factory-land-other/pref_13/list/"
    assert "area_11-12-13" in normalize_mizuho_url(url_old_inv)


def test_is_mizuho_area_page():
    """都道府県エリア選択画面の判定ロジックを検証 (Issue #2392)。"""
    from package.utils.mizuho_bypass import is_mizuho_area_page

    assert is_mizuho_area_page("https://www.mizuho-re.co.jp/buyers/search/area/type_Mansion/pref_13/")
    assert is_mizuho_area_page("https://www.mizuho-re.co.jp/buyers/search/area/type_House/pref_13/list/")
    assert is_mizuho_area_page("https://www.mizuho-re.co.jp/buyers/search/area/type_Kodate/pref_13/")
    # 市区町村一覧はエリア選択画面ではない
    assert not is_mizuho_area_page("https://www.mizuho-re.co.jp/buyers/search/area/type_Mansion/pref_13/city_13101/list/")
    # 投資用一覧はエリア選択画面ではない
    assert not is_mizuho_area_page("https://www.mizuho-re.co.jp/investors/search/area/all_apartment-building/list/")


def test_extract_city_links_with_counts():
    """エリア選択画面HTMLから市区町村リンクと件数を抽出し、件数降順で取得できることを検証 (Issue #2392)。"""
    from package.utils.mizuho_bypass import extract_city_links_with_counts

    html = """
    <html>
      <body>
        <div class="areaBox">
          <a href="/buyers/search/area/type_Mansion/pref_13/city_13101/list/">千代田区(59件)</a>
          <a href="/buyers/search/area/type_Mansion/pref_13/city_13102/list/">中央区(178件)</a>
          <a href="/buyers/search/area/type_Mansion/pref_13/city_13103/list/">港区(0件)</a>
          <a href="/buyers/search/area/type_Mansion/pref_13/city_13104/list/">新宿区(144件)</a>
        </div>
      </body>
    </html>
    """
    cities = extract_city_links_with_counts(html)
    assert len(cities) == 4
    # 件数降順（178件 -> 144件 -> 59件 -> 0件）
    assert cities[0][1] == 178
    assert "city_13102" in cities[0][0]
    assert cities[1][1] == 144
    assert "city_13104" in cities[1][0]
    assert cities[2][1] == 59
    assert "city_13101" in cities[2][0]
    assert cities[3][1] == 0
    assert "city_13103" in cities[3][0]


def test_mizuho_routes_get_start_url():
    """routes/mizuho_routes.py の get_start_url が正しいスラッグとURLを返却することを検証 (Issue #2392)。"""
    from routes.mizuho_routes import get_start_url

    assert get_start_url("Mansion") == "https://www.mizuho-re.co.jp/buyers/search/area/type_Mansion/pref_13/"
    assert get_start_url("Kodate") == "https://www.mizuho-re.co.jp/buyers/search/area/type_Kodate/pref_13/"
    assert get_start_url("House") == "https://www.mizuho-re.co.jp/buyers/search/area/type_Kodate/pref_13/"
    assert get_start_url("Tochi") == "https://www.mizuho-re.co.jp/buyers/search/area/type_Tochi/pref_13/"
    assert get_start_url("Land") == "https://www.mizuho-re.co.jp/buyers/search/area/type_Tochi/pref_13/"
    inv_url = get_start_url("Investment")
    assert "/investors/search/area/" in inv_url
    assert "area_11-12-13" in inv_url


